"""AST based rule checks for the audit engine.

Every check here reads an ESTree tree and reports whether a rule holds. Nothing
is fixed and nothing is scored. Fixes come from the fix loop and the score from
audit.py.

Each check maps to a rule that already exists in the frozen store from
rules.py, by rule_id, and only to rules whose check_type is ast. No rule is
defined here.

Rules covered:

  SEC-002  helmet registered before any route
  SEC-003  CORS origin read from the environment
  API-003  central error handler present and registered last
  STR-001  database calls kept out of controllers
  STR-002  route handlers delegate instead of holding logic

The design lists middleware ordering as a concern but defines no rule of its
own for it. Ordering is carried by the two rules where it actually matters in
Express: helmet has to come before the routes it protects (SEC-002), and the
error handler has to come after them or it never runs (API-003). Both checks
below assert position, not just presence.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from prodpilot.findings import Finding, Status
from prodpilot.jsparse import (
    Tree,
    find,
    imports,
    line_of,
    name_of,
    parse_file,
    parse_files,
    walk,
)

logger = logging.getLogger(__name__)

HTTP_METHODS = frozenset(
    {"get", "post", "put", "patch", "delete", "head", "options", "all"}
)

# Method names that indicate the code is talking to a database directly. Drawn
# from the drivers the supported stack actually uses: mongoose, knex, prisma,
# the node postgres and mysql clients.
DB_METHODS = frozenset({
    "find", "findone", "findbyid", "findbyidandupdate", "findbyidanddelete",
    "findoneandupdate", "findoneanddelete", "insertone", "insertmany",
    "updateone", "updatemany", "deleteone", "deletemany", "aggregate",
    "countdocuments", "save", "create", "bulkwrite", "query", "execute",
})

DB_OBJECTS = frozenset({"db", "prisma", "knex", "pool", "client", "connection", "sequelize"})

SKIP_DIRS = frozenset({"node_modules", "dist", "build", ".git", "coverage", ".next"})
JS_SUFFIXES = frozenset({".js", ".jsx", ".mjs", ".cjs"})

# Code that never runs in production. A finding there is not a readiness
# problem, and a fix there breaks the project's own tests or its examples.
ASIDE_DIRS = frozenset({
    "test", "tests", "__tests__", "__mocks__", "_mocks_", "mocks", "spec", "specs", "e2e", "cypress", "fixtures",
    "__fixtures__", "example", "examples", "demo", "demos", "benchmark", "benchmarks", "docs",
    # served to browsers as it is, or somebody else's code
    "public", "vendor", "bower_components",
})
ASIDE_FILE = re.compile(r"(\.|-|_)(test|tests|spec|stories|bench)\.[a-z]+$|^(test|tests)\.[a-z]+$|[.-]min\.[a-z]+$", re.I)


def set_aside(parts: tuple[str, ...]) -> bool:
    """Whether a path inside a project is a test, an example or build output."""
    return (any(p in SKIP_DIRS or p.lower() in ASIDE_DIRS for p in parts[:-1])
            or bool(parts and ASIDE_FILE.search(parts[-1])))


# --------------------------------------------------------------------------
# shared helpers
# --------------------------------------------------------------------------


def js_files(root: str | Path) -> list[Path]:
    """Every JavaScript source file under a project, build output excluded."""
    base = Path(root)
    out: list[Path] = []
    for path in base.rglob("*"):
        if path.suffix not in JS_SUFFIXES or not path.is_file():
            continue
        if set_aside(path.relative_to(base).parts) or bundled(path):
            continue
        out.append(path)
    return sorted(out)


def bundled(path: Path) -> bool:
    """Whether a file is a tool's output rather than source: large, and with
    lines no person writes."""
    try:
        if path.stat().st_size < 50_000:
            return False
        data = path.read_bytes()
    except OSError:
        return False
    return len(data) / (data.count(b"\n") + 1) > 300


def rel(path: str | Path, root: str | Path) -> str:
    """Project relative path, for reporting."""
    try:
        return str(Path(path).relative_to(Path(root)).as_posix())
    except ValueError:
        return str(path)


def routes(tree: Tree) -> list[dict]:
    """Route registrations, for example app.get or router.post."""
    out = []
    for node in walk(tree.ast):
        if node.get("type") != "CallExpression":
            continue
        callee = node.get("callee") or {}
        if callee.get("type") != "MemberExpression":
            continue
        prop = (callee.get("property") or {}).get("name")
        if not prop or prop.lower() not in HTTP_METHODS:
            continue
        # app.use is middleware, not a route, and app.all is. Distinguish by
        # whether a path literal leads the arguments.
        # Reading a setting, app.get("port"), and an outgoing request,
        # axios.get("https://..."), have the same shape and are neither.
        args = node.get("arguments") or []
        if len(args) > 1 and any(str(p).startswith(("/", "*")) or p == "" for p in paths_of(args[0])):
            out.append(node)
    return out


def paths_of(node: dict | None) -> list[str]:
    """The path literals a registration names, one or a list of them."""
    node = node or {}
    items = node.get("elements") or [] if node.get("type") == "ArrayExpression" else [node]
    return [n["value"] for n in items
            if n and n.get("type") == "Literal" and isinstance(n.get("value"), str)]


def loaded(tree: Tree, package: str) -> set[str]:
    """The names a file gives to a package it loads."""
    names: set[str] = set()
    for node in walk(tree.ast):
        if node.get("type") == "ImportDeclaration" and (node.get("source") or {}).get("value") == package:
            names |= {(x.get("local") or {}).get("name") for x in node.get("specifiers") or []}
        elif node.get("type") == "VariableDeclarator" and requires(node.get("init"), package):
            names.add((node.get("id") or {}).get("name"))
    return names - {None}


def requires(node: dict | None, package: str) -> bool:
    args = (node or {}).get("arguments") or []
    return (name_of((node or {}).get("callee")) == "require" and (node or {}).get("type") == "CallExpression"
            and (node["callee"] or {}).get("type") == "Identifier"
            and bool(args) and args[0].get("value") == package)


def names_helmet(call: dict) -> bool:
    """Whether a middleware registration registers helmet or one of its parts."""
    if ((call.get("callee") or {}).get("property") or {}).get("name") != "use":
        return False
    return any("helmet" in str(n.get("name") or n.get("value") or "").lower()
               for a in call.get("arguments") or [] for n in walk(a)
               if n.get("type") in ("Identifier", "Literal"))


# The two parts of helmet that other rules' fixes add. On their own they leave out
# every header SEC-002 is about.
PARTS = ("contentSecurityPolicy", "hsts")


def is_helmet(call: dict) -> bool:
    """Whether a middleware registration registers helmet itself."""
    if not names_helmet(call):
        return False
    return not all(((a.get("callee") or {}).get("property") or {}).get("name") in PARTS
                   for a in call.get("arguments") or [])


ROUTERS = re.compile(r"rout|controller|(?<![a-z])api(?![a-z])", re.I)


def mounts(tree: Tree) -> list[dict]:
    """Registrations that hand requests to routes kept elsewhere.

    app.use("/users", users), app.use(router) and require("./routes")(app). An
    application made only of these serves routes as much as one that defines them.
    Something mounted on no path counts only when its name says it is a router,
    since middleware is registered in the same way.
    """
    said = {}
    for node in walk(tree.ast):
        if (node.get("type") == "VariableDeclarator" and (node.get("id") or {}).get("type") == "Identifier"
                and (node.get("init") or {}).get("type") in ("CallExpression", "MemberExpression", "Identifier")):
            said[node["id"]["name"]] = words(node.get("init"))
        elif node.get("type") == "ImportDeclaration":
            for spec in node.get("specifiers") or []:
                said[(spec.get("local") or {}).get("name")] = str((node.get("source") or {}).get("value"))
    apps = {name for name, text in said.items() if text == "express"}

    def router(node: dict) -> bool:
        text = words(node)
        return bool(ROUTERS.search(f"{text} {said.get(node.get('name'), '')}"))

    out = []
    for node in walk(tree.ast):
        if node.get("type") != "CallExpression":
            continue
        callee, args = node.get("callee") or {}, node.get("arguments") or []
        if callee.get("type") == "MemberExpression" and (callee.get("property") or {}).get("name") == "use":
            pathed = bool(args) and any(p.startswith("/") for p in paths_of(args[0]))
            for arg in args[1:] if pathed else args:
                if "static" in words(arg).split() or arg.get("params") is not None:
                    continue
                if pathed or router(arg):
                    out.append(node)
                    break
        elif (callee.get("type") in ("Identifier", "CallExpression") and router(callee)
              and any(a.get("type") == "Identifier" and a["name"] in apps for a in args)):
            out.append(node)
    return out


def words(node: dict | None) -> str:
    """The names and strings inside an expression, apart from the word require."""
    return " ".join(str(n.get("name") or n.get("value") or "") for n in walk(node or {})
                    if n.get("type") in ("Identifier", "Literal") and n.get("name") != "require")


def served(tree: Tree) -> list[dict]:
    """Everything that answers requests: routes defined here and routers mounted here."""
    return routes(tree) + mounts(tree)


def cors_calls(tree: Tree) -> list[dict]:
    """Calls that build the cors middleware, however the package is loaded."""
    names = loaded(tree, "cors") | {"cors"}
    return [n for n in walk(tree.ast) if n.get("type") == "CallExpression"
            and (requires(n.get("callee"), "cors")
                 or ((n.get("callee") or {}).get("type") == "Identifier" and n["callee"]["name"] in names))]


def cors_fault(tree: Tree, call: dict) -> str | None:
    """What is wrong with one CORS configuration, or None."""
    args = call.get("arguments") or []
    if not args:
        return "cors() is called with no options, which allows every origin"
    options = args[0]
    if options.get("type") == "Identifier":
        options = declared(tree, options) or options
    if env_ref(options) and options.get("type") != "ObjectExpression":
        return None
    origin = next((p.get("value") for p in options.get("properties") or []
                   if (p.get("key") or {}).get("name") == "origin"), None)
    if origin is None:
        return "the CORS options set no origin"
    if origin.get("type") == "Literal" and origin.get("value") == "*":
        return "the CORS origin is the wildcard"
    if not env_ref(origin) and not env_ref(declared(tree, origin)):
        return "the CORS origin is hardcoded rather than read from the environment"
    return None


def error_handlers(tree: Tree) -> list[dict]:
    """Registrations of an error handler: a function of four arguments, written
    in place or named, or an imported one whose name says what it is."""
    functions = {(n.get("id") or {}).get("name"): n for n in walk(tree.ast)
                 if n.get("type") == "FunctionDeclaration"}
    out = []
    for call in uses(tree):
        for arg in call.get("arguments") or []:
            fn = arg
            if arg.get("type") == "Identifier":
                fn = functions.get(arg["name"]) or declared(tree, arg) or arg
            if fn.get("params") is not None:
                if len(fn["params"]) == 4:
                    out.append(call)
                    break
                continue
            said = " ".join(str(n.get("name") or n.get("value") or "") for n in walk(arg)
                            if n.get("type") in ("Identifier", "Literal"))
            if re.search(r"err(or)?s?(?![a-z])", re.sub(r"([A-Z])", r" \1", said).lower().replace("not found", "")):
                out.append(call)
                break
    return out


SERVERS = ("createServer", "createSecureServer", "Server", "listen")


def listens(tree: Tree) -> list[dict]:
    """Calls that start an HTTP server. A socket library attached to a server
    that already exists has the same method name and is not one."""
    out = []
    for node in walk(tree.ast):
        callee = node.get("callee") or {}
        if (node.get("type") != "CallExpression" or callee.get("type") != "MemberExpression"
                or (callee.get("property") or {}).get("name") != "listen"):
            continue
        args = node.get("arguments") or []
        given = declared(tree, args[0]) if args else None
        if given is not None and (name_of(given) or "").split(".")[-1] in SERVERS:
            continue
        said = " ".join(str(n.get("name") or n.get("value") or "") for n in walk(callee.get("object")))
        if re.search(r"\b(io|sockets?|socket\.io|sockjs|keyboard|history)\b", said, re.I):
            continue
        out.append(node)
    return out


def port_from_env(tree: Tree, call: dict) -> bool:
    """Whether a server's port comes from the environment, followed through the
    variable or the Express setting it was put in."""
    args = call.get("arguments") or []
    if not args:
        return False
    if env_ref(args[0]) or env_ref(declared(tree, args[0])):
        return True
    where = args[0]
    if where.get("type") == "ObjectExpression":
        return any(env_ref(declared(tree, p.get("value"))) for p in where.get("properties") or [])
    inner = where.get("arguments") or []
    if (name_of(where.get("callee")) or "").endswith(".get") and inner:
        return any((name_of(n.get("callee")) or "").endswith(".set") and len(n.get("arguments") or []) > 1
                   and n["arguments"][0].get("value") == inner[0].get("value")
                   and (env_ref(n["arguments"][1]) or env_ref(declared(tree, n["arguments"][1])))
                   for n in walk(tree.ast) if n.get("type") == "CallExpression")
    return False


def uses(tree: Tree) -> list[dict]:
    """Middleware registrations, any object's use method."""
    out = []
    for node in walk(tree.ast):
        if node.get("type") != "CallExpression":
            continue
        callee = node.get("callee") or {}
        if callee.get("type") == "MemberExpression":
            if (callee.get("property") or {}).get("name") == "use":
                out.append(node)
    return out


