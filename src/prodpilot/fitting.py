"""Fit a fixed template to the project it is going into.

A STATIC fix is the same for every project, but the words around it are not. One
project calls its application app and another server. One loads packages with
require and another with import. One passes listen a callback that the rest of
the program waits for. 1.x wrote its templates as though none of that varied,
and the independent checks of the real repositories found the cost: apps that no
longer started because a name was declared twice, callbacks dropped with the
line that held them, and policies that blocked a site's own scripts.

This module keeps what a template says and works out where it goes and what it
has to be called there. Everything comes from the parsed source. The contract it
returns names exact lines, so an agent has nothing left to interpret.

It refuses, with a reason a person can act on, when the source does not settle
the question. A refusal costs one unfixed rule. A wrong guess costs the app.
"""

from __future__ import annotations

import json
import re
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path

from prodpilot import astchecks
from prodpilot.jsparse import Tree, line_of, name_of, parse, walk

LINE = "line:"
PORT = "process.env.PORT"
ORIGIN = "process.env.CORS_ORIGIN"
FUNCTIONS = ("FunctionDeclaration", "FunctionExpression", "ArrowFunctionExpression")


class FitError(Exception):
    """Raised when the source does not settle where or how a template applies."""


# --------------------------------------------------------------------------
# one source file
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Code:
    """A parsed file with the text its positions refer to."""

    path: str
    text: str
    tree: Tree

    def at(self, units: int) -> int:
        """A parser position as an index into text.

        The parser counts UTF-16 units and Python counts characters, which
        differ after the first emoji.
        """
        if self.wide is None:
            return units
        return units - bisect_right(self.wide, units - 1)

    @cached_property
    def wide(self) -> list[int] | None:
        """Where the characters that take two UTF-16 units end, if there are any."""
        found = [i for i, ch in enumerate(self.text) if ord(ch) > 0xFFFF]
        return [i + n + 1 for n, i in enumerate(found)] or None

    def of(self, node: dict) -> str:
        return self.text[self.at(node["start"]):self.at(node["end"])]

    def swap(self, start: int, end: int, new: str) -> tuple[int, int, str]:
        """The whole lines a change touches, numbered from 1, as they read after it."""
        a = self.text.rfind("\n", 0, start) + 1
        b = self.text.find("\n", end)
        b = len(self.text) if b < 0 else b
        return (self.text.count("\n", 0, a) + 1, self.text.count("\n", 0, b) + 1,
                self.text[a:start] + new + self.text[end:b])

    def indent(self, node: dict) -> str:
        line = self.text.splitlines()[(line_of(node) or 1) - 1]
        return line[:len(line) - len(line.lstrip())]

    @property
    def names(self) -> set[str]:
        return {n["name"] for n in walk(self.tree.ast) if n.get("type") == "Identifier"}

    @property
    def is_module(self) -> bool:
        return any(n.get("type") in ("ImportDeclaration", "ExportNamedDeclaration",
                                     "ExportDefaultDeclaration", "ExportAllDeclaration")
                   for n in self.tree.body())


