"""DYNAMIC-PARAMETRIC extraction routines for the bounded agentic loop.

This module resolves the 16 rules the frozen store classifies
DYNAMIC-PARAMETRIC, and renders each into the same form of the fix contract the
STATIC templates use.

It produces no STATIC template, no DYNAMIC-DELEGATED constraint, no
MCP wiring and no verification.

What separates this from templates.py
-------------------------------------
The design defines a DYNAMIC-PARAMETRIC rule as one where the fix is a known
template but one or more parameters must be derived from this specific codebase.
The contract shape is identical to STATIC, because the content is still fully
determined by ProdPilot and the agent only applies it. The only difference is
where the parameters come from.

Everything here is mechanical: pattern matching over parsed syntax trees and
over configuration files that have already been read. No model is involved,
ProdPilot's or the agent's, and nothing is generated.

Failing closed
--------------
The design requires that an ambiguous extraction be flagged for manual review
rather than guessed. Every routine returns an Extract, and an Extract that is
not ok carries the candidates it found and the reason it refused to choose. The
resolver turns that into a blocked step, so the loop stops spending budget on an
issue no amount of retrying will settle, and the manual review record names the
alternatives a developer has to decide between.

Guessing would be worse than refusing here. Picking the wrong environment
variable name produces a fix that passes its own checker while leaving the
application broken, which is precisely the failure the verify step cannot catch.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from prodpilot import astchecks, filechecks, fitting, nodever
from prodpilot.audit import RuleResult
from prodpilot.entropy import scan_project
from prodpilot.findings import Status
from prodpilot.jsparse import Tree, line_of, name_of, walk
from prodpilot.rules import FixType, get_rule
from prodpilot.templates import CONSTRAINT, LINE, Action, Instruction

logger = logging.getLogger(__name__)

LOCKFILES = {
    "package-lock.json": "npm",
    "yarn.lock": "yarn",
    "pnpm-lock.yaml": "pnpm",
}

# Entry points a Node project uses when package.json does not say.
ENTRY_NAMES = ("server.js", "app.js", "index.js", "main.js")
ENTRY_DIRS = ("", "src", "lib", "app")

SECRET_WORDS = ("TOKEN", "SECRET", "PASSWORD", "KEY", "CREDENTIAL", "AUTH", "DSN", "URL")


class ExtractError(Exception):
    """Raised when a rule is routed here that this module does not own."""


@dataclass(frozen=True)
class Extract:
    """What a routine derived, or why it refused to choose.

    ok False is not a failure of the routine. It is the routine doing its job,
    per the design, when the codebase does not settle the question on its own.
    """

    ok: bool
    values: dict[str, str] = field(default_factory=dict)
    candidates: tuple[str, ...] = ()
    reason: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "values": dict(self.values),
            "candidates": list(self.candidates),
            "reason": self.reason,
        }


def found(**values: str) -> Extract:
    return Extract(True, values=values)


def unclear(reason: str, candidates=()) -> Extract:
    """Refuse to choose, naming what was found so a person can decide."""
    return Extract(False, candidates=tuple(candidates), reason=reason)


@dataclass(frozen=True)
class Source:
    """Everything the routines read, gathered once.

    Composed from the readers the audit engine already has rather than opening
    the same files again.
    """

    root: Path
    project: filechecks.Project
    parsed: astchecks.Sources
    env: str | None
    locks: tuple[str, ...]

    @property
    def pkg(self) -> dict:
        return self.project.pkg or {}

    @property
    def scripts(self) -> dict:
        got = self.pkg.get("scripts")
        return got if isinstance(got, dict) else {}

    @property
    def deps(self) -> set[str]:
        out: set[str] = set()
        for section in ("dependencies", "devDependencies"):
            block = self.pkg.get(section)
            if isinstance(block, dict):
                out.update(block)
        return out

    @property
    def declared(self) -> set[str]:
        """Environment keys the project already declares."""
        return astchecks.declared_keys(self.parsed.env_example) | astchecks.declared_keys(self.env)


def load(root: str | Path) -> Source:
    """Read a project once for every routine."""
    base = Path(root)
    project = filechecks.load(base)
    parsed = astchecks.load_sources(base)
    env = None
    try:
        env = (base / ".env").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        env = None
    locks = tuple(name for name in LOCKFILES if (base / name).is_file())
    return Source(root=base, project=project, parsed=parsed, env=env, locks=locks)


# --------------------------------------------------------------------------
# shared extraction helpers
# --------------------------------------------------------------------------


def screaming(name: str) -> str:
    """Turn an identifier into the SCREAMING_SNAKE form env vars use."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", spaced)
    return cleaned.strip("_").upper()


def prefix_of(declared: set[str]) -> str:
    """A naming prefix the project already uses, when every key shares one.

    Adopted only when it is unanimous across at least two keys. A project split
    across two prefixes has no convention to follow, so none is imposed.
    """
    heads = {k.split("_", 1)[0] + "_" for k in declared if "_" in k}
    if len(heads) == 1 and len(declared) >= 2:
        return heads.pop()
    return ""


def bound_names(tree: Tree, value: str) -> set[str]:
    """Identifiers a literal is bound to in one file.

    Covers a variable declaration, an object property and a plain assignment,
    which is where a credential is written in practice.
    """
    names: set[str] = set()
    for node in walk(tree.ast):
        kind = node.get("type")
        if kind == "VariableDeclarator":
            init = node.get("init") or {}
            if init.get("type") == "Literal" and init.get("value") == value:
                got = (node.get("id") or {}).get("name")
                if got:
                    names.add(got)
        elif kind == "Property":
            val = node.get("value") or {}
            if val.get("type") == "Literal" and val.get("value") == value:
                got = (node.get("key") or {}).get("name") or (node.get("key") or {}).get("value")
                if got:
                    names.add(str(got))
        elif kind == "AssignmentExpression":
            right = node.get("right") or {}
            if right.get("type") == "Literal" and right.get("value") == value:
                got = name_of(node.get("left"))
                if got:
                    names.add(got.split(".")[-1])
    return names


