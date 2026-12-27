"""Keep the lockfile in step with package.json.

Some fixes add a package. The manifest then names one the lockfile does not, and
an install held to the lockfile, npm ci in the project's own Dockerfile and
workflow, refuses to run. No rule sees that, so it is checked here, by reading
both files, and put right with the project's own package manager.

The manager runs in the same Node container module builds uses, with install
scripts off, on a copy. The project itself is mounted read only: what comes back
is the text of the new lockfile, and only that file is written.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from prodpilot import builds, extraction
from prodpilot.applying import store
from prodpilot.builds import BuildError, Run

logger = logging.getLogger(__name__)

FIELDS = ("dependencies", "devDependencies", "optionalDependencies")
TIMEOUT = 600
START, END = "=====prodpilot lockfile=====", "=====prodpilot end====="

# What rewrites the lockfile alone. yarn 1 has no such mode, so it installs.
REFRESH = {"npm": "npm install --package-lock-only --ignore-scripts --no-audit --no-fund",
           "pnpm": "pnpm install --lockfile-only --ignore-scripts",
           "yarn": "yarn install --ignore-scripts --non-interactive",
           "berry": "yarn install --mode=update-lockfile"}


@dataclass(frozen=True)
class State:
    """How a project's lockfile stands against its package.json."""

    lock: str = ""
    missing: tuple[str, ...] = ()
    command: str = ""
    reason: str = ""

    @property
    def ok(self) -> bool:
        return not self.missing

    @property
    def detail(self) -> str:
        if self.ok:
            return f"{self.lock} is in step with package.json" if self.lock else "no lockfile to keep in step"
        why = f" It could not be updated: {self.reason}." if self.reason else ""
        return (f"{self.lock} does not hold {', '.join(self.missing)} as package.json asks for, "
                f"so an install held to it stops. Run: {self.command}.{why}")

    def to_dict(self) -> dict[str, object]:
        return {"lockfile": self.lock, "in_step": self.ok, "missing": list(self.missing),
                "command": self.command, "detail": self.detail}


def wanted(pkg: dict) -> dict[str, str]:
    """Every package the manifest asks to be installed, with its range."""
    out: dict[str, str] = {}
    for field in FIELDS:
        held = pkg.get(field)
        if isinstance(held, dict):
            out.update({k: v for k, v in held.items() if isinstance(v, str)})
    return out


def locked(manager: str, text: str, pkg: dict) -> set[str]:
    """Which of the packages asked for the lockfile answers, by name and range."""
    asked = wanted(pkg)
    if manager == "npm":
        data = json.loads(text)
        if isinstance(data.get("packages"), dict):
            top = data["packages"].get("") or {}
            held = wanted(top)
            # One the lockfile still counts as a development package is left out
            # of a production install, whatever the manifest says.
            dev = set(top.get("devDependencies") or {}) & set(pkg.get("dependencies") or {})
            return {k for k, v in asked.items() if held.get(k) == v and k not in dev}
        # Version 1 records what was installed and not the range asked for.
        return {k for k in asked if k in (data.get("dependencies") or {})}
    if manager == "yarn":
        heads = " ".join(re.findall(r"^\S.*:\s*$", text, re.M)).replace('"', " ").replace(",", " ").split()
        keys = {re.sub(r"@npm:", "@", h).rstrip(":") for h in heads}
        return {k for k, v in asked.items() if f"{k}@{v.removeprefix('npm:')}" in keys
                or not re.match(r"^[\^~<>=\d*vx]", v)}
    return {k for k in asked if re.search(rf"^\s+['\"]?{re.escape(k)}['\"]?:", text, re.M)}


def state(root: str | Path) -> State:
    """Compare a project's lockfile with its package.json. Reads, never writes."""
    base = Path(root)
    try:
        src = extraction.load(base)
        pm = extraction.manager(src)
        name = pm.values.get("lock") if pm.ok else ""
        if not name:
            return State()
        kind = pm.values["manager"]
        held = locked(kind, (base / name).read_text(encoding="utf-8", errors="replace"), src.pkg)
    except (OSError, ValueError, extraction.ExtractError) as exc:
        logger.warning("cannot compare the lockfile of %s: %s", base, exc)
        return State()
    return State(name, tuple(sorted(set(wanted(src.pkg)) - held)), REFRESH["berry" if pm.values.get("berry") else kind])


def refresh(root: str | Path, run: Run = builds.docker) -> State:
    """Update a lockfile that is out of step, and answer how it stands afterwards.

    A manager that refuses leaves the file as it was, and its reason comes back
    with the state: packages that do not fit together are worth knowing about.
    """
    base = Path(root).resolve()
    now = state(base)
    if now.ok:
        return now
    src = extraction.load(base)
    pm = extraction.manager(src)
    steps = [extraction.setup_of(src, pm), now.command]
    if pm.values["manager"] == "npm":
        # An npm that writes version 3 would otherwise rewrite the whole of an older file.
        version = json.loads((base / now.lock).read_text(encoding="utf-8", errors="replace")).get("lockfileVersion")
        if version in (1, 2, 3):
            steps[-1] += f" --lockfile-version={version}"
        # npm writes a lockfile for packages that do not fit together, and then
        # refuses to install from it. The one the project had may still work.
        steps.append("npm ci --dry-run --ignore-scripts --no-audit --no-fund")
    # The copy leaves out what the manager does not read and may be large.
    script = ("mkdir /app && cd /src && tar -c --exclude=./node_modules --exclude=./.git . | tar -x -C /app && cd /app && "
              + " && ".join(f"{s} >&2" for s in steps if s)
              + f" && echo '{START}' && cat '{now.lock}' && echo && echo '{END}'")
    try:
        known = builds.images(run)
        ask, _ = builds.requested(base)
        image = known.get(builds.major(ask, sorted(known))) or known.get(builds.DEFAULT) or known[max(known)]
        code, out = run(["run", "--rm", "--name", f"pp-lock-{uuid.uuid4().hex[:12]}",
                         "-v", f"{base}:/src:ro", image, "sh", "-c", script], TIMEOUT)
    except BuildError as exc:
        return State(now.lock, now.missing, now.command, str(exc))
    if code != 0 or START not in out:
        why = "it did not finish in time" if code is None else builds.cause(out)
        logger.warning("the lockfile of %s was not updated: %s", base.name, why)
        return State(now.lock, now.missing, now.command, why)
    text = out.split(START, 1)[1].split(END, 1)[0].strip("\r\n") + "\n"
    store(base / now.lock, text)
    return state(base)