def first_line(nodes: list[dict]) -> int | None:
    lines = [line_of(n) for n in nodes if line_of(n) is not None]
    return min(lines) if lines else None


def is_app(tree: Tree) -> bool:
    """Whether this file builds the Express application itself.

    Helmet, CORS and the error handler are registered once on the app, not in
    every router. Without this distinction each router file in a project would
    report three violations it has no way to satisfy, which would bury the real
    findings. A router calls express.Router, an app calls express directly.
    """
    for node in walk(tree.ast):
        if node.get("type") != "CallExpression":
            continue
        if name_of(node.get("callee")) == "express":
            return True
    return False


def db_calls(node: dict | None) -> list[dict]:
    """Calls that look like direct database access."""
    out = []
    for n in walk(node):
        if n.get("type") != "CallExpression":
            continue
        callee = n.get("callee") or {}
        if callee.get("type") != "MemberExpression":
            continue
        prop = (callee.get("property") or {}).get("name")
        if not prop or prop.lower() not in DB_METHODS:
            continue
        obj = name_of(callee.get("object")) or ""
        head = obj.split(".")[0].lower()
        # A capitalised receiver is a mongoose model, User.find. A known driver
        # object is the other common shape, db.query.
        looks_db = head in DB_OBJECTS or (obj[:1].isupper() if obj else False)
        if looks_db:
            out.append(n)
    return out