def name_for(src: Source, value: str) -> Extract:
    """Derive the environment variable name a hardcoded value should move to.

    The name comes from the identifier the value is already bound to, put into
    the project's own naming convention. The design names this exact routine as
    the DYNAMIC-PARAMETRIC example.

    Refuses when the value is bound to nothing, since there is no name to
    derive, and when it is bound to two different names, since the codebase
    itself does not agree.
    """
    names: set[str] = set()
    for _, tree in src.parsed.ok_trees():
        names |= bound_names(tree, value)

    if not names:
        return unclear(
            "the value is not bound to a named identifier, so no environment "
            "variable name can be derived from it",
            sorted(src.declared) or (),
        )
    if len(names) > 1:
        return unclear(
            f"the value is bound to {len(names)} different names, so the codebase "
            f"does not settle what to call it",
            sorted(screaming(n) for n in names),
        )

    base = screaming(names.pop())
    prefix = prefix_of(src.declared)
    key = base if not prefix or base.startswith(prefix) else prefix + base

    matches = [k for k in src.declared if k == key]
    if not matches:
        near = [k for k in src.declared if base in k or k in base]
        if len(near) > 1:
            return unclear(
                f"{key} is not declared and more than one existing key could be "
                f"the intended one",
                sorted(near),
            )
        if near:
            key = near[0]
    return found(key=key)


def entry_point(src: Source) -> Extract:
    """The file that starts the application.

    Read from the start script or package.json main when either names a file
    that exists. Otherwise
    look for a conventional entry file, and refuse when several exist, since
    picking the wrong one produces an image that starts nothing.
    """
    start = src.scripts.get("start")
    if isinstance(start, str):
        for token in re.findall(r"(?:^|\s)(\.{0,2}/?[\w./-]+)", start):
            path = token.removeprefix("./")
            if path not in ("node", "nodemon") and (src.root / path).is_file():
                return found(entry=path)
        hit = re.search(r"([\w./-]+\.(?:js|mjs|cjs))", start)
        if hit:
            return found(entry=hit.group(1).removeprefix("./"))

    main = src.pkg.get("main")
    if isinstance(main, str) and main.strip():
        path = main.strip().removeprefix("./")
        for name in (path, path + ".js", path.rstrip("/") + "/index.js"):
            if (src.root / name).is_file():
                return found(entry=name)

    seen = []
    for folder in ENTRY_DIRS:
        for name in ENTRY_NAMES:
            rel = f"{folder}/{name}" if folder else name
            if (src.root / rel).is_file():
                seen.append(rel)
    if len(seen) == 1:
        return found(entry=seen[0])
    if not seen:
        return unclear("no entry point is declared and none of the conventional names exist")
    return unclear(
        f"{len(seen)} candidate entry points exist and package.json names none",
        seen,
    )


def manager(src: Source) -> Extract:
    """The package manager, read from the lockfile present."""
    named = str(src.pkg.get("packageManager") or "").split("@")[0]
    locks = [x for x in src.locks if LOCKFILES[x] == named] or list(src.locks)
    if len(locks) == 1:
        text = filechecks.read(src.root / locks[0]) or ""
        berry = LOCKFILES[locks[0]] == "yarn" and "__metadata:" in text
        return found(manager=LOCKFILES[locks[0]], lock=locks[0], **({"berry": "yes"} if berry else {}))
    if not src.locks:
        return found(manager="npm", lock="")
    return unclear(
        f"{len(src.locks)} lockfiles are present, so the package manager is unclear",
        sorted(src.locks),
    )


# Each manager's install command, held to its lockfile.
INSTALLS = {"npm": "npm ci", "yarn": "yarn install --frozen-lockfile",
            "pnpm": "pnpm install --frozen-lockfile"}
RUNS = {"npm": "npm run {0}", "yarn": "yarn {0}", "pnpm": "pnpm {0}"}


def install_of(pm: Extract) -> str:
    """The install command for the manager manager found.

    npm ci refuses to run without a package-lock.json, so a project with no
    lockfile at all installs with npm install. yarn and pnpm are only chosen
    when their own lockfile exists, so their frozen installs always have one.
    """
    if not pm.values.get("lock"):
        return "npm install"
    if pm.values.get("berry"):
        return "yarn install --immutable"
    return INSTALLS[pm.values["manager"]]


def run_of(pm: Extract, script: str) -> str:
    return RUNS[pm.values["manager"]].format(script)


def setup_of(src: Source, pm: Extract) -> str:
    """What has to be installed before the package manager itself can run.

    The Node image carries npm and yarn 1. pnpm is installed at the version the
    lockfile was written by, since another major refuses or rewrites it.
    """
    named = re.match(r"(\w+)@(\d+(?:\.\d+)*)", str(src.pkg.get("packageManager") or ""))
    if pm.values["manager"] == "pnpm":
        if named and named[1] == "pnpm":
            return f"npm install -g pnpm@{named[2]}"
        text = filechecks.read(src.root / pm.values["lock"]) or ""
        wrote = re.search(r"lockfileVersion:\s*'?(\d+)", text)
        return "npm install -g pnpm@" + {"5": "7", "6": "8"}.get(wrote[1] if wrote else "", "9")
    return "corepack enable" if pm.values.get("berry") else ""


