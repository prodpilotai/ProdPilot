"""Whether a set of changes left what the project does as it was.

A rule's checker reads source and answers for its own rule. It cannot say that
the project still installs, starts and gives the same answers. This module asks
the project: it runs it as it was at a Git ref and as it is now, each in its own
container from a read only mount, sends both the same requests, and compares.

What is compared
----------------
Express: the install, the start, and every GET address the original answered
below 400, by status, content type and the shape of a JSON body, which is its
keys and the types of its values. Values differ between two honest answers, so
they are not compared, and an address whose own two answers differ is left out.
React: Render's build command.

What it does not do
-------------------
It sends only GET requests, because a check must not write. It supplies no
database, so an application that stops without one is reported as not judged,
never as unchanged.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from prodpilot import astchecks, builds
from prodpilot.builds import Run
from prodpilot.ci import checkout
from prodpilot.detection import detect_stack
from prodpilot.jsparse import name_of, walk

logger = logging.getLogger(__name__)

TIMEOUT = 900
ASKS = 60
MARK = "@@prodpilot@@"

# Runs inside the container, on whatever Node the project asks for, so it keeps
# to what Node 10 understands. The port is read from the kernel's own table: an
# application may ignore PORT, and that is not this module's question.
PROBE = r"""
const fs = require("fs"), http = require("http"), cp = require("child_process");
const asks = JSON.parse(process.env.ASKS), out = { started: false, answers: {} };
const open = () => { const found = [];
  for (const f of ["/proc/net/tcp", "/proc/net/tcp6"]) { try {
    for (const l of fs.readFileSync(f, "utf8").split("\n").slice(1)) { const c = l.trim().split(/\s+/);
      if (c[3] === "0A") found.push(parseInt(c[1].split(":")[1], 16)); } } catch (e) {} }
  return found; };
const shape = (v, d) => v === null || typeof v !== "object" ? typeof v : d > 3 ? "deep"
  : Array.isArray(v) ? (v.length ? [shape(v[0], d + 1)] : [])
  : Object.keys(v).sort().reduce((o, k) => { o[k] = shape(v[k], d + 1); return o; }, {});