def handlers(call: dict) -> list[dict]:
    """Callback functions passed to a route registration."""
    out = []
    for arg in call.get("arguments") or []:
        if arg.get("type") in ("ArrowFunctionExpression", "FunctionExpression"):
            out.append(arg)
    return out


def parts(path: str) -> list[str]:
    """Lowercased path segments.

    Matching on segments rather than on a substring, so a directory at the
    project root is recognised. "routes/thing.js" has no leading slash, and a
    substring test for "/routes/" would miss it.
    """
    return [p for p in path.replace("\\", "/").lower().split("/") if p]


def is_controller(path: str) -> bool:
    seg = parts(path)
    return bool(seg) and (
        "controllers" in seg[:-1]
        or "controller" in seg[:-1]
        or seg[-1].endswith("controller.js")
    )


def is_route_file(path: str) -> bool:
    seg = parts(path)
    return bool(seg) and (
        "routes" in seg[:-1]
        or "router" in seg[:-1]
        or seg[-1].endswith(("routes.js", "router.js"))
    )


def env_ref(node: dict | None) -> bool:
    """Whether an expression reads from the environment.

    Covers process.env.X for Node and import.meta.env.X for Vite, including
    when the value is wrapped, for example in a fallback or a template string.
    """
    for n in walk(node):
        dotted = name_of(n) or ""
        if dotted.startswith("process.env") or "import.meta.env" in dotted:
            return True
        if n.get("type") == "MetaProperty":
            return True
    return False


# --------------------------------------------------------------------------
# checks
# --------------------------------------------------------------------------


def check_helmet(tree: Tree, path: str) -> Finding:
    """SEC-002: helmet must be registered before any route is defined."""
    rule = "SEC-002"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")

    if not is_app(tree):
        return Finding(rule, Status.SKIPPED, path, None,
                       "this file does not build the Express app")

    helmet_uses = [u for u in uses(tree) if is_helmet(u)]
    route_calls = served(tree)

    if not route_calls and not helmet_uses:
        return Finding(rule, Status.SKIPPED, path, None, "no routes or middleware here")

    if not helmet_uses:
        return Finding(rule, Status.FAIL, path, first_line(route_calls),
                       "routes are defined but helmet is never registered")

    helmet_line = first_line(helmet_uses)
    route_line = first_line(route_calls)
    if route_line is not None and helmet_line is not None and helmet_line > route_line:
        return Finding(rule, Status.FAIL, path, helmet_line,
                       f"helmet is registered at line {helmet_line}, after the first "
                       f"route at line {route_line}")
    return Finding(rule, Status.PASS, path, helmet_line, "helmet is registered before the routes")


def check_cors(tree: Tree, path: str) -> Finding:
    """SEC-003: the CORS origin must come from the environment, not a literal."""
    rule = "SEC-003"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")

    if not is_app(tree):
        return Finding(rule, Status.SKIPPED, path, None,
                       "this file does not build the Express app")

    found = cors_calls(tree)
    if not found:
        return Finding(rule, Status.FAIL, path, None, "CORS is never configured")
    for call in found:
        fault = cors_fault(tree, call)
        if fault:
            return Finding(rule, Status.FAIL, path, line_of(call), fault)
    return Finding(rule, Status.PASS, path, line_of(found[0]),
                   "the CORS origin is read from the environment")