HOOKS = ("preinstall", "install", "postinstall", "prepare", "prepublish")


def prepare(src: Source, pm: Extract) -> str:
    """The Dockerfile lines that install a project's packages.

    Copies what the manager reads, not only package.json: a lockfile that is not
    in the image cannot be obeyed. A project with an install script of its own
    needs its source there first.
    """
    lines = []
    setup = setup_of(src, pm)
    if setup:
        lines.append(f"RUN {setup}")
    if any(h in src.scripts for h in HOOKS):
        return "\n".join([*lines, "COPY . .", f"RUN {install_of(pm)}"])
    files = [name for name in ("package.json", pm.values.get("lock") or "", ".npmrc", ".yarnrc",
                               ".yarnrc.yml", "pnpm-workspace.yaml", ".pnpmfile.cjs")
             if name and (src.root / name).is_file()]
    lines.append(f"COPY {' '.join(files)} ./")
    for folder in (".yarn", "patches"):
        if (src.root / folder).is_dir():
            lines.append(f"COPY {folder} ./{folder}")
    return "\n".join([*lines, f"RUN {install_of(pm)}", "COPY . ."])


def node_version(src: Source) -> Extract:
    """The Node major the generated image and workflow build on.

    Read where Render reads it, so the image and the service run the same major.
    A declared range that spans several majors gets the current LTS line when the
    range allows it, and the newest supported one it does allow otherwise. A range
    that allows none is refused. See module nodever.
    """
    chosen = nodever.choose(src.root).resolved
    if chosen.major is None:
        return unclear(chosen.reason, [f"Node {m}" for m in chosen.candidates])
    return found(node=str(chosen.major))


def base_images(text: str | None) -> list[str]:
    """Base images an existing Dockerfile builds from."""
    if not text:
        return []
    return [
        line.split()[1]
        for line in filechecks.lines_of(text)
        if line.upper().startswith("FROM ") and len(line.split()) > 1
    ]


def run_cmd(text: str | None) -> str | None:
    """The command an existing Dockerfile runs."""
    for line in filechecks.lines_of(text or ""):
        if line.upper().startswith(("CMD ", "ENTRYPOINT ")):
            return line.split(None, 1)[1]
    return None


def mounted(src: Source) -> list[tuple[str, int, str]]:
    """Paths the application mounts routers or routes on, with where each is."""
    out: list[tuple[str, int, str]] = []
    for name, tree in src.parsed.ok_trees():
        if not astchecks.is_app(tree):
            continue
        for call in astchecks.uses(tree) + astchecks.routes(tree):
            args = call.get("arguments") or []
            if args and args[0].get("type") == "Literal":
                target = args[0].get("value")
                if isinstance(target, str) and target.startswith("/"):
                    out.append((name, line_of(args[0]) or 0, target))
    return out


def mounts(src: Source) -> list[str]:
    """Paths the application mounts routers or routes on."""
    return [path for _, _, path in mounted(src)]


def missing_keys(src: Source, prefix: str | None) -> list[str]:
    """Environment keys the code reads that the template does not declare."""
    used: set[str] = set()
    for _, tree in src.parsed.ok_trees():
        for key in astchecks.env_keys(tree):
            if prefix and not key.startswith(prefix):
                continue
            used.add(key)
    return sorted(used - astchecks.declared_keys(src.parsed.env_example))


def moved(src: Source, file: str, line: int, literal: str,
          make: Callable[[str], str], **values: str) -> Extract:
    """Rewrite the one line holding a literal, with the literal replaced.

    For a fix that swaps a literal for an expression, the contract names the
    line by number and carries the whole rewritten line. Nothing is appended
    anywhere, and a credential being moved out of source never travels inside
    the instruction, since the line it carries no longer holds it. make is given
    the quote the literal used, for a replacement that is itself a string.

    A literal that is not on its line as one quoted string, for example one
    split across lines, refuses rather than guessing which text to change.
    """
    try:
        lines = (src.root / file).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return unclear(f"cannot read {file} to rewrite the line")
    if not 0 < line <= len(lines):
        return unclear(f"{file} has no line {line} to rewrite")
    text = lines[line - 1]
    for quote in ('"', "'", "`"):
        held = quote + literal + quote
        if held in text:
            return found(file=file, line=str(line), anchor=f"{LINE}{line}",
                         replaced=text.replace(held, make(quote), 1), **values)
    return unclear(f"line {line} of {file} does not hold the literal as one string, "
                   f"so which text to change is unclear")


def env_url(key: str, text: str, host: str, quote: str) -> str:
    """The same address with its host read from a Vite environment key."""
    ref = f"import.meta.env.{key}"
    rest = text[len(host):]
    if quote == "`":
        return f"`${{{ref}}}{rest}`"
    return f"`${{{ref}}}{rest}`" if rest else ref


# --------------------------------------------------------------------------
# routines, one per rule
# --------------------------------------------------------------------------


# A start script this simple can be run directly, so signals reach Node itself.
DIRECT = re.compile(r"^node\s+(\S+)$")


def command_of(src: Source, entry: str) -> str:
    """The command an image runs: the start script where there is one."""
    start = src.scripts.get("start")
    direct = DIRECT.match(start.strip()) if isinstance(start, str) else None
    if direct or not isinstance(start, str) or "nodemon" in start:
        return json.dumps(["node", direct[1] if direct else entry])
    return '["npm", "start"]'


def needs_build(src: Source, entry: str) -> bool:
    """Whether what the start script runs only exists after a build."""
    return isinstance(src.scripts.get("build"), str) and not (src.root / entry).is_file()


