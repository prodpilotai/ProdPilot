"""An executor for the first form of the fix contract.

In production the IDE agent applies the change. Two things need the change made
without an agent: the automated tests, which run the loop end to end, and the
dry-run preview, which applies every contract to a throwaway copy of the project
to show the diff. Both use this module, which executes the contract literally:
create the file, or place the content at the named anchor, exactly as the
instruction says and with nothing else touched.

Moved here from tests/apply.py in 1.1 so the preview and the tests share one
implementation. tests/apply.py re-exports it unchanged.

This is not a stand in for verification. Verification in that run is the real
verify.check, over the real files this writes. What this replaces is only the
hand that edits the file, and for a content contract that hand has no judgement
to exercise: the instruction fully determines the change, so an agent applying
it correctly would produce what this produces.

It follows the whole contract, including its constraint. Content already in
place is left alone, so a retry never duplicates it, and any package the
contract lists that package.json does not declare is added to its dependencies.
An anchor that names a statement covers the whole statement, however many lines
it spans, so nothing is inserted into the middle of one.

It cannot author a constraint contract, because that form deliberately carries
no content. A delegated rule therefore comes back unapplied, which is honest
rather than convenient: the loop then retries it, exhausts the budget, and
records it for manual review.

Anchors it cannot place are refused the same way. A refusal here leaves the rule
failing, which the verifier then reports on its own.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from prodpilot.astchecks import declared_keys
from prodpilot.dispatch import Claim, Fix, Form
from prodpilot.templates import LINE, Action

SPAN = re.compile(re.escape(LINE) + r"(\d+)(?:-(\d+))?$")
APP = re.compile(r"\b(?:const|let|var)\s+(\w+)\s*=\s*express\s*\(\s*\)")
ROUTE = re.compile(r"^\s*\w+\.(?:get|post|put|patch|delete|use|all)\s*\(")
PATHED = re.compile(r"""^\s*\w+\.(?:get|post|put|patch|delete|head|options|all)\s*\(\s*["'`]/""")
LISTEN = re.compile(r"^\s*(?:(?:const|let|var)\s+\w+\s*=\s*)?\w+\.listen\s*\(")
CORS = re.compile(r"^\s*\w+\.use\s*\(.*\bcors\b")
CMD = re.compile(r"^\s*(?:CMD|ENTRYPOINT)\b")


def load(path: Path) -> tuple[str, str]:
    """A file's text with plain line ends, and the line end it uses on disk."""
    raw = path.read_bytes().decode("utf-8")
    return raw.replace("\r\n", "\n"), "\r\n" if "\r\n" in raw else "\n"


def store(path: Path, text: str, ending: str = "\n") -> None:
    """Write text with the given line ends, whatever the platform's own are."""
    path.write_bytes(text.replace("\n", ending).encode("utf-8"))


def span(anchor: str) -> tuple[int, int] | None:
    """The first and last line a line anchor names."""
    hit = SPAN.match(anchor)
    return (int(hit[1]), int(hit[2] or hit[1])) if hit else None


def merge(text: str, anchor: str, content: str) -> str | None:
    """Set the keys a package.json contract carries, replacing old values.

    Inserting text would leave a key that is already there twice, and the second
    one, the old one, is the one npm reads.
    """
    try:
        data = json.loads(text)
        new = json.loads("{" + content.strip().strip("{}").rstrip().rstrip(",") + "}"
                         if anchor == "package:scripts" else "{" + content.strip().rstrip(",") + "}")
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if anchor == "package:scripts":
        if not isinstance(data.get("scripts"), dict):
            data["scripts"] = {}
        put(data["scripts"], new)
    else:
        for key, value in new.items():
            old = data.get(key)
            data[key] = {**old, **value} if isinstance(old, dict) and isinstance(value, dict) else value
    return dump(data, text)


def put(block: dict, new: dict) -> None:
    """Add keys to a block of package.json, in order where the block is in order.

    npm keeps dependencies sorted, and some projects' lint step refuses a
    manifest that is not.
    """
    sort = list(block) == sorted(block)
    block.update(new)
    if sort:
        for key in sorted(block):
            block[key] = block.pop(key)


def dump(data: dict, like: str) -> str:
    """JSON with the indent and the final line end the file had."""
    pad = re.search(r"^([ \t]+)\S", like, re.M)
    out = json.dumps(data, indent=pad[1] if pad else 2, ensure_ascii=False)
    return out + ("\n" if like.endswith("\n") or not like else "")


def with_imports(text: str, wanted: list[str]) -> str:
    """Add each import the file does not have yet, beside the ones it has."""
    lines = text.splitlines()
    new = [x for x in wanted if x not in lines]
    if not new:
        return text
    at = first(lines, re.compile(r"^import\b"))
    if at is None:
        at = 0
        while at < len(lines) and re.match(r"#!|\s*[\"']use strict[\"'];?\s*$|\s*$", lines[at]):
            at += 1
    lines[at:at] = new
    return "\n".join(lines) + "\n"


def end_of(lines: list[str], start: int) -> int:
    """The last line of the statement that begins on start.

    Counts brackets outside strings and line comments until they balance, which
    is enough for the statements these anchors name.
    """
    depth = 0
    quote = None
    for i in range(start, len(lines)):
        line = lines[i]
        j = 0
        while j < len(line):
            ch = line[j]
            if quote:
                if ch == "\\":
                    j += 2
                    continue
                if ch == quote:
                    quote = None
            elif ch in "\"'`":
                quote = ch
            elif line.startswith("//", j):
                break
            elif ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            j += 1
        if quote != "`":
            quote = None
        if depth <= 0:
            return i
    return start


def first(lines: list[str], pattern: re.Pattern, start: int = 0) -> int | None:
    return next((i for i in range(start, len(lines)) if pattern.search(lines[i])), None)


def present(text: str, content: str) -> bool:
    """Whether content already sits in the file, line for line."""
    want = [line.strip() for line in content.splitlines() if line.strip()]
    have = [line.strip() for line in text.splitlines()]
    size = len(want)
    return not want or any(have[i:i + size] == want for i in range(len(have) - size + 1))


def insertion(lines: list[str], anchor: str) -> int | None:
    """The line index content goes in front of, or None when it cannot be found."""
    if anchor == "docker:before-cmd":
        return first(lines, CMD)
    if anchor == "express:before-routes":
        app = first(lines, APP)
        if app is None:
            return None
        route = first(lines, PATHED, app + 1)
        return route if route is not None else end_of(lines, app) + 1
    if anchor == "express:after-routes":
        hits = [i for i, line in enumerate(lines) if ROUTE.match(line)]
        return end_of(lines, hits[-1]) + 1 if hits else None
    if anchor == "express:after-listen":
        at = first(lines, LISTEN)
        return None if at is None else end_of(lines, at) + 1
    return None


def place(text: str, anchor: str, content: str) -> str | None:
    """Insert content at a named anchor, or return None when it cannot be found."""
    if anchor in ("package:root", "package:scripts"):
        return merge(text, anchor, content)
    if present(text, content):
        return text
    body = content.rstrip("\n")
    if span(anchor):
        at = span(anchor)[1]
        lines = text.splitlines()
        if at > len(lines):
            return None
        lines.insert(at, body)
        return "\n".join(lines) + "\n"
    if anchor == "file:end":
        return text.rstrip("\n") + "\n" + body + "\n"
    lines = text.splitlines()
    at = insertion(lines, anchor)
    if at is None:
        return None
    lines.insert(at, body)
    return "\n".join(lines) + "\n"


def replace(text: str, anchor: str, content: str) -> str | None:
    """Replace the block an anchor names with new content."""
    if anchor in ("package:root", "package:scripts"):
        return merge(text, anchor, content)
    body = content.rstrip("\n")
    if span(anchor):
        a, b = span(anchor)
        lines = text.splitlines()
        if not 0 < a <= b <= len(lines):
            return None
        lines[a - 1:b] = [body]
        return "\n".join(lines) + ("\n" if text.endswith("\n") else "")
    if present(text, content):
        return text
    if anchor == "file:end":
        return text.rstrip("\n") + "\n" + body + "\n"
    lines = text.splitlines()
    if anchor in ("express:listen-call", "express:cors-call"):
        at = first(lines, LISTEN if anchor == "express:listen-call" else CORS)
        if at is None:
            if anchor == "express:cors-call":
                return place(text, "express:before-routes", content)
            return None
        lines[at:end_of(lines, at) + 1] = [body]
    else:
        return None
    return "\n".join(lines) + "\n"


def declare(root: Path, packages: dict[str, str]) -> list[str]:
    """Add each listed package the manifest's dependencies do not name yet."""
    path = root / "package.json"
    if not packages or not path.is_file():
        return []
    text, ending = load(path)
    data = json.loads(text)
    deps = data.setdefault("dependencies", {})
    # The source may already load a package that is only declared for development,
    # which a production install leaves out. It moves, at the version it has.
    dev = data.get("devDependencies") or {}
    packages = {name: dev.get(name, spec) for name, spec in packages.items()}
    added = [name for name in packages if name not in deps]
    put(deps, {name: packages[name] for name in added})
    for name in added:
        dev.pop(name, None)
    if added:
        store(path, dump(data, text), ending)
    return added


def declare_keys(root: Path, keys: list[str]) -> list[str]:
    """Add each listed key an existing .env.example does not declare yet, as KEY=.

    A missing .env.example is left missing: creating it is ENV-001's own fix,
    which declares every key the code reads, these included.
    """
    path = next((root / n for n in (".env.example", ".env.sample", ".env.template")
                 if (root / n).is_file()), None)
    if not keys or path is None:
        return []
    text, ending = load(path)
    known = declared_keys(text)
    added = [key for key in keys if key.split("=", 1)[0] not in known]
    if added:
        lead = "" if not text or text.endswith("\n") else "\n"
        store(path, text + lead + "".join(f"{key if '=' in key else key + '='}\n" for key in added), ending)
    return [key.split("=", 1)[0] for key in added]


def write(root: Path, fix: Fix) -> str:
    """Carry out one content contract. Returns what was done, or why it was not."""
    body = fix.body
    target = root / body["file_path"]
    action = body["action"]

    if action == Action.CREATE_FILE.value:
        if target.is_file() and load(target)[0] == body["content"]:
            done = f"{body['file_path']} already holds this content"
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            store(target, body["content"])
            done = f"created {body['file_path']}"
    else:
        if not target.is_file():
            return f"no file at {body['file_path']}"
        text, ending = load(target)
        if action == Action.INSERT_AFTER.value:
            updated = place(text, body["anchor"], body["content"])
        elif action == Action.REPLACE_BLOCK.value:
            updated = replace(text, body["anchor"], body["content"])
        else:
            return f"unknown action {action}"
        if updated is None:
            return f"could not locate the anchor {body['anchor']} in {body['file_path']}"
        updated = with_imports(updated, list(body.get("imports") or []))
        if updated == text:
            done = f"the content is already in place in {body['file_path']}"
        else:
            store(target, updated, ending)
            done = f"{action} at {body['anchor']} in {body['file_path']}"

    added = declare(root, body.get("packages") or {})
    if added:
        done += f", and declared {', '.join(added)} in package.json"
    keys = declare_keys(root, list(body.get("env") or []))
    if keys:
        done += f", and declared {', '.join(keys)} in .env.example"
    return done


def applier(root: str | Path):
    """Build the agent seam for one project."""
    base = Path(root)

    def agent(fix: Fix) -> Claim:
        if fix.form is Form.CONSTRAINT:
            return Claim(fix.rule_id, False, "a constraint contract needs an author")
        try:
            done = write(base, fix)
        except (OSError, ValueError) as exc:
            return Claim(fix.rule_id, False, f"writing failed: {exc}")
        applied = not done.startswith(("could not", "no file", "unknown"))
        return Claim(fix.rule_id, applied, done)

    return agent