def check_error_mw(tree: Tree, path: str) -> Finding:
    """API-003: a central error handler must exist and be registered last.

    Express identifies an error handler by arity. A middleware function taking
    four arguments is an error handler, and one registered before the routes
    never runs, so position is part of the rule rather than a separate concern.
    """
    rule = "API-003"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")

    if not is_app(tree):
        return Finding(rule, Status.SKIPPED, path, None,
                       "this file does not build the Express app")

    handlers_found = error_handlers(tree)
    handling = {id(h) for h in handlers_found}
    route_calls = [c for c in served(tree) if id(c) not in handling]
    if not route_calls:
        return Finding(rule, Status.SKIPPED, path, None, "no routes defined in this file")

    if not handlers_found:
        return Finding(rule, Status.FAIL, path, first_line(route_calls),
                       "no central error handler is registered")

    last_route = max(
        (line_of(r) for r in route_calls if line_of(r) is not None), default=None
    )
    # The last one counts: Express hands an error to the handlers after it.
    handler_line = max((line_of(h) or 0 for h in handlers_found), default=None)
    if last_route is not None and handler_line is not None and handler_line < last_route:
        return Finding(rule, Status.FAIL, path, handler_line,
                       f"the error handler is registered at line {handler_line}, before the "
                       f"last route at line {last_route}, so it never runs")
    return Finding(rule, Status.PASS, path, handler_line,
                   "the error handler is registered after the routes")


def check_service_layer(tree: Tree, path: str) -> Finding:
    """STR-001: controllers must not talk to the database directly."""
    rule = "STR-001"
    if not is_controller(path):
        return Finding(rule, Status.SKIPPED, path, None, "not a controller file")
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")

    hits = db_calls(tree.ast)
    if hits:
        return Finding(rule, Status.FAIL, path, line_of(hits[0]),
                       f"{len(hits)} database call(s) in a controller, the first at line "
                       f"{line_of(hits[0])}. These belong in a service")
    return Finding(rule, Status.PASS, path, None, "no database calls in this controller")


def check_thin_routes(tree: Tree, path: str) -> Finding:
    """STR-002: route handlers must delegate rather than hold business logic."""
    rule = "STR-002"
    if not is_route_file(path):
        return Finding(rule, Status.SKIPPED, path, None, "not a route file")
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")

    route_calls = routes(tree)
    if not route_calls:
        return Finding(rule, Status.SKIPPED, path, None, "no routes defined in this file")

    for call in route_calls:
        for fn in handlers(call):
            hits = db_calls(fn)
            if hits:
                return Finding(rule, Status.FAIL, path, line_of(hits[0]),
                               "a route handler queries the database directly instead of "
                               "calling a service")
            body = fn.get("body") or {}
            stmts = body.get("body") if body.get("type") == "BlockStatement" else None
            if isinstance(stmts, list) and len(stmts) > 8:
                return Finding(rule, Status.FAIL, path, line_of(fn),
                               f"a route handler holds {len(stmts)} statements of inline "
                               f"logic instead of delegating to a service")
    return Finding(rule, Status.PASS, path, None, "route handlers delegate their work")


def strings(node: dict | None) -> list[str]:
    """Every string literal beneath a node."""
    out = []
    for n in walk(node):
        if n.get("type") == "Literal" and isinstance(n.get("value"), str):
            out.append(n["value"])
        elif n.get("type") == "TemplateLiteral":
            for q in n.get("quasis") or []:
                raw = (q.get("value") or {}).get("cooked")
                if isinstance(raw, str) and raw:
                    out.append(raw)
    return out


def jsx_name(node: dict | None) -> str | None:
    """Tag name of a JSX element, for example Route or ErrorBoundary."""
    if not isinstance(node, dict):
        return None
    opening = node.get("openingElement") or {}
    name = opening.get("name") or {}
    if name.get("type") == "JSXIdentifier":
        return name.get("name")
    if name.get("type") == "JSXMemberExpression":
        obj = (name.get("object") or {}).get("name")
        prop = (name.get("property") or {}).get("name")
        return f"{obj}.{prop}" if obj and prop else prop
    return None


def jsx_attr(node: dict, attr: str) -> str | None:
    """Value of a JSX attribute when it is a plain string."""
    opening = node.get("openingElement") or {}
    for a in opening.get("attributes") or []:
        if (a.get("name") or {}).get("name") != attr:
            continue
        value = a.get("value") or {}
        if value.get("type") == "Literal" and isinstance(value.get("value"), str):
            return value["value"]
    return None


def uses_pkg(tree: Tree, *names: str) -> bool:
    """Whether the file imports or requires any of these packages."""
    declared = set(imports(tree))
    for want in names:
        if any(mod == want or mod.startswith(want + "/") for mod in declared):
            return True
    # Some projects reach a package through a member call without importing it
    # at the top, for example helmet.contentSecurityPolicy.
    for node in walk(tree.ast):
        dotted = name_of(node) or ""
        if any(dotted == n or dotted.startswith(n + ".") for n in names):
            return True
    return False


def env_keys(tree: Tree) -> set[str]:
    """Environment variable names the file reads.

    Covers process.env.NAME for Node and import.meta.env.NAME for Vite, plus
    the bracket form process.env["NAME"].
    """
    found: set[str] = set()
    for node in walk(tree.ast):
        if node.get("type") != "MemberExpression":
            continue
        # import.meta.env is built on a MetaProperty, which the dotted name
        # reader renders as plain "env", so match it by shape before falling
        # back to the name.
        inner = node.get("object") or {}
        if (inner.get("type") == "MemberExpression"
                and (inner.get("property") or {}).get("name") == "env"
                and (inner.get("object") or {}).get("type") == "MetaProperty"):
            obj = "import.meta.env"
        else:
            obj = name_of(inner) or ""
        if obj not in ("process.env", "import.meta.env"):
            continue
        prop = node.get("property") or {}
        if node.get("computed"):
            if prop.get("type") == "Literal" and isinstance(prop.get("value"), str):
                found.add(prop["value"])
        elif prop.get("name"):
            found.add(prop["name"])
    return found


