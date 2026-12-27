"""JavaScript parsing for the audit engine.

This module turns JavaScript source into an ESTree tree. It runs no rule
checks.

Why acorn and not esprima
-------------------------
The design names "esprima/acorn". Both were tested against syntax that real
vibe-coded projects contain, and only one of them holds up from Python.

The esprima Python port (PyPI "esprima", 4.0.1) stops at ECMAScript 2017. It
fails on optional chaining, nullish coalescing, class fields, dynamic import and
JSX fragments. Every one of those is ordinary in code an AI assistant writes
today, so a parser that rejects them would report a syntax error on projects
that are perfectly valid. The "esprima2" fork reaches ES2025 but installs into
the same "esprima" import name as the official package, so whichever was
installed last wins. A dependency that resolves differently depending on install
order is not something to ship.

acorn is the other tool the design names, so this is a choice between the two
options already considered rather than a substitution. It parses every case
tested, JSX fragments included, and it is the parser eslint, webpack and rollup
are built on.

Acorn is JavaScript, so it runs under Node. That adds no requirement in
practice: the design supports exactly Node.js 20 with Express and React 18 with
Vite, and neither can be built or run without Node. Any project ProdPilot audits
already has it.

acorn and acorn-jsx are vendored under vendor/node_modules so no npm install is
needed and the parse is offline and deterministic.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import threading
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

VENDOR = Path(__file__).resolve().parent / "vendor"
SCRIPT = VENDOR / "parse.mjs"

# A parse should take milliseconds. This ceiling only exists so a pathological
# file cannot hang the audit.
TIMEOUT = 30


class ParseError(Exception):
    """Raised when the parser could not be run at all.

    A file that fails to parse is not this. That is a normal result carried on
    Tree.ok, because unparseable source is a property of the project under
    audit. This is for a broken toolchain: Node missing, the vendored script
    gone, or the subprocess failing to return usable output.
    """


class NodeMissing(ParseError):
    """Raised when no Node runtime can be found on PATH."""


@dataclass(frozen=True)
class Tree:
    """One parsed source file, or the reason it could not be parsed."""

    ok: bool
    ast: dict | None = None
    source_type: str | None = None
    error: str | None = None
    line: int | None = None
    column: int | None = None
    path: str | None = None

    def body(self) -> list[dict]:
        """Top level statements, or an empty list when the parse failed."""
        if not self.ok or not self.ast:
            return []
        return self.ast.get("body", [])


def node_path() -> str:
    """Locate the Node executable.

    Raises NodeMissing rather than returning None, so a caller cannot proceed
    on the assumption that a parse will work.
    """
    found = shutil.which("node")
    if not found:
        raise NodeMissing(
            "Node is required to parse JavaScript and was not found on PATH. "
            "Both supported stacks need Node to build, so installing Node 20 "
            "or later resolves this."
        )
    return found


# What the parser said about each text, by the text itself. It depends on the
# text alone, and the loop audits a project after every change while nearly all
# of its files stay the same. Callers read the trees and never change them.
_kept: OrderedDict[tuple[str, str], dict] = OrderedDict()
KEPT = 1024
# Twice the files of the largest project read so far: its files and their older texts.
_room = 0
_lock = threading.Lock()
# How much source one process is given, in characters.
BATCH = 1_000_000


def keep(exe: str, src: str, raw: dict) -> None:
    with _lock:
        _kept[exe, src] = raw
        _kept.move_to_end((exe, src))
        while len(_kept) > max(KEPT, _room):
            _kept.popitem(last=False)


def run_parser(exe: str, text: str, *flags: str) -> str:
    """The parser's output for one input. Raises ParseError when it cannot run."""
    try:
        proc = subprocess.run(
            [exe, str(SCRIPT), *flags],
            # Bytes, because text mode on Windows turns every line end into two
            # characters and each position in the tree would be off by its line.
            input=text.encode("utf-8", "surrogatepass"),
            capture_output=True,
            timeout=TIMEOUT,
            cwd=str(VENDOR),
        )
    except subprocess.TimeoutExpired as exc:
        raise ParseError(f"parsing timed out after {TIMEOUT}s") from exc
    except OSError as exc:
        raise ParseError(f"could not run the parser: {exc}") from exc
    if proc.returncode != 0:
        raise ParseError(
            f"parser exited {proc.returncode}: {proc.stderr.decode('utf-8', 'replace').strip()[:400]}"
        )
    return proc.stdout.decode("utf-8")