def dockerfile_node(src: Source, issue: RuleResult) -> Extract:
    """BLD-001: build a Dockerfile from the entry point and pinned runtime."""
    entry = entry_point(src)
    if not entry.ok:
        return entry
    pm = manager(src)
    if not pm.ok:
        return pm
    node = node_version(src)
    if not node.ok:
        return node
    name = entry.values["entry"]
    build = f"\nRUN {run_of(pm, 'build')}" if needs_build(src, name) else ""
    return found(entry=name, node=node.values["node"], install=prepare(src, pm) + build,
                 command=command_of(src, name), manager=pm.values["manager"])


def output_dir(src: Source) -> str:
    """Where Vite writes the site: dist, unless the project says otherwise."""
    hit = re.search(r"--outDir[= ]([\w./-]+)", str(src.scripts.get("build") or ""))
    for path in sorted(src.root.glob("vite.config.*")):
        hit = hit or re.search(r"""outDir\s*:\s*["'`]([\w./-]+)["'`]""", filechecks.read(path) or "")
    return hit[1].removeprefix("./").strip("/") if hit else "dist"


def serving(src: Source) -> Extract:
    """What the nginx stage needs: the configuration file and its port."""
    path = fitting.nginx_path(src.root) or "nginx.conf"
    text = filechecks.read(src.root / path)
    if text is None:
        return found(conf="nginx.conf", port="8080")  # what BLD-009 writes
    if re.search(r"^\s*(http|events)\s*\{", text, re.M):
        return unclear(f"{path} is a whole nginx configuration rather than one site's, so where "
                       f"the image should put it is unclear")
    port = re.search(r"^\s*listen\s+(?:[\d.*]+:)?(\d+)", text, re.M)
    return found(conf=path, port=port[1] if port else "80")


def dockerfile_react(src: Source, issue: RuleResult) -> Extract:
    """BLD-007: build a Dockerfile around the declared build script."""
    build = src.scripts.get("build")
    if not isinstance(build, str) or not build.strip():
        return unclear("package.json declares no build script, so there is nothing to build")
    pm = manager(src)
    if not pm.ok:
        return pm
    node = node_version(src)
    if not node.ok:
        return node
    web = serving(src)
    if not web.ok:
        return web
    if output_dir(src).startswith(".."):
        return unclear("the site is built outside the project, where the image cannot copy it from")
    return found(node=node.values["node"], install=prepare(src, pm), build=run_of(pm, "build"),
                 out=output_dir(src), manager=pm.values["manager"], **web.values)


def env_template(src: Source, issue: RuleResult) -> Extract:
    """ENV-001 and ENV-003: declare every key the code reads."""
    prefix = "VITE_" if issue.rule.stack.value == "react_vite" else None
    absent = missing_keys(src, prefix)
    if not absent:
        return unclear("every key the code reads is already declared")
    return found(keys="\n".join(f"{k}=" for k in absent), count=str(len(absent)))


def ci_workflow(src: Source, issue: RuleResult) -> Extract:
    """BLD-003 and BLD-010: build a workflow from the manager and scripts."""
    pm = manager(src)
    if not pm.ok:
        return pm
    which = pm.values["manager"]
    steps = [x for x in (setup_of(src, pm), install_of(pm)) if x]
    if isinstance(src.scripts.get("build"), str):
        steps.append(run_of(pm, "build"))
    if isinstance(src.scripts.get("test"), str):
        steps.append(run_of(pm, "test"))
    node = node_version(src)
    if not node.ok:
        return node
    return found(node=node.values["node"], steps="\n".join(f"      - run: {s}" for s in steps),
                 manager=which)


WATCHER = re.compile(r"\b(?:nodemon|node-dev|supervisor|node\s+--watch(?:-path=\S+)?)\b")


def start_script(src: Source, issue: RuleResult) -> Extract:
    """BLD-004: the start script without the development watcher.

    An existing script keeps everything else it says, and stays available as
    dev, since it is still what a developer wants.
    """
    start = src.scripts.get("start")
    if not isinstance(start, str) or not start.strip():
        entry = entry_point(src)
        if not entry.ok:
            return entry
        return found(entry=entry.values["entry"], scripts=json.dumps({"start": "node " + entry.values["entry"]}))
    if re.search(r"\bconcurrently\b|\bts-node-dev\b|&", start):
        return unclear("the start script runs several development tools at once, so which of them "
                       "is the production server is unclear", [start])
    new = re.sub(r"\s+(?:-w|--watch|-e|--ext|-i|--ignore|--delay|-d)[= ]\S+|\s+(?:-L|--legacy-watch|-V|--verbose|-q)\b",
                 "", start)
    runner = re.search(r"--exec[= ](?:\"([^\"]+)\"|'([^']+)'|(\S+))|-x (\S+)", new)
    if runner:
        what = next(g for g in runner.groups() if g)
        new = WATCHER.sub("", new.replace(runner[0], what), count=1)
    else:
        new = WATCHER.sub("node", new, count=1)
    new = " ".join(new.split())
    if new == "node":
        entry = entry_point(src)
        if not entry.ok:
            return entry
        new += " " + entry.values["entry"]
    if WATCHER.search(new) or "--watch" in new:
        return unclear("the start script uses its watcher in a way that cannot be rewritten safely", [start])
    scripts = {"start": new} if "dev" in src.scripts else {"start": new, "dev": start}
    return found(entry=new, scripts=json.dumps(scripts))