# --------------------------------------------------------------------------
# file scoped checks
# --------------------------------------------------------------------------


def check_csp(tree: Tree, path: str) -> Finding:
    """SEC-004: Content Security Policy and an HTTPS redirect must be set."""
    rule = "SEC-004"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")
    if not is_app(tree):
        return Finding(rule, Status.SKIPPED, path, None, "this file does not build the Express app")

    body = " ".join(strings(tree.ast)).lower()
    dotted = " ".join(str(name_of(n)) for n in walk(tree.ast)).lower()
    # helmet sets CSP by default, so registering it counts unless it is
    # explicitly disabled.
    csp = ("content-security-policy" in body or "contentsecuritypolicy" in dotted
           or uses_pkg(tree, "helmet"))
    if "contentsecuritypolicy: false" in dotted.replace(" ", ""):
        csp = False
    https = ("x-forwarded-proto" in body or "req.secure" in dotted
             or "strict-transport-security" in body or uses_pkg(tree, "express-sslify"))

    if csp and https:
        return Finding(rule, Status.PASS, path, None,
                       "a Content Security Policy and an HTTPS redirect are both set")
    missing = [n for n, ok in (("CSP", csp), ("HTTPS redirect", https)) if not ok]
    return Finding(rule, Status.FAIL, path, None, f"not configured: {', '.join(missing)}")


def declared(tree: Tree, node: dict | None) -> dict | None:
    """The value a plain variable was declared with, or None.

    Lets ENV-002 follow `const port = process.env.PORT || 3000` into
    `app.listen(port)`, the common way to write it, which the full-chain run
    found failing as though the port were not read at all.
    """
    if not node or node.get("type") != "Identifier":
        return None
    for n in walk(tree.ast):
        if (n.get("type") == "VariableDeclarator"
                and (n.get("id") or {}).get("name") == node.get("name")):
            return n.get("init")
    return None


def check_port(tree: Tree, path: str) -> Finding:
    """ENV-002: the listening port must come from the environment."""
    rule = "ENV-002"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")

    found = listens(tree)
    if not found:
        return Finding(rule, Status.SKIPPED, path, None, "this file starts no server")

    for call in found:
        if port_from_env(tree, call):
            continue
        args = call.get("arguments") or []
        if args and args[0].get("type") == "Literal":
            return Finding(rule, Status.FAIL, path, line_of(call),
                           f"the port is hardcoded as {args[0].get('value')}")
        return Finding(rule, Status.FAIL, path, line_of(call),
                       "the listening port does not come from the environment")
    return Finding(rule, Status.PASS, path, line_of(found[0]),
                   "the port is read from the environment")


DB_CONNECTS = ("createConnection", "createPool", "connect")
POOL_NAMES = ("Pool", "createPool", "poolSize", "maxPoolSize", "connectionLimit", "max")
DB_PACKAGES = ("mongoose", "mongodb", "pg", "mysql", "mysql2", "mysql2/promise", "sequelize", "monk")
# These drivers keep a pool of their own, so one client already is one.
POOLED = ("mongoose", "mongodb", "sequelize", "monk")


def db_connects(tree: Tree) -> list[dict]:
    """Calls that open a database connection, in a file that loads a driver.

    connect is also what a message broker, a socket and a React component use,
    so without a driver in the file it says nothing about a database.
    """
    if not any(m in DB_PACKAGES for m in imports(tree)):
        return []
    out = []
    for node in walk(tree.ast):
        dotted = name_of(node.get("callee")) or ""
        last = dotted.split(".")[-1]
        args = node.get("arguments") or []
        if node.get("type") == "NewExpression":
            if last in ("Pool", "Client", "Sequelize", "MongoClient"):
                out.append(node)
        elif node.get("type") == "CallExpression" and last in DB_CONNECTS:
            # client.connect(callback) opens what was configured elsewhere.
            if last == "connect" and (not args or args[0].get("params") is not None):
                continue
            out.append(node)
    return out


def connection_literals(tree: Tree, call: dict) -> list[dict]:
    """String literals that say where a connection goes, followed through one
    variable: a URL, or the user and password in a list of options."""
    out = []
    for arg in call.get("arguments") or []:
        values = [arg, declared(tree, arg)]
        for node in values:
            if node is None or env_ref(node):
                continue
            if node.get("type") == "Literal" and "://" in str(node.get("value")):
                out.append(node)
            for prop in node.get("properties") or []:
                key, value = (prop.get("key") or {}).get("name"), prop.get("value") or {}
                if (key in ("password", "user", "username", "uri", "url", "connectionString")
                        and value.get("type") == "Literal" and value.get("value")):
                    out.append(value)
    return out


def check_db_env(tree: Tree, path: str) -> Finding:
    """CON-001: database credentials must come from the environment."""
    rule = "CON-001"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")

    conns = db_connects(tree)
    if not conns:
        return Finding(rule, Status.SKIPPED, path, None, "this file opens no database connection")

    for call in conns:
        for node in connection_literals(tree, call):
            what = ("the connection string is written in source"
                    if "://" in str(node["value"]) else "a database login is written in source")
            return Finding(rule, Status.FAIL, path, line_of(node), what)
        for text in strings(call):
            if "://" in text and "@" in text:
                return Finding(rule, Status.FAIL, path, line_of(call),
                               "the connection string carries inline credentials")
    return Finding(rule, Status.PASS, path, line_of(conns[0]),
                   "no database address or login is written in this file")


def check_pool(tree: Tree, path: str) -> Finding:
    """CON-002: database access must go through a connection pool."""
    rule = "CON-002"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")

    conns = db_connects(tree)
    if not conns:
        return Finding(rule, Status.SKIPPED, path, None, "this file opens no database connection")
    if uses_pkg(tree, *POOLED):
        return Finding(rule, Status.PASS, path, None, "the driver pools connections by default")

    names = {(name_of(n.get("callee")) or "").split(".")[-1] for n in conns}
    if names & {"Pool", "createPool"}:
        return Finding(rule, Status.PASS, path, None, "a connection pool is configured")
    return Finding(rule, Status.FAIL, path, line_of(conns[0]),
                   "a single client is opened with no pool, so every request shares one connection")