def parsed(exe: str, src: str) -> dict:
    """What the parser says about one text.

    An error is raised, not kept, so a parser that could not run is asked again.
    """
    raw = _kept.get((exe, src))
    if raw is None:
        try:
            raw = json.loads(run_parser(exe, src))
        except json.JSONDecodeError as exc:
            raise ParseError(f"parser returned output that is not JSON: {exc}") from exc
    keep(exe, src, raw)
    return raw


def parse_ahead(exe: str, texts: list[str]) -> None:
    """Parse many texts with a few processes, so that parsed() has them ready.

    Only a shortcut: a batch that fails is left out, and its texts are then
    parsed one at a time, which finds the one at fault.
    """
    global _room
    new = [t for t in dict.fromkeys(texts) if (exe, t) not in _kept]
    _room = max(_room, 2 * len(texts))
    while len(new) > 1:
        batch, size = [], 0
        while new and (not batch or size + len(new[-1]) <= BATCH):
            batch.append(new.pop())
            size += len(batch[-1])
        try:
            # Not splitlines, which also splits at characters JSON leaves as they are.
            lines = run_parser(exe, json.dumps(batch), "--many").split("\n")
            answers = [json.loads(line) for line in lines if line]
        except (ParseError, json.JSONDecodeError) as exc:
            logger.info("a batch of %s files is parsed one at a time: %s", len(batch), exc)
            continue
        if len(answers) == len(batch):
            for text, raw in zip(batch, answers, strict=True):
                keep(exe, text, raw)


def parse(src: str, path: str | None = None) -> Tree:
    """Parse JavaScript source into an ESTree tree.

    Returns a Tree with ok False when the source itself does not parse. Raises
    ParseError when the parser could not be run.
    """
    return tree_of(parser(), src, path)


def parser() -> str:
    """The Node that runs the vendored parser, once both are known to be there."""
    if not SCRIPT.is_file():
        raise ParseError(f"vendored parser is missing at {SCRIPT}")
    return node_path()


def tree_of(exe: str, src: str, path: str | None) -> Tree:
    raw = parsed(exe, src)
    if raw.get("ok"):
        return Tree(
            ok=True,
            ast=raw.get("ast"),
            source_type=raw.get("sourceType"),
            path=path,
        )

    logger.info("could not parse %s: %s", path or "source", raw.get("error"))
    return Tree(
        ok=False,
        error=raw.get("error"),
        line=raw.get("line"),
        column=raw.get("column"),
        path=path,
    )


def parse_file(path: str | Path) -> Tree:
    """Parse a file from disk.

    A file that cannot be read is reported as an unparseable Tree rather than
    raising, so one unreadable file does not abort a whole audit.
    """
    return parse_files([path])[0]


def parse_files(paths: Iterable[str | Path]) -> list[Tree]:
    """Parse several files from disk, in order, each as parse_file would."""
    read: list[tuple[str, str | None, str | None]] = []
    for path in map(Path, paths):
        try:
            read.append((str(path), path.read_text(encoding="utf-8"), None))
        except OSError as exc:
            read.append((str(path), None, f"cannot read file: {exc}"))
        except UnicodeDecodeError as exc:
            read.append((str(path), None, f"file is not valid UTF-8: {exc}"))
    texts = [src for _, src, _ in read if src is not None]
    # Looked up once: searching PATH takes longer than parsing a small file.
    exe = parser() if texts else ""
    parse_ahead(exe, texts)
    return [Tree(ok=False, error=error, path=name) if src is None else tree_of(exe, src, name)
            for name, src, error in read]