# What a Dockerfile may do and still be split mechanically: say where it works
# and what it sets, copy files, and install, build and run with a package
# manager. Anything else was put there for a reason only its owner knows.
PLAIN = re.compile(
    r"^(?:(?:WORKDIR|ENV|EXPOSE|CMD|ENTRYPOINT|USER|LABEL|MAINTAINER|HEALTHCHECK|STOPSIGNAL)\b.*"
    r"|COPY\s+(?!--from)[^\[]*|ADD\s+(?!https?:)[^\[]*"
    r"|RUN\s+(?:npm|yarn|pnpm)\b(?:(?!&&|;|\|).)*"
    r"(?:&&\s*(?:npm|yarn|pnpm)\b(?:(?!&&|;|\|).)*)*"
    r"|RUN\s+mkdir\b[^&;|]*)$", re.I)
KEPT = re.compile(r"^(?:ENV|EXPOSE|LABEL|HEALTHCHECK|STOPSIGNAL|USER|ENTRYPOINT|CMD)\b", re.I)


def instructions(text: str) -> list[str]:
    """Each Dockerfile instruction whole, its continued lines included."""
    out, held = [], ""
    for line in text.splitlines():
        if not held and (not line.strip() or line.lstrip().startswith("#")):
            continue
        if line.lstrip().startswith("#"):
            continue
        held += line if not held else "\n" + line
        if not line.rstrip().endswith("\\"):
            out.append(held.strip())
            held = ""
    return out + ([held.strip()] if held.strip() else [])


def single_stage(src: Source) -> Extract:
    """The owner's one stage as it stands, when it can be split without loss."""
    text = src.project.dockerfile
    if not text:
        return unclear("there is no Dockerfile to split into stages yet")
    count = len(fitting.stages(text))
    if count != 1:
        return unclear("the Dockerfile already has more than one stage" if count else
                       "the Dockerfile declares no base image to build from")
    head, *rest = instructions(text)
    if not head.upper().startswith("FROM"):
        return unclear(f"the Dockerfile begins with {head.split()[0]}, which its FROM line depends on, "
                       f"so its stages have to be split by hand")
    odd = [x for x in rest if not PLAIN.match(x.replace("\\\n", " "))]
    if odd:
        return unclear("the Dockerfile sets up its image in ways a runtime stage would lose, so it "
                       "has to be split by hand", [x.splitlines()[0][:80] for x in odd[:4]])
    dirs = [x.split(None, 1)[1].strip() for x in rest if x.upper().startswith("WORKDIR")]
    if len(set(dirs)) != 1 or "$" in dirs[0]:
        return unclear("the Dockerfile does not work in one fixed directory, so what the runtime "
                       "stage should copy is unclear", dirs)
    head = re.sub(r"\s+AS\s+\S+\s*$", "", head, flags=re.I)
    return found(head=head, image=fitting.stages(text)[0].image, body="\n".join(rest), dir=dirs[0],
                 kept="\n".join(x for x in rest if KEPT.match(x)))


def stages_node(src: Source, issue: RuleResult) -> Extract:
    """BLD-006: split the owner's Dockerfile in two and keep everything it says."""
    one = single_stage(src)
    if not one.ok:
        return one
    if not run_cmd(src.project.dockerfile):
        return unclear("the Dockerfile declares no CMD, so the runtime stage has no command")
    image, kept = one.values["image"], one.values["kept"].splitlines()
    build = "\n".join(x for x in instructions(one.values["body"])
                      if not re.match(r"(?:USER|EXPOSE|CMD|ENTRYPOINT|HEALTHCHECK)\b", x, re.I))
    user = [x for x in kept if x.upper().startswith("USER ")]
    who = user[-1].split()[1] if user else "node" if fitting.official(image, "node") else "1000:1000"
    keep = [x for x in kept if not x.upper().startswith("USER ")]
    start = next(i for i, x in enumerate(keep) if re.match(r"(?:CMD|ENTRYPOINT)\b", x, re.I))
    keep.insert(start, f"USER {who}")
    owner = who if ":" in who else f"{who}:{who}"
    return found(image=image, head=one.values["head"], build=build, dir=one.values["dir"],
                 owner=owner, kept="\n".join(keep), command=run_cmd(src.project.dockerfile) or "")


def stages_react(src: Source, issue: RuleResult) -> Extract:
    """BLD-012: build in one stage and serve the output from a static image."""
    one = single_stage(src)
    if not one.ok:
        return one
    if not fitting.official(one.values["image"], "node"):
        return unclear(f"the Dockerfile builds from {one.values['image']}, which is not the Node "
                       f"image, so the site cannot be built in it")
    # The owner's stage may only serve or develop. The build itself is known.
    return dockerfile_react(src, issue)


def secret_name(src: Source, issue: RuleResult) -> Extract:
    """SCR-002 and SCR-004: move a hardcoded credential to an environment key."""
    hits = [h for h in scan_project(src.root) if not h.borderline]
    if not hits:
        return unclear("no credential literal was found to move")
    target = hits[0]
    named = name_for(src, target.value)
    if not named.ok:
        return named
    key = named.values["key"]
    ref = ("import.meta.env." if issue.rule_id == "SCR-004" else "process.env.") + key
    return moved(src, target.file, target.line, target.value, lambda quote: ref,
                 key=key, masked=target.masked)


LOCAL = re.compile(r"^[a-z+]+://(?:localhost|127\.0\.0\.1|0\.0\.0\.0)(?::\d+)?(?:/[^@]*)?$", re.I)