def read(root: str | Path, path: str) -> Code:
    try:
        text = (Path(root) / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise FitError(f"cannot read {path}: {exc}") from exc
    tree = parse(text, path=path)
    if not tree.ok:
        raise FitError(f"{path} does not parse: {tree.error}")
    return Code(path, text, tree)


def blocks(node: dict) -> Iterator[list[dict]]:
    """Every list of statements, outermost first."""
    for n in walk(node):
        body = n.get("body")
        if n.get("type") in ("Program", "BlockStatement") and isinstance(body, list):
            yield body


def inside(outer: dict, inner: dict) -> bool:
    return outer["start"] <= inner["start"] and inner["end"] <= outer["end"]


# --------------------------------------------------------------------------
# the Express application in a file
# --------------------------------------------------------------------------


def makes_app(node: dict | None) -> bool:
    while node and node.get("type") == "AssignmentExpression":
        node = node.get("right")
    return bool(node and node.get("type") == "CallExpression"
                and (node.get("callee") or {}).get("name") == "express")


@dataclass(frozen=True)
class App:
    """Where a file creates its application, and what it calls it."""

    code: Code
    name: str
    block: list[dict]
    index: int

    @property
    def made(self) -> dict:
        return self.block[self.index]

    @property
    def rest(self) -> list[dict]:
        return self.block[self.index + 1:]


def find_app(code: Code) -> App:
    for block in blocks(code.tree.ast):
        for i, stmt in enumerate(block):
            inner = stmt.get("declaration") if stmt.get("type") == "ExportNamedDeclaration" else stmt
            inner = inner or {}
            if inner.get("type") == "VariableDeclaration":
                for d in inner.get("declarations") or []:
                    if makes_app(d.get("init")) and (d.get("id") or {}).get("name"):
                        return App(code, d["id"]["name"], block, i)
            expr = inner.get("expression") or {}
            if expr.get("type") == "AssignmentExpression" and makes_app(expr):
                left = code.of(expr["left"])
                if re.fullmatch(r"(this\.)?[A-Za-z_$][\w$]*", left):
                    return App(code, left, block, i)
    raise FitError(f"{code.path} creates its Express app without giving it a name, so "
                   f"nothing can be registered on it from here")


def registrations(app: App) -> list[dict]:
    """Calls that add a route or middleware to this application."""
    want = {*astchecks.HTTP_METHODS, "use"}
    out = []
    for node in walk(app.code.tree.ast):
        callee = node.get("callee") or {}
        if (node.get("type") == "CallExpression" and callee.get("type") == "MemberExpression"
                and (callee.get("property") or {}).get("name") in want
                and app.code.of(callee["object"]) == app.name
                and not (callee["property"]["name"] == "get" and len(node["arguments"]) < 2)):
            out.append(node)
    return out


def alias(app: App) -> dict | None:
    """The versioned address ProdPilot adds, when it is already there."""
    for stmt in app.rest:
        if re.match(re.escape(app.name) + r'\.use\("[\w/]*/v\d+", \(req, res, next\)', app.code.of(stmt)):
            return stmt
    return None


def statement_after_app(app: App) -> dict:
    """Middleware goes straight after the app is made, below the versioned
    address, so a versioned request passes each middleware once."""
    return alias(app) or app.made


def statement_before_routes(app: App) -> tuple[dict, bool]:
    """Where a new route goes: after helmet, or before the first route.

    Returns the statement and whether to insert after it rather than before.
    """
    guards = [n for n in registrations(app) if astchecks.names_helmet(n)]
    # Below helmet itself, not only below the parts of it another rule put first.
    guards = [n for n in guards if astchecks.is_helmet(n)] or guards
    for stmt in app.rest:
        if any(inside(stmt, g) for g in guards):
            return stmt, True
    routes = astchecks.served(app.code.tree)
    for stmt in app.rest:
        if any(inside(stmt, r) for r in routes):
            return stmt, False
    return statement_after_app(app), True


REPEATS = {"forEach", "map", "each", "reduce"}


def last_registration(app: App) -> dict:
    """The statement after which nothing more is registered on the app."""
    calls = registrations(app)
    # require("./routes")(app) registers as well, without being called on the app.
    known = {id(n) for n in calls}
    calls += [n for n in astchecks.mounts(app.code.tree) if id(n) not in known]
    if not calls:
        return statement_after_app(app)
    last = max(calls, key=lambda n: n["start"])
    path = [n for n in walk(app.code.tree.ast) if inside(n, last)]
    # A route added inside a loop runs again after it, so stay outside the loop.
    loop = next((n for n in path if n.get("type") in ("ForStatement", "ForOfStatement", "ForInStatement",
                                                      "WhileStatement")
                 or (n.get("type") == "CallExpression" and (n.get("callee") or {}).get("type") ==
                     "MemberExpression" and n["callee"]["property"].get("name") in REPEATS)), None)
    target = loop or last
    best = None
    for block in blocks(app.code.tree.ast):
        for stmt in block:
            if inside(stmt, target):
                best = stmt
    if best is None:
        raise FitError(f"the last route in {app.code.path} is not in a list of statements")
    return best


# --------------------------------------------------------------------------
# packages, by require or by import
# --------------------------------------------------------------------------

REQUIRE = re.compile(r'require\("([^"]+)"\)')


def camel(package: str) -> str:
    head, *tail = re.split(r"[^A-Za-z0-9]+", package.strip("@"))
    return head + "".join(t[:1].upper() + t[1:] for t in tail)


def imported(code: Code, package: str) -> str | None:
    """The name a module already gives a package's default export."""
    for n in code.tree.body():
        if n.get("type") == "ImportDeclaration" and (n.get("source") or {}).get("value") == package:
            for s in n.get("specifiers") or []:
                if s.get("type") == "ImportDefaultSpecifier":
                    return s["local"]["name"]
    return None


def as_module(code: Code, content: str) -> tuple[str, tuple[str, ...]]:
    """The same content for an ES module, with the imports it needs."""
    lines: list[str] = []

    def name(match: re.Match) -> str:
        package = match.group(1)
        got = imported(code, package)
        if got:
            return got
        want = camel(package)
        if want in code.names:
            want = "prodpilot" + want[:1].upper() + want[1:]
        line = f'import {want} from "{package}";'
        if line not in lines:
            lines.append(line)
        return want

    return REQUIRE.sub(name, content), tuple(lines)


def shape(app: App | None, code: Code, content: str) -> tuple[str, tuple[str, ...]]:
    if app is not None and app.name != "app":
        content = re.sub(r"\bapp(?=[.(])", app.name, content)
    return as_module(code, content) if code.is_module else (content, ())


def indented(content: str, by: str) -> str:
    return "".join(by + line if line.strip() else line for line in content.splitlines(keepends=True))


# --------------------------------------------------------------------------
# what the project serves
# --------------------------------------------------------------------------

PAGES = (".html", ".htm", ".ejs", ".pug", ".jade", ".hbs", ".handlebars", ".mustache", ".njk", ".jsx")


def serves_pages(root: str | Path) -> bool:
    """Whether the app sends pages to browsers, as opposed to only data."""
    base = Path(root)
    for path in base.rglob("*"):
        parts = path.relative_to(base).parts
        if path.suffix.lower() in PAGES and not astchecks.set_aside(parts):
            return True
    return False


API_POLICY = ('{ "default-src": ["\'none\'"], "frame-ancestors": ["\'none\'"] }')
# Pages written before a policy existed hold inline scripts and load from other
# hosts. This stops plugins, foreign frames and a hijacked base address and
# leaves what the pages already do working. Tightening it needs their author.
PAGE_POLICY = (
    '{ "default-src": ["\'self\'", "https:", "data:", "blob:"], '
    '"script-src": ["\'self\'", "https:", "\'unsafe-inline\'"], '
    '"script-src-attr": ["\'unsafe-inline\'"], '
    '"style-src": ["\'self\'", "https:", "\'unsafe-inline\'"], '
    '"connect-src": ["\'self\'", "https:", "wss:"], '
    '"object-src": ["\'none\'"], "base-uri": ["\'self\'"], "frame-ancestors": ["\'self\'"] }')


def policy(root: str | Path) -> str:
    return f"{{ useDefaults: false, directives: {PAGE_POLICY if serves_pages(root) else API_POLICY} }}"


# --------------------------------------------------------------------------
# one fit per code rule
# --------------------------------------------------------------------------


def express_version(root: str | Path) -> tuple[int, int] | None:
    """The lowest Express the project's own range names, when it can be read."""
    try:
        pkg = json.loads((Path(root) / "package.json").read_text(encoding="utf-8"))
        spec = str({**(pkg.get("devDependencies") or {}), **(pkg.get("dependencies") or {})}["express"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    hit = re.search(r"(\d+)(?:\.(\d+))?", spec)
    # ^4.0.0 installs the newest 4, so only a range held to an old one counts.
    if not hit or (spec.strip()[:1] == "^" and int(hit[1]) >= 4) or ">" in spec:
        return None
    if int(hit[1]) >= 4 and hit[2] is None:
        return None
    return int(hit[1]), int(hit[2] or 0)


def insert(instruction, app: App, stmt: dict, after: bool, content: str | None = None):
    """Place content on whole lines before or after one statement."""
    from prodpilot.templates import Action
    body, imports = shape(app, app.code, content if content is not None else instruction.content)
    end = stmt["loc"]["end"]["line"] if after else stmt["loc"]["start"]["line"] - 1
    return replace(instruction, action=Action.INSERT_AFTER, anchor=f"{LINE}{end}",
                   content=indented(body, app.code.indent(stmt)), imports=imports)


def edit(instruction, code: Code, start: int, end: int, new: str, packages=None, env=None):
    """Rewrite one stretch of source, given as whole lines."""
    from prodpilot.templates import Action
    a, b, text = code.swap(start, end, new)
    return replace(instruction, action=Action.REPLACE_BLOCK,
                   anchor=f"{LINE}{a}" if a == b else f"{LINE}{a}-{b}", content=text + "\n",
                   packages=instruction.packages if packages is None else packages,
                   env=instruction.env if env is None else env)


def helmet(instruction, root, app: App):
    options = f"{{ contentSecurityPolicy: {policy(root)}"
    if serves_pages(root):
        # helmet 8 keeps other sites from loading this one's images by default.
        options += ', crossOriginResourcePolicy: { policy: "cross-origin" }'
    return insert(instruction, app, statement_after_app(app), True,
                  f'app.use(require("helmet")({options} }}));\n')


def headers(instruction, root, app: App):
    return insert(instruction, app, statement_after_app(app), True,
                  instruction.content.replace("contentSecurityPolicy()",
                                              f"contentSecurityPolicy({policy(root)})"))


def limiter(instruction, root, app: App):
    seen = express_version(root)
    if seen is not None and seen < (4, 11):
        raise FitError(f"the project is held to Express {seen[0]}.{seen[1]}, and the rate limiter "
                       f"needs 4.11 or newer, so adding it would stop npm installing the project")
    return insert(instruction, app, statement_after_app(app), True)


def operand(code: Code, node: dict) -> str:
    """A node's text, fit to stand on the right of an operator."""
    text = code.of(node)
    simple = ("Literal", "Identifier", "MemberExpression", "CallExpression", "TemplateLiteral",
              "ArrayExpression", "ObjectExpression", "NewExpression")
    return text if node.get("type") in simple else f"({text})"


def cors(instruction, root, app: App):
    code = app.code
    call = next((c for c in astchecks.cors_calls(code.tree)
                 if astchecks.cors_fault(code.tree, c)), None)
    if call is None:
        return insert(instruction, app, statement_after_app(app), True)
    args = call.get("arguments") or []
    if not args:
        close = code.at(call["end"]) - 1
        return edit(instruction, code, close, close, f"{{ origin: {ORIGIN} }}", packages=())
    options = args[0]
    if options.get("type") == "Identifier":
        options = astchecks.declared(code.tree, options) or options
    if options.get("type") in FUNCTIONS:
        raise FitError(f"the CORS options in {code.path} are worked out by a function for each "
                       f"request, which cannot be replaced without changing what it does")
    if options.get("type") != "ObjectExpression":
        text = code.of(options)
        return edit(instruction, code, code.at(options["start"]), code.at(options["end"]),
                    f"{{ ...{text}, origin: {ORIGIN} || {text}.origin }}", packages=())
    origin = next((p for p in options.get("properties") or []
                   if (p.get("key") or {}).get("name") == "origin"), None)
    if origin is None:
        at = code.at(options["start"]) + 1
        return edit(instruction, code, at, at, f" origin: {ORIGIN},", packages=())
    value = origin["value"]
    if origin.get("shorthand") or origin.get("method"):
        raise FitError(f"the CORS origin in {code.path} is written in a form that cannot be "
                       f"replaced without changing what it does")
    text = operand(code, value)
    # A wildcard is what the rule is about. A real origin stays as the fallback.
    new = ORIGIN if value.get("value") in ("*", True) else f"{ORIGIN} || {text}"
    return edit(instruction, code, code.at(value["start"]), code.at(value["end"]), new, packages=())


def port(instruction, root, code: Code):
    """Read the port from the environment and leave the rest of the call alone."""
    call = next((c for c in astchecks.listens(code.tree) if not astchecks.port_from_env(code.tree, c)), None)
    if call is None:
        raise FitError(f"no call in {code.path} starts a server on a fixed port")
    args = call.get("arguments") or []
    if not args or args[0].get("type") in FUNCTIONS:
        at = code.at(args[0]["start"]) if args else code.at(call["end"]) - 1
        return edit(instruction, code, at, at, f"{PORT} || 3000" + (", " if args else ""))
    where = args[0]
    if where.get("type") == "ObjectExpression":
        where = next((p["value"] for p in where.get("properties") or []
                      if (p.get("key") or {}).get("name") == "port"), None)
        if where is None:
            raise FitError(f"the server in {code.path} is started from options that name no port")
    if where.get("type") == "SpreadElement":
        raise FitError(f"the port in {code.path} is spread from a list, so it cannot be replaced")
    text = operand(code, where)
    return edit(instruction, code, code.at(where["start"]), code.at(where["end"]), f"{PORT} || {text}")


def shutdown(instruction, root, code: Code):
    """Drain the server that this file starts, under the name it has here."""
    call = next(iter(astchecks.listens(code.tree)), None)
    if call is None:
        raise FitError(f"{code.path} starts no server to drain")
    stmt = None
    for block in blocks(code.tree.ast):
        for s in block:
            if inside(s, call):
                stmt = s
    if stmt is None:
        raise FitError(f"the call that starts the server in {code.path} is not a statement")
    receiver = code.of(call["callee"]["object"])
    name, lead = None, ""
    if stmt.get("type") == "VariableDeclaration":
        name = next((d["id"].get("name") for d in stmt["declarations"]
                     if d.get("init") and d["init"].get("start") == call["start"]), None)
    elif stmt.get("type") == "ExpressionStatement":
        expr = stmt["expression"]
        if expr.get("type") == "AssignmentExpression" and expr["right"]["start"] == call["start"]:
            name = code.of(expr["left"])
        elif expr.get("start") == call["start"] and expr.get("end") == call["end"]:
            made = astchecks.declared(code.tree, call["callee"]["object"])
            if made is not None and not makes_app(made) and "createServer" in (name_of(made) or ""):
                name = receiver
            else:
                name = next(n for n in ("server", "httpServer", "prodpilotServer", "prodpilotHttpServer")
                            if n not in code.names)
                lead = f"const {name} = "
    if not name:
        raise FitError(f"the server started in {code.path} is not kept under a name that a "
                       f"shutdown handler could close")
    start = code.at(stmt["start"])
    handler = (f'process.on("SIGTERM", () => {{\n  {name}.close(() => {{\n    process.exit(0);\n'
               f"  }});\n}});\n")
    pad = code.indent(stmt)
    ending = "" if code.of(stmt).rstrip().endswith(";") else ";"
    return edit(instruction, code, start, code.at(stmt["end"]),
                lead + code.of(stmt) + ending + "\n" + indented(handler, pad).rstrip("\n"))


def errors(instruction, root, app: App):
    """Register the error handler last, moving the project's own one if it has one."""
    code = app.code
    last = last_registration(app)
    own = [c for c in astchecks.error_handlers(code.tree)]
    if not own:
        return insert(instruction, app, last, True)
    held = None
    for stmt in app.rest:
        if stmt.get("type") == "ExpressionStatement" and any(inside(stmt, c) for c in own):
            held = stmt
    if held is None or held["end"] > last["start"]:
        raise FitError(f"the error handler in {code.path} is registered in a place it cannot be "
                       f"moved from on its own")
    start, stop = code.at(held["start"]), code.at(held["end"])
    end = code.at(last["end"])
    moved = code.text[stop:end].lstrip(" \t").removeprefix("\n").lstrip(" \t")
    return edit(instruction, code, start, end, moved + "\n" + code.indent(held) + code.of(held))


def route(instruction, root, app: App):
    stmt, after = statement_before_routes(app)
    return insert(instruction, app, stmt, after)


def middleware(instruction, root, app: App):
    return insert(instruction, app, statement_after_app(app), True)


ON_APP = {"SEC-002": helmet, "SEC-003": cors, "SEC-004": headers, "API-001": limiter,
          "API-003": errors, "OBS-001": route, "OBS-002": middleware, "OBS-003": route}
ON_FILE = {"ENV-002": port, "OBS-004": shutdown}


# --------------------------------------------------------------------------
# Dockerfiles
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Stage:
    image: str
    name: str | None
    first: int
    last: int


FROM = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?\s*$", re.I)


def stages(text: str) -> list[Stage]:
    """Each stage with its image and the lines it covers, counted from 1."""
    lines = text.splitlines()
    starts = [(i + 1, m) for i, line in enumerate(lines) if (m := FROM.match(line))]
    ends = [s - 1 for s, _ in starts[1:]] + [len(lines)]
    return [Stage(m[1], m[2], s, e) for (s, m), e in zip(starts, ends)]


def base_of(text: str) -> str | None:
    """The outside image the last stage is built from, through any named stages."""
    found = stages(text)
    if not found:
        return None
    named = {s.name.lower(): s.image for s in found if s.name}
    image, seen = found[-1].image, set()
    while image.lower() in named and image.lower() not in seen:
        seen.add(image.lower())
        image = named[image.lower()]
    return image


def official(image: str | None, name: str) -> bool:
    return bool(image and re.fullmatch(r"(?:docker\.io/)?(?:library/)?" + name + r"(?:[:@].*)?", image))


def before_command(text: str) -> int:
    """The line after which an instruction still comes before the command runs."""
    last = stages(text)[-1]
    lines = text.splitlines()
    for i in range(last.first, last.last):
        if re.match(r"\s*(CMD|ENTRYPOINT)\b", lines[i], re.I):
            return i
    return len(lines)


def docker_user(instruction, root):
    if not (Path(root) / "Dockerfile").is_file():
        raise FitError("there is no Dockerfile to set a user in")
    try:
        text = (Path(root) / "Dockerfile").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise FitError(f"cannot read the Dockerfile: {exc}") from exc
    image = base_of(text)
    if image is None:
        raise FitError("the Dockerfile names no image to build from")
    if instruction.rule_id == "SEC-005" and official(image, "nginx"):
        content = instruction.content
    elif instruction.rule_id == "SEC-005" and "nginx" in image:
        raise FitError(f"{image} is not the official nginx image, so what its server needs to "
                       f"own in order to run without root is unknown")
    else:
        # Only the official image is known to have a user called node. A number
        # works in any image, and Docker refuses to start on a missing name.
        user = "node" if official(image, "node") else "1000:1000"
        dirs = re.findall(r"^\s*WORKDIR\s+(\S+)", "\n".join(
            text.splitlines()[stages(text)[-1].first - 1:]), re.I | re.M)
        own = "" if re.search(r"distroless|scratch", image) or not dirs or "$" in dirs[-1] else (
            f"RUN chown -R {user if ':' in user else user + ':' + user} {dirs[-1]}\n")
        content = f"{own}USER {user}\n"
    return replace(instruction, anchor=f"{LINE}{before_command(text)}", content=content)


# --------------------------------------------------------------------------
# nginx
# --------------------------------------------------------------------------

SCRIPT_HOSTS = {
    "@stripe/stripe-js": ("https://js.stripe.com",),
    "@react-google-maps/api": ("https://maps.googleapis.com",),
    "@googlemaps/js-api-loader": ("https://maps.googleapis.com",),
    "react-ga": ("https://www.google-analytics.com",),
    "react-ga4": ("https://www.googletagmanager.com",),
    "react-gtm-module": ("https://www.googletagmanager.com",),
    "@vercel/analytics": ("https://va.vercel-scripts.com",),
    "@monaco-editor/react": ("https://cdn.jsdelivr.net",),
    "firebase": ("https://apis.google.com", "https://www.gstatic.com"),
    "react-google-recaptcha": ("https://www.google.com", "https://www.gstatic.com"),
}
SCRIPT_URL = re.compile(r"""(?:https?:)?//([A-Za-z0-9.-]+\.[a-z]{2,})(?::\d+)?/[^\s"'`<>]*?(?:\.m?js|/js|/gsi/client)\b""")


def scripts(root: str | Path) -> tuple[set[str], bool]:
    """Other hosts a Vite site loads scripts from, and whether its page has inline ones."""
    base = Path(root)
    hosts: set[str] = set()
    try:
        page = (base / "index.html").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        page = ""
    bare = re.sub(r"<!--.*?-->", "", page, flags=re.S)
    inline = False
    for tag, body in re.findall(r"<script\b([^>]*)>(.*?)</script>", bare, re.S | re.I):
        src = re.search(r"""src\s*=\s*["']((?:https?:)?//[^/"']+)""", tag, re.I)
        if src:
            hosts.add(re.sub(r"^(https?:)?", "https:", src[1]))
        elif body.strip() and "src" not in tag.lower() and "json" not in tag.lower():
            inline = True
    inline = inline or bool(re.search(r"<[^>]+\son\w+\s*=", bare))
    for path in base.rglob("*"):
        parts = path.relative_to(base).parts
        if path.suffix not in (".js", ".jsx", ".ts", ".tsx", ".html") or astchecks.set_aside(parts):
            continue
        try:
            for host in SCRIPT_URL.findall(path.read_text(encoding="utf-8")):
                hosts.add(f"https://{host}")
        except (OSError, UnicodeDecodeError):
            continue
    try:
        pkg = json.loads((base / "package.json").read_text(encoding="utf-8"))
        for name in pkg.get("dependencies") or {}:
            hosts.update(SCRIPT_HOSTS.get(name, ()))
    except (OSError, ValueError, AttributeError):
        pass
    return hosts, inline


def site_policy(root: str | Path) -> str:
    """A policy for a built site: scripts only from hosts it names, the rest open to https."""
    hosts, inline = scripts(root)
    sources = " ".join(["'self'", "'wasm-unsafe-eval'", *(["'unsafe-inline'"] if inline else []), *sorted(hosts)])
    return ("default-src 'self'; "
            f"script-src {sources}; "
            "style-src 'self' 'unsafe-inline' https:; "
            "img-src 'self' data: blob: https:; font-src 'self' data: https:; "
            "connect-src 'self' https: wss: data: blob:; media-src 'self' data: blob: https:; "
            "worker-src 'self' blob:; frame-src 'self' https:; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'")



def nginx_path(root: str | Path) -> str | None:
    """The configuration the audit reads, in the order it looks for one."""
    from prodpilot import filechecks
    base = Path(root)
    for name in filechecks.NGINX_NAMES:
        if filechecks.read(base / name) is not None:
            return name
    for path in base.rglob("*.conf"):
        if "node_modules" in path.parts or ".git" in path.parts:
            continue
        text = filechecks.read(path)
        if text and "server" in text and "listen" in text:
            return path.relative_to(base).as_posix()
    return None


def nginx(instruction, root):
    content = instruction.content.replace("default-src 'self'", site_policy(root), 1)
    if instruction.anchor == "":
        return replace(instruction, content=content)
    path = nginx_path(root)
    if path is None:
        raise FitError("there is no nginx configuration to change yet")
    text = (Path(root) / path).read_text(encoding="utf-8")
    lines = text.splitlines()
    server = next((i for i, x in enumerate(lines) if re.match(r"\s*server\s*\{\s*$", x)), None)
    if server is None:
        raise FitError(f"{path} has no server block on a line of its own")
    if instruction.anchor == "nginx:server":
        return replace(instruction, file_path=path, content=indented(content, "    "),
                       anchor=f"{LINE}{server + 1}")
    # The root location: replaced where there is one, added where there is none.
    from prodpilot.templates import Action
    for i in range(server, len(lines)):
        if re.match(r"\s*location\s+/\s*\{", lines[i]):
            depth, j = 0, i
            while j < len(lines):
                depth += lines[j].count("{") - lines[j].count("}")
                if depth <= 0:
                    break
                j += 1
            kept = [x for x in lines[i + 1:j] if not re.match(r"\s*try_files\b", x)] if j > i else []
            body = "\n".join([lines[i] if j > i else "    location / {", *kept,
                              "        try_files $uri $uri/ /index.html;", "    }"])
            return replace(instruction, file_path=path, content=body + "\n",
                           anchor=f"{LINE}{i + 1}" if i == j else f"{LINE}{i + 1}-{j + 1}")
    return replace(instruction, action=Action.INSERT_AFTER, file_path=path,
                   content=indented(content, "    "), anchor=f"{LINE}{server + 1}")


NGINX_RULES = ("BLD-009", "BLD-013", "OBS-005", "OBS-006", "SEC-006")


# --------------------------------------------------------------------------
# package.json
# --------------------------------------------------------------------------


def engine(instruction, root):
    """Pin the Node release line the project already asks for, or the current LTS."""
    from prodpilot import nodever
    chosen = nodever.choose(root).resolved
    major = chosen.major
    if major is None:
        raise FitError(chosen.reason)
    return replace(instruction, content=instruction.content.replace(">=24 <25", f">={major} <{major + 1}"))


# --------------------------------------------------------------------------


def fit(instruction, root: str | Path):
    """The instruction for this project. Raises FitError when it cannot be settled."""
    rule = instruction.rule_id
    if rule in ON_APP:
        return ON_APP[rule](instruction, root, find_app(read(root, instruction.file_path)))
    if rule in ON_FILE:
        return ON_FILE[rule](instruction, root, read(root, instruction.file_path))
    if rule in ("SEC-001", "SEC-005"):
        return docker_user(instruction, root)
    if rule in NGINX_RULES:
        return nginx(instruction, root)
    if rule == "BLD-005":
        return engine(instruction, root)
    return instruction