ASIDE = frozenset(("loc", "range", "type", "start", "end"))
# The nodes of whole files, in order, by the identity of their root. Each entry
# holds its root, so an identity cannot be given to another tree meanwhile.
_flat: OrderedDict[int, tuple[dict, tuple[dict, ...]]] = OrderedDict()
FLAT = 256


def _nodes(node: dict | list | None) -> Iterator[dict]:
    left = [node]
    while left:
        item = left.pop()
        if isinstance(item, list):
            left.extend(reversed(item))
        elif isinstance(item, dict) and "type" in item:
            yield item
            left.extend(reversed([v for k, v in item.items()
                                  if k not in ASIDE and isinstance(v, (dict, list))]))


def walk(node: dict | list | None) -> Iterator[dict]:
    """Yield every ESTree node beneath and including this one, depth first.

    Every rule walks every file, so the order for a whole file is worked out once.
    """
    if not isinstance(node, dict) or node.get("type") != "Program":
        return _nodes(node)
    held = _flat.get(id(node))
    if held is None:
        held = _flat[id(node)] = (node, tuple(_nodes(node)))
        # As many as the parses kept, or a large project would work out every file each time.
        if len(_flat) > max(FLAT, len(_kept)):
            _flat.popitem(last=False)
    return iter(held[1])


def find(node: dict | list | None, kind: str) -> list[dict]:
    """Every node of a given ESTree type beneath this one."""
    return [n for n in walk(node) if n.get("type") == kind]


def line_of(node: dict | None) -> int | None:
    """Source line a node starts on, when position tracking is present."""
    if not isinstance(node, dict):
        return None
    loc = node.get("loc") or {}
    start = loc.get("start") or {}
    return start.get("line")


def name_of(node: dict | None) -> str | None:
    """Best effort readable name for an identifier or member expression.

    Returns dotted form for members, so app.use reads as "app.use" rather than
    needing the caller to walk the tree itself.
    """
    if not isinstance(node, dict):
        return None
    kind = node.get("type")
    if kind == "Identifier":
        return node.get("name")
    if kind == "Literal":
        value = node.get("value")
        return value if isinstance(value, str) else None
    if kind == "MemberExpression":
        obj = name_of(node.get("object"))
        prop = node.get("property", {})
        key = prop.get("name") if not node.get("computed") else name_of(prop)
        if obj and key:
            return f"{obj}.{key}"
        return key or obj
    if kind == "CallExpression":
        return name_of(node.get("callee"))
    return None


def calls(tree_or_node: Tree | dict, callee: str) -> list[dict]:
    """Every call to a given dotted name, for example "app.use"."""
    root = tree_or_node.ast if isinstance(tree_or_node, Tree) else tree_or_node
    out = []
    for node in walk(root):
        if node.get("type") != "CallExpression":
            continue
        if name_of(node.get("callee")) == callee:
            out.append(node)
    return out


def imports(tree: Tree) -> dict[str, int]:
    """Module specifiers this file brings in, mapped to their line.

    Covers both an ES import declaration and a CommonJS require call, since
    Express projects commonly use the latter.
    """
    found: dict[str, int] = {}
    if not tree.ok:
        return found
    for node in walk(tree.ast):
        kind = node.get("type")
        if kind == "ImportDeclaration":
            src = (node.get("source") or {}).get("value")
            if isinstance(src, str):
                found.setdefault(src, line_of(node) or 0)
        elif kind == "CallExpression" and name_of(node.get("callee")) == "require":
            args = node.get("arguments") or []
            if args and args[0].get("type") == "Literal":
                value = args[0].get("value")
                if isinstance(value, str):
                    found.setdefault(value, line_of(node) or 0)
    return found