def check_rate_limit(tree: Tree, path: str) -> Finding:
    """API-001: public routes must be rate limited."""
    rule = "API-001"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")
    if not is_app(tree):
        return Finding(rule, Status.SKIPPED, path, None, "this file does not build the Express app")

    if uses_pkg(tree, "express-rate-limit", "express-slow-down", "rate-limiter-flexible"):
        return Finding(rule, Status.PASS, path, None, "a rate limiter is registered")
    dotted = {name_of(n) for n in walk(tree.ast)}
    if {"rateLimit", "rateLimiter", "limiter"} & dotted:
        return Finding(rule, Status.PASS, path, None, "a rate limiter is registered")
    return Finding(rule, Status.FAIL, path, None,
                   "no rate limiting, so any client can call the API without bound")


def check_health(tree: Tree, path: str) -> Finding:
    """OBS-001: a health check endpoint must be exposed."""
    rule = "OBS-001"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")
    if not is_app(tree):
        return Finding(rule, Status.SKIPPED, path, None, "this file does not build the Express app")

    route_calls = served(tree)
    if not route_calls:
        return Finding(rule, Status.SKIPPED, path, None, "no routes defined in this file")

    for call in route_calls:
        args = call.get("arguments") or []
        target = str(args[0].get("value") or args[0].get("name") or "") if args else ""
        if any(word in target.lower() for word in ("health", "healthz", "readyz", "livez")):
            return Finding(rule, Status.PASS, path, line_of(call),
                           f"a health endpoint is exposed at {target}")
    return Finding(rule, Status.FAIL, path, first_line(route_calls),
                   "no health endpoint, so the platform cannot tell whether the service is up")


LOGGERS = ("winston", "pino", "bunyan", "morgan", "loglevel", "@logtail/node")


def check_logger(tree: Tree, path: str) -> Finding:
    """OBS-002: structured logging must replace bare console output."""
    rule = "OBS-002"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")
    if not is_app(tree):
        return Finding(rule, Status.SKIPPED, path, None, "this file does not build the Express app")

    if uses_pkg(tree, *LOGGERS):
        return Finding(rule, Status.PASS, path, None, "a structured logger is configured")
    # Projects normally configure the logger in its own module and import it
    # from there, so a local logger import counts as evidence.
    local = [m for m in imports(tree) if m.startswith(".") and "logger" in m.lower()]
    if local:
        return Finding(rule, Status.PASS, path, None, f"a logger is imported from {local[0]}")
    console = [n for n in walk(tree.ast)
               if (name_of(n.get("callee")) or "").startswith("console.")]
    detail = "no structured logger is configured"
    if console:
        detail += f", and {len(console)} bare console call(s) are used instead"
    return Finding(rule, Status.FAIL, path, line_of(console[0]) if console else None, detail)


def check_metrics(tree: Tree, path: str) -> Finding:
    """OBS-003: the process must expose monitoring hooks."""
    rule = "OBS-003"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")
    if not is_app(tree):
        return Finding(rule, Status.SKIPPED, path, None, "this file does not build the Express app")

    if uses_pkg(tree, "prom-client", "express-prom-bundle", "@opentelemetry/api"):
        return Finding(rule, Status.PASS, path, None, "a metrics client is registered")
    for call in routes(tree):
        args = call.get("arguments") or []
        target = str(args[0].get("value", "")).lower() if args else ""
        if "metrics" in target:
            return Finding(rule, Status.PASS, path, line_of(call),
                           "a metrics endpoint is exposed")
    return Finding(rule, Status.FAIL, path, None,
                   "no monitoring hooks, so the platform has nothing to scrape")


def check_sigterm(tree: Tree, path: str) -> Finding:
    """OBS-004: SIGTERM must be handled so connections drain before exit."""
    rule = "OBS-004"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")
    if not listens(tree):
        return Finding(rule, Status.SKIPPED, path, None, "this file starts no server")

    for node in walk(tree.ast):
        if name_of(node.get("callee")) not in ("process.on", "process.once"):
            continue
        args = node.get("arguments") or []
        if args and str(args[0].get("value", "")).upper() == "SIGTERM":
            return Finding(rule, Status.PASS, path, line_of(node), "SIGTERM is handled")
    return Finding(rule, Status.FAIL, path, None,
                   "SIGTERM is not handled, so a redeploy cuts live requests")


def check_catch_all(tree: Tree, path: str) -> Finding:
    """STR-004: the client router must handle unmatched routes."""
    rule = "STR-004"
    if not tree.ok:
        return Finding(rule, Status.UNPARSED, path, tree.line, tree.error or "parse failed")

    jsx_routes = [n for n in find(tree.ast, "JSXElement") if jsx_name(n) == "Route"]
    # A router config object pairs a path with what to render. Matching on the
    # path key alone would catch any object that happens to carry one, which in
    # an Express file is common.
    obj_routes = []
    for n in walk(tree.ast):
        if n.get("type") != "ObjectExpression":
            continue
        keys = {(p.get("key") or {}).get("name") for p in (n.get("properties") or [])}
        if "path" in keys and keys & {"element", "component", "Component", "children"}:
            obj_routes.append(n)
    if not jsx_routes and not obj_routes:
        return Finding(rule, Status.SKIPPED, path, None, "no client routes defined in this file")

    for node in jsx_routes:
        target = jsx_attr(node, "path")
        if target in ("*", "/*"):
            return Finding(rule, Status.PASS, path, line_of(node),
                           "unmatched routes fall through to a catch all")
    for node in obj_routes:
        for prop in node.get("properties") or []:
            if (prop.get("key") or {}).get("name") != "path":
                continue
            value = (prop.get("value") or {}).get("value")
            if value in ("*", "/*"):
                return Finding(rule, Status.PASS, path, line_of(node),
                               "unmatched routes fall through to a catch all")
    return Finding(rule, Status.FAIL, path,
                   first_line(jsx_routes) or first_line(obj_routes),
                   "no catch all route, so an unknown path renders nothing")