def db_credentials(src: Source, issue: RuleResult) -> Extract:
    """CON-001: move an inline connection address or login to the environment.

    An address on the developer's own machine holds nothing secret, so it stays
    as the fallback and the project still runs there unchanged.
    """
    for file, tree in src.parsed.ok_trees():
        for call in astchecks.db_connects(tree):
            nodes = astchecks.connection_literals(tree, call)
            if not nodes:
                continue
            node = nodes[0]
            text = node["value"]
            if "://" in text:
                kinds = [k for k in src.declared if k.endswith(("_URL", "_URI", "_DSN"))]
                named = name_for(src, text)
                if named.ok and re.search(r"(URL|URI|DSN)$", named.values["key"]):
                    key = named.values["key"]
                elif len(kinds) > 1:
                    return unclear("more than one existing key could hold the connection string", sorted(kinds))
                else:
                    key = kinds[0] if kinds else prefix_of(src.declared) + "DATABASE_URL"
            else:
                prop = next((str((p.get("key") or {}).get("name")) for n in walk(tree.ast)
                             if n.get("type") == "ObjectExpression" for p in n.get("properties") or []
                             if (p.get("value") or {}).get("start") == node["start"]), "")
                key = "DB_" + {"username": "USER"}.get(prop, prop.upper())
            quoted = "" if not LOCAL.match(text) else text
            return moved(src, file, line_of(node) or 0, text,
                         lambda quote: f"process.env.{key}" + (f" || {quote}{quoted}{quote}" if quoted else ""),
                         key=key)
    return unclear("no inline connection string was found to move")


def pool_config(src: Source, issue: RuleResult) -> Extract:
    """CON-002: open a pool where the project opens its one connection.

    Both drivers give a pool the query method of a connection, so the calls that
    use it stay as they are. Calls only a single connection has are refused.
    """
    swaps = {"createConnection": "createPool", "Client": "Pool"}
    for file, tree in src.parsed.ok_trees():
        if astchecks.check_pool(tree, file).status is not Status.FAIL:
            continue
        code = fitting.read(src.root, file)
        used = {(name_of(n.get("callee")) or "").split(".")[-1] for n in walk(tree.ast)
                if n.get("type") == "CallExpression"}
        call = astchecks.db_connects(tree)[0]
        name = call["callee"]
        last = name.get("property") if name.get("type") == "MemberExpression" else name
        old = (last or {}).get("name")
        if old not in swaps:
            return unclear(f"the connection in {file} is opened in a form no pool replaces directly")
        single = {"beginTransaction", "commit", "rollback", "release", "changeUser"} & used
        if old == "createConnection" and "connect" in used:
            single.add("connect")
        if single or name.get("type") != "MemberExpression":
            return unclear(f"{file} relies on having one connection of its own, so a pool there would "
                           f"change what it does", sorted(single))
        a, b, text = code.swap(code.at(last["start"]), code.at(last["end"]), swaps[old])
        return found(file=file, anchor=f"{LINE}{a}", replaced=text)
    return unclear("no single connection was found to pool")


def version_prefix(src: Source, issue: RuleResult) -> Extract:
    """API-002: give every route a versioned address and keep the one it has.

    1.x renamed the first route, which took its old address away from whoever
    was calling it. A request under the versioned prefix is now handed back to
    the same app without the prefix, so both addresses reach the same code.
    """
    places = [m for m in mounted(src) if m[2] not in ("/health", "/healthz", "/metrics")]
    if not places:
        return unclear("the application mounts no paths to version")
    if [p for _, _, p in places if re.search(r"/v\d+(/|$)", p)]:
        return unclear("routes are already mounted under a versioned prefix")
    file = places[0][0]
    try:
        app = fitting.find_app(fitting.read(src.root, file))
    except fitting.FitError as exc:
        return unclear(str(exc))
    end = app.made["loc"]["end"]["line"]
    pad = app.code.indent(app.made)
    if any(p == "/api" or p.startswith("/api/") for _, _, p in places):
        prefix = "/api/v1"
        body = (f'{app.name}.use("{prefix}", (req, res, next) => {{\n'
                f'  req.url = "/api" + req.url;\n  {app.name}(req, res, next);\n}});')
    else:
        prefix = "/v1"
        body = f'{app.name}.use("{prefix}", (req, res, next) => {app.name}(req, res, next));'
    return found(file=file, anchor=f"{LINE}{end}", prefix=prefix,
                 replaced=fitting.indented(body, pad))


def to_env(src: Source, targets: list[tuple[str, dict]], what: str) -> Extract:
    """Move the host of the first address to the key all of them share."""
    if not targets:
        return unclear(f"no {what} was found")
    texts = [(name, node, astchecks.host_text(node)) for name, node in targets]
    roots = {re.match(r"(?:https?)://[^/?#]+", t).group(0) for _, _, t in texts}
    if len(roots) > 1:
        return unclear(f"{len(roots)} different hosts are called, so one key cannot hold them all",
                       sorted(roots))
    host = roots.pop()
    name, node, text = texts[0]
    key = "VITE_API_BASE_URL"
    code = fitting.read(src.root, name)
    source = code.of(node)
    if source[0] == "`":
        new = source.replace(host, f"${{import.meta.env.{key}}}", 1)
        if new == f"`${{import.meta.env.{key}}}`":
            new = f"import.meta.env.{key}"
    else:
        new = env_url(key, text, host, source[0])
    a, b, whole = code.swap(code.at(node["start"]), code.at(node["end"]), new)
    return found(file=name, anchor=f"{LINE}{a}" if a == b else f"{LINE}{a}-{b}", replaced=whole,
                 key=key, host=host, example=host)


def api_url(src: Source, issue: RuleResult) -> Extract:
    """ENV-004: move a request target to import.meta.env."""
    return to_env(src, [(n, node) for n, tree in src.parsed.ok_trees()
                        for node in astchecks.request_targets(tree)], "request to a literal host")