const get = (port, path) => new Promise((done) => {
  const req = http.get({ host: "localhost", port, path, timeout: 10000 }, (res) => { let body = "";
    res.setEncoding("utf8"); res.on("data", (x) => { if (body.length < 2e6) body += x; });
    res.on("error", () => done(["cut"]));
    res.on("end", () => { let s = null; try { s = shape(JSON.parse(body), 0); } catch (e) {}
      done([res.statusCode, String(res.headers["content-type"] || "").split(";")[0], s]); }); });
  req.on("timeout", () => req.destroy ? req.destroy() : req.abort()); req.on("error", () => done(["no answer"])); });
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const had = open();
  const app = cp.spawn("npm", ["start"], { env: Object.assign({}, process.env, { PORT: "10000" }), stdio: ["ignore", 2, 2] });
  let gone = false; app.on("exit", () => { gone = true; });
  let ports = [];
  for (let i = 0; i < 120 && !ports.length && !gone; i++) { await wait(500); ports = open().filter((p) => had.indexOf(p) < 0); }
  const port = ports.indexOf(10000) >= 0 ? 10000 : ports[0];
  if (port) { await wait(1500); out.started = !gone;
    for (const path of asks) { const a = await get(port, path), b = await get(port, path);
      if (JSON.stringify(a) === JSON.stringify(b)) out.answers[path] = a; } }
  console.log("\n" + process.env.MARK + JSON.stringify(out)); process.exit(0);
})();
"""


@dataclass(frozen=True)
class Seen:
    """What one copy of the project did."""

    installed: bool = False
    started: bool = False
    answers: dict[str, list] = field(default_factory=dict)
    reason: str = ""


@dataclass(frozen=True)
class Result:
    """Both copies side by side."""

    project: str
    ref: str
    judged: bool
    compared: int = 0
    changes: tuple[str, ...] = ()
    detail: str = ""

    @property
    def same(self) -> bool:
        return self.judged and not self.changes

    def to_dict(self) -> dict[str, object]:
        return {"project": self.project, "ref": self.ref, "judged": self.judged, "same": self.same,
                "compared": self.compared, "changes": list(self.changes), "detail": self.detail}

    def summary(self) -> str:
        if not self.judged:
            return f"{self.project}: not judged, {self.detail}"
        if self.same:
            return f"{self.project}: behaves as it did at {self.ref}, {self.detail}"
        return "\n".join([f"{self.project}: changed since {self.ref}", *(f"  {c}" for c in self.changes)])


def addresses(root: Path) -> list[str]:
    """GET addresses worth asking for: every one registered, alone and under
    every prefix something is mounted at. One that does not exist answers 404 on
    both sides and is not compared, so asking too much does no harm."""
    paths, mounts = ["/"], []
    for _, tree in astchecks.load_sources(root).ok_trees():
        for call in astchecks.routes(tree):
            if (name_of(call.get("callee")) or "").lower().endswith((".get", ".all")):
                paths += astchecks.paths_of(call["arguments"][0])
        for node in walk(tree.ast):
            args = node.get("arguments") or []
            if node.get("type") == "CallExpression" and len(args) > 1 and (name_of(node.get("callee")) or "").endswith(".use"):
                mounts += [p.rstrip("/") for p in astchecks.paths_of(args[0]) if p.startswith("/")]
    both = paths + [f"{m}/{p.lstrip('/')}" for m in dict.fromkeys(mounts) if m for p in paths]
    plain = (re.sub(r":\w+(\([^)]*\))?\??", "1", p) for p in both)
    # A pattern is not an address, and one that could log out or delete is left alone.
    return [p for p in dict.fromkeys(plain) if re.fullmatch(r"/[\w./~-]*", p)
            and not re.search(r"delete|remove|logout|destroy|reset", p, re.I)][:ASKS]


def observe(root: Path, stack: str, asks: list[str], run: Run = builds.docker) -> Seen:
    """Install and start one copy, and record its answers."""
    if stack != "node_express":
        found = builds.check(root, stack, run)
        return Seen(installed=found.built == 1, started=found.built == 1, reason=found.reason)
    known = builds.images(run)
    ask, _ = builds.requested(root)
    image = known.get(builds.major(ask, sorted(known))) or known.get(builds.DEFAULT) or known[max(known)]
    script = f'cp -a /src/. /app && cd /app && {{ {builds.command(stack)}; }} >&2 && echo {MARK}installed && node -e "$PROBE"'
    code, out = run(["run", "--rm", "--init", "--name", f"pp-behave-{uuid.uuid4().hex[:12]}", "-v", f"{root}:/src:ro",
                     "-e", f"PROBE={PROBE}", "-e", f"ASKS={json.dumps(asks)}", "-e", f"MARK={MARK}",
                     image, "sh", "-c", script], TIMEOUT)
    if f"{MARK}installed" not in out:
        return Seen(reason="it did not finish in time" if code is None else builds.cause(out))
    line = next((x for x in out.splitlines() if x.startswith(MARK + "{")), None)
    if line is None:
        return Seen(installed=True, reason="it did not finish in time" if code is None else "the probe did not answer")
    said = json.loads(line[len(MARK):])
    return Seen(True, said["started"], said["answers"], "" if said["started"] else builds.cause(out.split(line)[-1]))


def compare(before: Seen, after: Seen) -> tuple[str, ...]:
    """What worked before and is different now, one line each."""
    if not before.installed:
        return ()
    if not after.installed:
        return (f"it no longer installs or builds: {after.reason}",)
    if not before.started:
        return ()
    if not after.started:
        return (f"it no longer starts: {after.reason}",)
    out = []
    for path, was in before.answers.items():
        now = after.answers.get(path)
        if not isinstance(was[0], int) or was[0] >= 400 or now == was:
            continue
        if now is None:
            out.append(f"GET {path} no longer gives the same answer twice")
            continue
        what = next(name for name, a, b in zip(("status", "content type", "JSON shape"), was, [*now, None, None]) if a != b)
        at = ("status", "content type", "JSON shape").index(what)
        out.append(f"GET {path} changed its {what}, {json.dumps(was[at])[:120]} to {json.dumps([*now, None, None][at])[:120]}")
    return tuple(out)


def check(root: str | Path, ref: str = "HEAD", run: Run = builds.docker) -> Result:
    """Compare the project on disk with the same project at a Git ref.

    Raises CIError when there is no such ref, and BuildError when Docker cannot
    run, since neither says anything about the project.
    """
    base = Path(root).resolve()
    with checkout(base, ref) as (old, _):
        stack = detect_stack(old).stack.value
        asks = addresses(old) if stack == "node_express" else []
        before = observe(old, stack, asks, run)
    after = observe(base, stack, asks, run)
    changes = compare(before, after)
    compared = sum(isinstance(a[0], int) and a[0] < 400 for a in before.answers.values())
    if not before.installed or not before.started:
        return Result(base.name, ref, False, detail=f"at {ref} it does not "
                      f"{'start' if before.installed else 'install or build'} here: {before.reason}")
    said = f"{compared} address(es) answered the same" if asks else "it still builds"
    logger.info("%s: %d change(s) in behaviour since %s", base.name, len(changes), ref)
    return Result(base.name, ref, True, compared, changes, said)