# --------------------------------------------------------------------------
# project scoped checks
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Sources:
    """Every parsed source in a project, plus the env template.

    Cross-file rules cannot be decided from one file, so the trees are parsed
    once here and shared rather than reparsed per rule.
    """

    root: Path
    trees: tuple[tuple[str, Tree], ...]
    env_example: str | None

    def ok_trees(self) -> list[tuple[str, Tree]]:
        return [(name, t) for name, t in self.trees if t.ok]

    @property
    def unparsed(self) -> list[str]:
        return [name for name, t in self.trees if not t.ok]


def read_env(root: Path) -> str | None:
    for name in (".env.example", ".env.sample", ".env.template"):
        path = root / name
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return None


def declared_keys(text: str | None) -> set[str]:
    """Keys an env template declares."""
    if not text:
        return set()
    out = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        out.add(line.split("=", 1)[0].strip())
    return out


def load_sources(root: str | Path) -> Sources:
    """Parse every JavaScript file in a project once."""
    base = Path(root)
    files = js_files(base)
    trees = tuple((rel(p, base), tree) for p, tree in zip(files, parse_files(files), strict=True))
    return Sources(root=base, trees=trees, env_example=read_env(base))


def env_coverage(src: Sources, rule: str, prefix: str | None) -> Finding:
    """Shared body for ENV-001 and ENV-003.

    prefix limits which keys are required, since Vite only exposes names
    beginning VITE_ to client code.
    """
    used: dict[str, str] = {}
    for name, tree in src.ok_trees():
        for key in env_keys(tree):
            if prefix and not key.startswith(prefix):
                continue
            used.setdefault(key, name)

    if not used:
        return Finding(rule, Status.SKIPPED, ".env.example", None,
                       "the code reads no environment variables")
    if src.env_example is None:
        return Finding(rule, Status.FAIL, ".env.example", None,
                       f"no .env.example, but the code reads {len(used)} environment key(s)")

    missing = sorted(k for k in used if k not in declared_keys(src.env_example))
    if missing:
        shown = ", ".join(missing[:5]) + (" and more" if len(missing) > 5 else "")
        return Finding(rule, Status.FAIL, ".env.example", None,
                       f"{len(missing)} key(s) read by the code are not declared: {shown}")
    return Finding(rule, Status.PASS, ".env.example", None,
                   f"all {len(used)} environment key(s) are declared")


def check_env_node(src: Sources, rule: str) -> Finding:
    """ENV-001: .env.example must cover every key the code reads."""
    return env_coverage(src, rule, prefix=None)


def check_env_vite(src: Sources, rule: str) -> Finding:
    """ENV-003: .env.example must cover every VITE_ key the code reads."""
    return env_coverage(src, rule, prefix="VITE_")


HOST_RE = re.compile(r"https?://(?!localhost|127\.0\.0\.1|0\.0\.0\.0)[A-Za-z0-9.\-]+")


REQUESTS = re.compile(r"^(window\.|globalThis\.)?(fetch|axios|ky|got|superagent|request|\$|jQuery)(\.\w+)*$")
CHANNELS = ("WebSocket", "EventSource", "Request")
BACKEND = re.compile(r"(api|backend|server|base|service|graphql|endpoint|socket|ws)_?\w*(url|uri|host|endpoint|origin|root|address)"
                     r"|^(base_?url|endpoint|api|backend|server|host)$", re.I)


def host_text(node: dict | None) -> str | None:
    """The address a literal holds, or the literal start of a template."""
    node = node or {}
    if node.get("type") == "Literal":
        text = node.get("value")
    elif node.get("type") == "TemplateLiteral" and node.get("quasis"):
        text = (node["quasis"][0].get("value") or {}).get("cooked")
    else:
        return None
    return text if isinstance(text, str) and HOST_RE.match(text) else None


def request_targets(tree: Tree) -> list[dict]:
    """Literal addresses that requests are sent to, directly or through a name."""
    out: list[dict] = []
    named: set[str] = set()

    def take(node: dict | None) -> None:
        node = node or {}
        if host_text(node):
            out.append(node)
        elif node.get("type") == "Identifier":
            named.add(node["name"])
        elif node.get("type") == "TemplateLiteral":
            quasis, inner = node.get("quasis") or [], node.get("expressions") or []
            if inner and quasis and not (quasis[0].get("value") or {}).get("cooked"):
                take(inner[0])
        elif node.get("type") == "BinaryExpression" and node.get("operator") == "+":
            take(node.get("left"))
        elif node.get("type") == "ObjectExpression":
            for prop in node.get("properties") or []:
                if (prop.get("key") or {}).get("name") in ("url", "baseURL"):
                    take(prop.get("value"))

    for node in walk(tree.ast):
        args = node.get("arguments") or []
        dotted = name_of(node.get("callee")) or ""
        if node.get("type") == "CallExpression" and REQUESTS.match(dotted):
            for arg in args[:2]:
                take(arg)
        elif node.get("type") == "CallExpression" and dotted.endswith(".open") and len(args) > 1:
            take(args[1])
        elif node.get("type") == "NewExpression" and dotted.split(".")[-1] in CHANNELS and args:
            take(args[0])
    return out + [value for name, value in named_hosts(tree) if name in named and value not in out]


def named_hosts(tree: Tree) -> list[tuple[str, dict]]:
    """Every name or key bound to a literal address."""
    out = []
    for node in walk(tree.ast):
        if node.get("type") == "VariableDeclarator":
            pair = (node.get("id") or {}).get("name"), node.get("init")
        elif node.get("type") == "Property":
            key = node.get("key") or {}
            pair = key.get("name") or key.get("value"), node.get("value")
        else:
            continue
        if pair[0] and host_text(pair[1]):
            out.append((str(pair[0]), pair[1]))
    return out