def backend_url(src: Source, issue: RuleResult) -> Extract:
    """ENV-005: move a backend host literal to an environment key."""
    return to_env(src, [(n, node) for n, tree in src.parsed.ok_trees()
                        for node in astchecks.backend_hosts(tree)], "backend host literal")


ROUTINES: dict[str, Callable[[Source, RuleResult], Extract]] = {
    "BLD-001": dockerfile_node,
    "ENV-001": env_template,
    "BLD-003": ci_workflow,
    "BLD-004": start_script,
    "BLD-006": stages_node,
    "SCR-002": secret_name,
    "CON-001": db_credentials,
    "CON-002": pool_config,
    "API-002": version_prefix,
    "BLD-007": dockerfile_react,
    "ENV-003": env_template,
    "BLD-010": ci_workflow,
    "BLD-012": stages_react,
    "ENV-004": api_url,
    "ENV-005": backend_url,
    "SCR-004": secret_name,
}


# --------------------------------------------------------------------------
# rendering the fix contract
# --------------------------------------------------------------------------

# The build stage uses the full Node image, which has the compiler and git that
# native packages and git dependencies need. The runtime stage is the slim image
# of the same system, so what was compiled in one runs in the other.
DOCKERFILE_NODE = """\
FROM node:{node} AS build
WORKDIR /app
{install}

FROM node:{node}-slim AS runtime
WORKDIR /app
RUN chown node:node /app
COPY --from=build --chown=node:node /app ./
ENV PORT=3000
EXPOSE 3000
USER node
CMD {command}
"""

DOCKERFILE_REACT = """\
FROM node:{node} AS build
WORKDIR /app
{install}
RUN {build}

FROM nginx:1.27-alpine AS runtime
COPY --from=build /app/{out} /usr/share/nginx/html
COPY {conf} /etc/nginx/conf.d/default.conf
RUN chown -R nginx:nginx /var/cache/nginx /var/log/nginx /etc/nginx/conf.d && touch /var/run/nginx.pid && chown nginx:nginx /var/run/nginx.pid
USER nginx
EXPOSE {port}
"""

WORKFLOW = """\
name: deploy
on:
  push:
    branches: [main]
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: "{node}"
{steps}
"""

STAGES_NODE = """\
{head} AS build
{build}

{head} AS runtime
WORKDIR {dir}
RUN chown {owner} {dir}
COPY --from=build --chown={owner} {dir} ./
{kept}
"""


@dataclass(frozen=True)
class Shape:
    """How a rule's extracted values become an instruction."""

    action: Action
    anchor: str
    body: str
    rationale: str
    path: str | None = None


SHAPES: dict[str, Shape] = {
    "BLD-001": Shape(Action.CREATE_FILE, "", DOCKERFILE_NODE,
                     "Builds the image from the project's own entry point and pinned runtime.",
                     "Dockerfile"),
    "BLD-007": Shape(Action.CREATE_FILE, "", DOCKERFILE_REACT,
                     "Builds the bundle and serves it from a static image.", "Dockerfile"),
    "BLD-003": Shape(Action.CREATE_FILE, "", WORKFLOW,
                     "Runs the project's own install and build steps on every push.",
                     ".github/workflows/deploy.yml"),
    "BLD-010": Shape(Action.CREATE_FILE, "", WORKFLOW,
                     "Runs the project's own install and build steps on every push.",
                     ".github/workflows/deploy.yml"),
    # The two stage bodies are whole Dockerfiles, so they replace the file
    # rather than being appended to the single stage one already there.
    "BLD-006": Shape(Action.CREATE_FILE, "", STAGES_NODE,
                     "Splits the build so tooling stays out of the runtime image.",
                     "Dockerfile"),
    "BLD-012": Shape(Action.CREATE_FILE, "", DOCKERFILE_REACT,
                     "Builds in one stage and serves the output from a static image.",
                     "Dockerfile"),
    "BLD-004": Shape(Action.REPLACE_BLOCK, "package:scripts", "{scripts}\n",
                     "Runs the entry point directly rather than through a development watcher.",
                     "package.json"),
    "ENV-001": Shape(Action.INSERT_AFTER, "file:end", "{keys}\n",
                     "Declares every environment key the code reads.", ".env.example"),
    "ENV-003": Shape(Action.INSERT_AFTER, "file:end", "{keys}\n",
                     "Declares every VITE_ key the code reads.", ".env.example"),
    # The literal rewrites name the line through moved, which supplies both
    # the anchor and the rewritten line.
    "SCR-002": Shape(Action.REPLACE_BLOCK, "{anchor}", "{replaced}\n",
                     "Moves the credential out of source and reads it from the environment."),
    "SCR-004": Shape(Action.REPLACE_BLOCK, "{anchor}", "{replaced}\n",
                     "Moves the credential out of source and reads it from the environment."),
    "CON-001": Shape(Action.REPLACE_BLOCK, "{anchor}", "{replaced}\n",
                     "Reads the connection string from the environment."),
    "CON-002": Shape(Action.REPLACE_BLOCK, "{anchor}", "{replaced}\n",
                     "Opens a pool where one connection was shared by every request."),
    "API-002": Shape(Action.INSERT_AFTER, "{anchor}", "{replaced}\n",
                     "Serves every route under a versioned prefix as well, so the API can change "
                     "safely and nobody who uses today's addresses loses them."),
    "ENV-004": Shape(Action.REPLACE_BLOCK, "{anchor}", "{replaced}\n",
                     "Reads the API base URL from the environment instead of a literal."),
    "ENV-005": Shape(Action.REPLACE_BLOCK, "{anchor}", "{replaced}\n",
                     "Reads the backend host from the environment instead of a literal."),
}