def backend_hosts(tree: Tree) -> list[dict]:
    """Addresses of a backend: what requests are sent to, and what is named as one.

    An address in a link, an image, an SVG namespace or a sentence is content,
    and moving it to the environment would only break the page.
    """
    out = request_targets(tree)
    return out + [v for name, v in named_hosts(tree) if BACKEND.search(name) and v not in out]


def check_api_url(src: Sources, rule: str) -> Finding:
    """ENV-004: the API base URL must come from import.meta.env."""
    for name, tree in src.ok_trees():
        for node in request_targets(tree):
            return Finding(rule, Status.FAIL, name, line_of(node),
                           f"a request targets the literal {host_text(node)}, not import.meta.env")
    if any("VITE_" in k for _, t in src.ok_trees() for k in env_keys(t)):
        return Finding(rule, Status.PASS, ".", None,
                       "request targets come from import.meta.env")
    return Finding(rule, Status.SKIPPED, ".", None, "this project makes no outbound requests")


def check_host_literals(src: Sources, rule: str) -> Finding:
    """ENV-005: no backend host literal may appear in source."""
    hits = [(name, node) for name, tree in src.ok_trees() for node in backend_hosts(tree)]
    if not hits:
        return Finding(rule, Status.PASS, ".", None, "no backend host literals in source")
    name, node = hits[0]
    return Finding(rule, Status.FAIL, name, line_of(node),
                   f"{len(hits)} backend host literal(s) in source, the first {host_text(node)}")


VERSION_RE = re.compile(r"^/?(api/)?v\d+(/|$)", re.IGNORECASE)


def check_versioning(src: Sources, rule: str) -> Finding:
    """API-002: routes must be mounted under a versioned prefix."""
    mounts: list[tuple[str, int, str]] = []
    for name, tree in src.ok_trees():
        if not is_app(tree):
            continue
        for call in uses(tree) + routes(tree):
            for target in paths_of((call.get("arguments") or [None])[0]):
                if target.startswith("/"):
                    mounts.append((name, line_of(call) or 0, target))

    if not mounts:
        return Finding(rule, Status.SKIPPED, ".", None, "no mounted paths found")
    for name, line, target in mounts:
        stripped = target.lstrip("/")
        if VERSION_RE.match(stripped) or re.search(r"/v\d+(/|$)", target):
            return Finding(rule, Status.PASS, name, line,
                           f"routes are mounted under {target}")
    name, line, target = mounts[0]
    return Finding(rule, Status.FAIL, name, line,
                   f"no versioned prefix, the first mount is {target}")


BOUNDARY_HOOKS = ("componentDidCatch", "getDerivedStateFromError")


def check_boundary(src: Sources, rule: str) -> Finding:
    """STR-003: an error boundary must wrap the root of the component tree."""
    defined = None
    for name, tree in src.ok_trees():
        for node in find(tree.ast, "ClassDeclaration"):
            body = (node.get("body") or {}).get("body") or []
            hooks = {(m.get("key") or {}).get("name") for m in body}
            if hooks & set(BOUNDARY_HOOKS):
                defined = (name, (node.get("id") or {}).get("name") or "the boundary")
                break
        if defined:
            break

    roots = []
    for name, tree in src.ok_trees():
        for node in walk(tree.ast):
            dotted = name_of(node.get("callee")) or ""
            if dotted.endswith("createRoot") or dotted.endswith("ReactDOM.render"):
                roots.append((name, tree, node))

    if not roots:
        return Finding(rule, Status.SKIPPED, ".", None, "this project mounts no React root")
    if defined is None:
        name, _, node = roots[0]
        return Finding(rule, Status.FAIL, name, line_of(node),
                       "no error boundary is defined, so a render error blanks the page")

    boundary = defined[1]
    for name, tree, _ in roots:
        rendered = {jsx_name(n) for n in find(tree.ast, "JSXElement")}
        if boundary in rendered or any("boundary" in str(r).lower() for r in rendered):
            return Finding(rule, Status.PASS, name, None,
                           f"{boundary} wraps the root of the component tree")
    name, _, node = roots[0]
    return Finding(rule, Status.FAIL, name, line_of(node),
                   f"{boundary} is defined in {defined[0]} but does not wrap the root")


# --------------------------------------------------------------------------
# rule wiring
# --------------------------------------------------------------------------

# Rules decided by one file on its own.
CHECKS = {
    "SEC-002": check_helmet,
    "SEC-003": check_cors,
    "SEC-004": check_csp,
    "ENV-002": check_port,
    "CON-001": check_db_env,
    "CON-002": check_pool,
    "API-001": check_rate_limit,
    "API-003": check_error_mw,
    "STR-001": check_service_layer,
    "STR-002": check_thin_routes,
    "STR-004": check_catch_all,
    "OBS-001": check_health,
    "OBS-002": check_logger,
    "OBS-003": check_metrics,
    "OBS-004": check_sigterm,
}

# Rules that need the whole project, matching their cross_file scope in the
# frozen store. One verdict per project rather than one per file.
PROJECT_CHECKS = {
    "ENV-001": check_env_node,
    "ENV-003": check_env_vite,
    "ENV-004": check_api_url,
    "ENV-005": check_host_literals,
    "API-002": check_versioning,
    "STR-003": check_boundary,
}


def check_file(path: str | Path, root: str | Path | None = None) -> list[Finding]:
    """Run every file scoped AST check against one file."""
    p = Path(path)
    name = rel(p, root) if root else str(p)
    tree = parse_file(p)
    return [fn(tree, name) for fn in CHECKS.values()]


def check_project(root: str | Path) -> list[Finding]:
    """Run every AST check across a project.

    File scoped rules produce one finding per file. Cross-file rules produce
    one finding for the project. Aggregation and scoring are audit.py, so
    nothing is summarised here.
    """
    base = Path(root)
    if not base.is_dir():
        raise NotADirectoryError(f"not a project directory: {base}")

    src = load_sources(base)
    out: list[Finding] = []
    for name, tree in src.trees:
        out.extend(fn(tree, name) for fn in CHECKS.values())
    out.extend(fn(src, rule_id) for rule_id, fn in PROJECT_CHECKS.items())
    logger.info("ran %s AST checks across %s", len(out), base)
    return out