# The extraction_spec each routine implements, as the frozen store records it.
# Kept explicit so a test can hold this module and rules.py to each other.
SPECS: dict[str, str] = {
    "BLD-001": "ext.node.dockerfile",
    "ENV-001": "ext.node.env_keys",
    "BLD-003": "ext.node.ci_workflow",
    "BLD-004": "ext.node.start_script",
    "BLD-006": "ext.node.multistage_build",
    "SCR-002": "ext.node.secret_to_env_var",
    "CON-001": "ext.node.db_credentials",
    "CON-002": "ext.node.connection_pool",
    "API-002": "ext.node.api_version_prefix",
    "BLD-007": "ext.react.dockerfile",
    "ENV-003": "ext.react.env_keys",
    "BLD-010": "ext.react.ci_workflow",
    "BLD-012": "ext.react.multistage_build",
    "ENV-004": "ext.react.api_url_env_var",
    "ENV-005": "ext.react.backend_url_env_var",
    "SCR-004": "ext.react.secret_to_env_var",
}


def covers(rule_id: str) -> bool:
    """Whether this module owns a rule."""
    return rule_id in ROUTINES


def extract(src: Source, issue: RuleResult) -> Extract:
    """Run the routine for one issue.

    Raises when the rule is not DYNAMIC-PARAMETRIC or has no routine, so a
    misrouted issue fails loudly rather than producing a wrong fix.
    """
    rule = issue.rule
    if rule.fix_type is not FixType.DYNAMIC_PARAMETRIC:
        raise ExtractError(
            f"{rule.rule_id} is {rule.fix_type.value}, not DYNAMIC-PARAMETRIC"
        )
    routine = ROUTINES.get(rule.rule_id)
    if routine is None:
        raise ExtractError(f"no extraction routine for {rule.rule_id}")
    return routine(src, issue)


def render(src: Source, issue: RuleResult) -> Instruction:
    """Build the fix instruction once extraction has succeeded.

    Raises when extraction refused, since the caller must handle that as manual
    review rather than turn it into a fix.
    """
    got = extract(src, issue)
    if not got.ok:
        raise ExtractError(f"{issue.rule_id}: {got.reason}")

    shape = SHAPES[issue.rule_id]
    where = issue.where[0] if issue.where else None
    path = shape.path or got.values.get("file") or (where.file if where else None)
    if not path:
        raise ExtractError(f"{issue.rule_id}: nothing names the file to change")

    action, anchor = shape.action, shape.anchor.format(**got.values)
    if path == ".env.example" and not (src.root / path).is_file():
        # A project may keep its template under another of the usual names.
        path = next((n for n in (".env.sample", ".env.template") if (src.root / n).is_file()), path)
    if action is Action.INSERT_AFTER and anchor == "file:end" and not (src.root / path).is_file():
        # The end of a file that does not exist yet is the start of a new one,
        # for example an .env.example the project never had.
        action, anchor = Action.CREATE_FILE, ""

    return Instruction(
        rule_id=issue.rule_id,
        action=action,
        file_path=path,
        anchor=anchor,
        content=shape.body.format(**got.values),
        rationale=shape.rationale,
        constraint=CONSTRAINT,
        env=tuple(got.values[k] + (f"={got.values['example']}" if "example" in got.values else "")
                  for k in ("key",) if k in got.values),
    )


# --------------------------------------------------------------------------
# the integration point dispatch.py wired
# --------------------------------------------------------------------------

Apply = Callable[[Instruction], bool]


def resolver(apply: Apply, root: str | Path):
    """Build a resolve step for DYNAMIC-PARAMETRIC issues, shaped for loop.py.

    Follows the pattern of templates.py. It takes the project root as well as
    the apply step, because unlike a STATIC template these routines have to read
    the codebase.

    An ambiguous extraction is reported blocked, not unresolved. Retrying would
    re-read the same unchanged codebase and refuse again, so spending the rest
    of the budget on it would only delay the manual review the developer needs.

    The project is read again on every attempt rather than once. These routines
    derive their parameters from the codebase, and the codebase changes as
    earlier fixes land, so a cached read would give a later rule a stale view.
    BLD-006 restructuring a Dockerfile that BLD-001 has just created is the
    obvious case.
    """
    from prodpilot.loop import Outcome, Step

    def resolve(issue: RuleResult, attempt: int) -> Step:
        try:
            src = load(root)
        except (OSError, NotADirectoryError) as exc:
            return Step(Outcome.BLOCKED, f"cannot read the project: {exc}")
        try:
            got = extract(src, issue)
        except ExtractError as exc:
            return Step(Outcome.BLOCKED, str(exc))
        if not got.ok:
            detail = got.reason
            if got.candidates:
                detail += ". Candidates: " + ", ".join(got.candidates)
            return Step(Outcome.BLOCKED, detail)
        try:
            instruction = render(src, issue)
        except ExtractError as exc:
            return Step(Outcome.BLOCKED, str(exc))
        try:
            passed = apply(instruction)
        except Exception as exc:
            logger.warning("applying %s raised: %s", issue.rule_id, exc)
            return Step(Outcome.UNRESOLVED, f"applying the fix raised: {exc}")
        if passed:
            return Step(Outcome.RESOLVED, f"{instruction.action.value} applied and verified")
        return Step(Outcome.UNRESOLVED, "the rule still fails after the change")

    return resolve


def parametric_rules():
    """Every DYNAMIC-PARAMETRIC rule in the frozen store, for coverage checks."""
    from prodpilot.rules import ALL_RULES

    return tuple(r for r in ALL_RULES if r.fix_type is FixType.DYNAMIC_PARAMETRIC)
