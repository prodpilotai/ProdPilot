"""Fixes fitted to the project they go into.

Each case is a shape found in a real repository that 1.1.0 repaired in a way
that satisfied the rule and broke the project. The whole path runs: the audit
raises the rule, the contract is rendered and applied, and the rule's own
checker decides. What the file says afterwards is then checked as well, because
the checker being satisfied is what let these through.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from prodpilot import audit, fitting
from prodpilot.applying import applier
from prodpilot.dispatch import Fixer
from prodpilot.findings import Status
from prodpilot.jsparse import parse
from prodpilot.loop import Loop
from prodpilot.verify import verifier

EXPRESS = {"name": "p", "scripts": {"start": "node app.js"}, "dependencies": {"express": "^4.18.0"}}
VITE = {"name": "p", "scripts": {"build": "vite build"},
        "dependencies": {"react": "^18.0.0", "react-dom": "^18.0.0"}, "devDependencies": {"vite": "^5.0.0"}}


def project(root: Path, files: dict[str, str], pkg: dict = EXPRESS) -> Path:
    for path, text in {"package.json": json.dumps(pkg, indent=2) + "\n", **files}.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(text.encode("utf-8"))
    return root


def fix(root: Path, *rules: str):
    """Repair only the named rules, as the loop would."""
    fixer = Fixer(root, applier(root), verifier(root))
    issues = [i for i in audit.run(root).issues if i.rule_id in rules]
    assert {i.rule_id for i in issues} == set(rules), "the audit did not raise every rule named"
    return Loop(fixer.resolve).run(issues)


def text(root: Path, path: str = "app.js") -> str:
    found = (root / path).read_text(encoding="utf-8")
    if path.endswith((".js", ".jsx")):
        assert parse(found).ok, found
    return found


def failing(root: Path) -> set[str]:
    return {i.rule_id for i in audit.run(root).issues}


# ------------------------------------------------------------------ names


def test_an_app_called_server_keeps_its_name(tmp_path: Path):
    """It wrote app.use(...) and a second const server, so the app stopped at start."""
    root = project(tmp_path, {"app.js": 'const express = require("express");\nconst server = express();\n'
                                        'server.get("/", (req, res) => res.send("x"));\n'
                                        'server.listen(4000, () => console.log("up"));\n'})
    run = fix(root, "SEC-002", "SEC-004", "ENV-002", "OBS-001", "OBS-004", "API-003")
    got = text(root)

    assert not run.review
    assert "app.use" not in got and got.count("const server") == 1
    assert "const httpServer = server.listen(process.env.PORT || 4000, () => console.log(\"up\"))" in got
    assert "httpServer.close(" in got


def test_an_app_kept_on_this_is_fitted_inside_its_class(tmp_path: Path):
    root = project(tmp_path, {"app.js": 'const express = require("express");\nclass App {\n  constructor() {\n'
                                        '    this.app = express();\n    this.app.get("/", (q, s) => s.send("x"));\n'
                                        '  }\n}\nmodule.exports = App;\n'})
    assert not fix(root, "SEC-002").review
    assert '    this.app.use(require("helmet")(' in text(root)


def test_an_app_without_a_name_is_refused_with_the_reason(tmp_path: Path):
    root = project(tmp_path, {"app.js": 'const express = require("express");\n'
                                        'express().get("/", (q, s) => s.send("x")).listen(process.env.PORT);\n'})
    run = fix(root, "SEC-002")

    assert run.review[0].attempts == 1 and "without giving it a name" in run.review[0].reason


# ------------------------------------------------------------------ modules


def test_an_es_module_gets_imports_and_no_require(tmp_path: Path):
    root = project(tmp_path, {"app.js": 'import express from "express";\nconst app = express();\n'
                                        'app.get("/", (req, res) => res.send("x"));\n'
                                        'app.listen(process.env.PORT);\n'}, {**EXPRESS, "type": "module"})
    run = fix(root, "SEC-002", "SEC-003", "API-001", "OBS-002", "OBS-003")
    got = text(root)

    assert not run.review
    assert "require(" not in got
    assert got.startswith("import ") and got.count('from "helmet"') == 1


def test_a_name_already_taken_in_a_module_is_not_taken_again(tmp_path: Path):
    root = project(tmp_path, {"app.js": 'import express from "express";\nconst cors = 1;\nconst app = express();\n'
                                        'app.get("/", (q, s) => s.send(cors));\n'}, {**EXPRESS, "type": "module"})
    fix(root, "SEC-003")
    assert 'import prodpilotCors from "cors";' in text(root)


# ------------------------------------------------------------------ the server


def test_the_port_fix_keeps_the_callback_and_the_port(tmp_path: Path):
    """The whole call was replaced, and with it what the app did once it was up."""
    root = project(tmp_path, {"app.js": 'const app = require("express")();\nconst http = 1;\n',
                              "bin/www.js": 'const app = require("../app");\nconst port = 8080;\n'
                                            'app.listen(port, "0.0.0.0", () => {\n  connect();\n});\n'})
    fix(root, "ENV-002")
    assert 'app.listen(process.env.PORT || port, "0.0.0.0", () => {\n  connect();\n});' in text(root, "bin/www.js")


@pytest.mark.parametrize("start", [
    'app.set("port", process.env.PORT || 3000);\napp.listen(app.get("port"));',
    "const port = process.env.PORT;\napp.listen({ port });",
    'const server = require("http").createServer(app);\nserver.listen(process.env.PORT);\n'
    'require("socket.io").listen(server);',
])
def test_a_port_that_comes_from_the_environment_is_recognised(tmp_path: Path, start: str):
    root = project(tmp_path, {"app.js": f'const express = require("express");\nconst app = express();\n{start}\n'})
    assert "ENV-002" not in failing(root)


def test_carriage_returns_and_emoji_do_not_move_an_edit(tmp_path: Path):
    source = ('// ready 😀\r\nconst express = require("express");\r\nconst app = express();\r\n'
              'app.listen(3000, () => console.log("😀"));\r\n')
    root = project(tmp_path, {"app.js": source})
    fix(root, "ENV-002")
    got = (root / "app.js").read_bytes().decode("utf-8")
    assert got == source.replace("listen(3000", "listen(process.env.PORT || 3000")


# ------------------------------------------------------------------ addresses


@pytest.mark.parametrize("path, prefix", [("/users", "/v1"), ("/api/users", "/api/v1")])
def test_versioning_adds_an_address_and_removes_none(tmp_path: Path, path: str, prefix: str):
    root = project(tmp_path, {"app.js": f'const express = require("express");\nconst app = express();\n'
                                        f'app.get("{path}", (q, s) => s.send("x"));\n'})
    assert not fix(root, "API-002").review
    got = text(root)
    assert f'app.get("{path}",' in got and f'app.use("{prefix}", (req, res, next) =>' in got


def test_versioning_stays_above_middleware_so_each_runs_once(tmp_path: Path):
    root = project(tmp_path, {"app.js": 'const express = require("express");\nconst app = express();\n'
                                        'app.get("/a", (q, s) => s.send("x"));\n'})
    fix(root, "API-002", "OBS-002", "SEC-002")
    got = text(root)
    assert got.index('app.use("/v1"') < got.index("pino-http") and got.index('app.use("/v1"') < got.index("helmet")


# ------------------------------------------------------------------ order


def test_a_new_route_never_lands_above_helmet(tmp_path: Path):
    root = project(tmp_path, {"app.js": 'const express = require("express");\nconst helmet = require("helmet");\n'
                                        'const app = express();\napp.use(helmet());\n'
                                        'app.get("/", (q, s) => s.send("x"));\n'})
    run = fix(root, "OBS-001", "OBS-003")
    assert not run.review and "SEC-002" not in failing(root)


def test_a_handler_above_the_routes_is_moved_not_doubled(tmp_path: Path):
    handler = "app.use((err, req, res, next) => {\n  res.status(500).json({ mine: true });\n});"
    root = project(tmp_path, {"app.js": f'const express = require("express");\nconst app = express();\n{handler}\n'
                                        'app.get("/", (q, s) => s.send("x"));\napp.listen(process.env.PORT);\n'})
    assert not fix(root, "API-003").review
    got = text(root)
    assert got.count("mine: true") == 1
    assert got.index('app.get("/"') < got.index("mine: true") < got.index("app.listen")


def test_a_named_error_handler_counts(tmp_path: Path):
    root = project(tmp_path, {"app.js": 'const express = require("express");\nconst app = express();\n'
                                        'const { errorHandler } = require("./mw");\n'
                                        'app.get("/", (q, s) => s.send("x"));\napp.use(errorHandler);\n'})
    assert "API-003" not in failing(root)


def test_routes_added_in_a_loop_stay_ahead_of_the_handler(tmp_path: Path):
    root = project(tmp_path, {"app.js": 'const express = require("express");\nconst app = express();\n'
                                        'app.get("/", (q, s) => s.send("x"));\n'
                                        '["a", "b"].forEach((n) => {\n  app.use("/" + n, require("./" + n));\n});\n'})
    fix(root, "API-003")
    assert text(root).index("});\napp.use((err") > 0


# ------------------------------------------------------------------ what a page needs


def test_a_site_with_pages_keeps_its_scripts_and_an_api_stays_strict(tmp_path: Path):
    app = ('const express = require("express");\nconst app = express();\n'
           'app.get("/", (q, s) => s.render("home"));\n')
    pages = project(tmp_path / "a", {"app.js": app, "views/home.ejs": "<script>go()</script>"})
    api = project(tmp_path / "b", {"app.js": app})
    fix(pages, "SEC-002")
    fix(api, "SEC-002")
    assert "'unsafe-inline'" in text(pages) and "\"object-src\": [\"'none'\"]" in text(pages)
    assert "\"default-src\": [\"'none'\"]" in text(api) and "unsafe-inline" not in text(api)


def test_a_built_site_names_the_hosts_its_scripts_come_from(tmp_path: Path):
    root = project(tmp_path, {
        "index.html": '<script src="https://cdn.example.com/lib.js"></script><div id="root"></div>',
        "src/main.jsx": "export default 1;"}, VITE)
    fix(root, "BLD-009")
    conf = text(root, "nginx.conf")
    assert "script-src 'self' 'wasm-unsafe-eval' https://cdn.example.com;" in conf
    assert "style-src 'self' 'unsafe-inline' https:" in conf


# ------------------------------------------------------------------ CORS


@pytest.mark.parametrize("had, has", [
    ("cors()", "cors({ origin: process.env.CORS_ORIGIN })"),
    ('cors({ origin: "*", credentials: true })', "cors({ origin: process.env.CORS_ORIGIN, credentials: true })"),
    ('cors({ origin: "https://a.b" })', 'cors({ origin: process.env.CORS_ORIGIN || "https://a.b" })'),
    ("cors({ origin: (o, cb) => cb(null, true) })", "cors({ origin: process.env.CORS_ORIGIN || ((o, cb) => cb(null, true)) })"),
    ("cors({ methods: [1] })", "cors({ origin: process.env.CORS_ORIGIN, methods: [1] })"),
])
def test_a_cors_configuration_is_corrected_where_it_is(tmp_path: Path, had: str, has: str):
    root = project(tmp_path, {"app.js": 'const express = require("express");\nconst cors = require("cors");\n'
                                        f"const app = express();\napp.use({had});\n"})
    assert not fix(root, "SEC-003").review
    assert has in text(root)


def test_cors_options_decided_per_request_are_left_alone(tmp_path: Path):
    root = project(tmp_path, {"app.js": 'const express = require("express");\nconst cors = require("cors");\n'
                                        "const app = express();\napp.use(cors((req, cb) => cb(null, pick(req))));\n"})
    assert "changing what it does" in fix(root, "SEC-003").review[0].reason


# ------------------------------------------------------------------ what is not production code


def test_tests_examples_and_bundles_are_neither_judged_nor_changed(tmp_path: Path):
    bad = 'const express = require("express");\nconst app = express();\napp.get("/", (q, s) => s.send());\napp.listen(1);\n'
    root = project(tmp_path, {"index.js": "module.exports = 1;\n", "test/app.js": bad, "examples/a.js": bad,
                              "lib/a.test.js": bad, "public/js/x.js": bad, "x.min.js": bad})
    assert not failing(root) & {"SEC-002", "ENV-002", "API-003", "OBS-001"}


TOP = 'const express = require("express");\nconst app = express();\n'


def verdict(root: Path, rule: str) -> Status:
    return next(r.status for r in audit.run(root).results if r.rule.rule_id == rule)


@pytest.mark.parametrize("line", [
    'app.use("/users", require("./users"));',
    'const users = require("./routes/users");\napp.use(users);',
    'const r = express.Router();\napp.use(r);',
    'require("./routes")(app);',
])
def test_an_app_that_only_mounts_routers_is_judged_and_fixed(tmp_path: Path, line: str):
    """The layout express-generator writes. The rules skipped it, so nobody heard it had no helmet."""
    root = project(tmp_path, {"app.js": TOP + line + "\n"})
    rules = ("SEC-002", "API-003", "OBS-001")
    assert {verdict(root, r) for r in rules} == {Status.FAIL}

    fix(root, *rules, "SEC-004", "OBS-003")
    assert {verdict(root, r) for r in rules} == {Status.PASS}
    text = (root / "app.js").read_text(encoding="utf-8")
    assert text.index("helmet") < text.index(line.splitlines()[-1]) < text.index("err, req, res, next")


@pytest.mark.parametrize("line", ['app.use(express.json());', 'app.use(express.static("public"));',
                                  'app.use("/files", express.static("files"));', 'app.use(require("./auth"));'])
def test_middleware_alone_is_not_a_router(tmp_path: Path, line: str):
    root = project(tmp_path, {"app.js": TOP + line + "\n"})
    assert verdict(root, "API-003") is Status.SKIPPED


def test_two_parts_of_helmet_are_not_helmet(tmp_path: Path):
    """The fix for another rule adds these two, and SEC-002 then passed without its own headers."""
    parts = 'app.use(require("helmet").contentSecurityPolicy());\napp.use(require("helmet").hsts());\n'
    root = project(tmp_path, {"app.js": TOP + parts + 'app.get("/", (q, s) => s.end());\n'})
    assert verdict(root, "SEC-002") is Status.FAIL
    (root / "app.js").write_text(TOP + 'app.use(require("helmet")());\napp.get("/", (q, s) => s.end());\n', encoding="utf-8")
    assert verdict(root, "SEC-002") is Status.PASS


# ------------------------------------------------------------------ hosts in a front end


def test_only_addresses_that_are_called_are_moved(tmp_path: Path):
    source = ('const API_URL = "https://api.site.com/v2";\n'
              'export const load = () => fetch(`https://api.site.com/users/${1}`);\n'
              "export const Icon = () => (\n"
              '  <svg xmlns="http://www.w3.org/2000/svg"><a href="https://github.com/me">me</a></svg>\n);\n')
    root = project(tmp_path, {"src/a.jsx": source, ".env.example": ""}, VITE)
    run = fix(root, "ENV-004", "ENV-005")
    got = text(root, "src/a.jsx")

    assert not run.review
    assert "fetch(`${import.meta.env.VITE_API_BASE_URL}/users/${1}`)" in got
    assert "const API_URL = `${import.meta.env.VITE_API_BASE_URL}/v2`;" in got
    assert 'xmlns="http://www.w3.org/2000/svg"' in got and 'href="https://github.com/me"' in got
    # Without the value, whoever deploys the site would have to find it in the history.
    assert "VITE_API_BASE_URL=https://api.site.com" in text(root, ".env.example")


def test_links_alone_are_not_a_backend(tmp_path: Path):
    root = project(tmp_path, {"src/a.jsx": 'export const L = () => <a href="https://react.dev/learn">x</a>;\n'
                                           'export const links = [{ title: "x", href: "https://vite.dev/guide" }];\n'}, VITE)
    assert not failing(root) & {"ENV-004", "ENV-005"}


# ------------------------------------------------------------------ databases


def test_a_local_address_stays_as_the_fallback_and_a_login_does_not(tmp_path: Path):
    files = {"app.js": 'require("express")();\n',
             "db.js": 'const mongoose = require("mongoose");\nmongoose.connect("mongodb://localhost:27017/x");\n'}
    root = project(tmp_path / "a", files)
    assert not fix(root, "CON-001").review
    assert 'process.env.DATABASE_URL || "mongodb://localhost:27017/x"' in text(root, "db.js")

    root = project(tmp_path / "b", {**files, "db.js": files["db.js"].replace("localhost", "me:pw@h.net")})
    assert not fix(root, "CON-001").review
    assert "mongoose.connect(process.env.DATABASE_URL)" in text(root, "db.js")


def test_a_pool_replaces_the_connection_it_is_about(tmp_path: Path):
    """An unused pool was added to the end of a file, which only the checker noticed."""
    root = project(tmp_path, {"app.js": 'require("express")();\n',
                              "db.js": 'const pg = require("pg");\nconst db = new pg.Client(process.env.U);\n'
                                       "db.connect();\nmodule.exports = db;\n"})
    assert not fix(root, "CON-002").review
    assert "new pg.Pool(process.env.U)" in text(root, "db.js") and "Client" not in text(root, "db.js")


def test_a_connection_with_transactions_is_left_for_a_person(tmp_path: Path):
    root = project(tmp_path, {"app.js": 'require("express")();\n',
                              "db.js": 'const mysql = require("mysql");\nconst c = mysql.createConnection(process.env.U);\n'
                                       "c.beginTransaction(() => {});\n"})
    assert "change what it does" in fix(root, "CON-002").review[0].reason


# ------------------------------------------------------------------ package.json


def test_a_watcher_is_replaced_and_kept_for_development(tmp_path: Path):
    root = project(tmp_path, {"app.js": "1;\n"},
                   {**EXPRESS, "scripts": {"start": "NODE_ENV=production nodemon --watch src ./app.js"}})
    assert not fix(root, "BLD-004").review
    scripts = json.loads(text(root, "package.json"))["scripts"]
    assert scripts == {"start": "NODE_ENV=production node ./app.js",
                       "dev": "NODE_ENV=production nodemon --watch src ./app.js"}


def test_keys_go_in_order_where_the_block_is_in_order(tmp_path: Path):
    """npm sorts dependencies, and a project's lint step can insist on it."""
    root = project(tmp_path, {"app.js": 'const express = require("express");\nconst app = express();\napp.get("/", (q, s) => s.end());\n'},
                   {**EXPRESS, "scripts": {"build": "x", "test": "y"}, "dependencies": {"express": "^4.18.0", "zod": "^3.0.0"}})
    assert not fix(root, "SEC-002", "BLD-004").review
    made = json.loads(text(root, "package.json"))
    assert list(made["dependencies"]) == ["express", "helmet", "zod"]
    assert list(made["scripts"]) == ["build", "start", "test"]


@pytest.mark.parametrize("declared, pinned", [(">=14", ">=24 <25"), (">=18 <23", ">=22 <23"), (None, ">=24 <25")])
def test_an_engine_range_is_replaced_not_repeated(tmp_path: Path, declared, pinned):
    pkg = {**EXPRESS, **({"engines": {"node": declared, "npm": ">=6"}} if declared else {})}
    root = project(tmp_path, {"app.js": "1;\n"}, pkg)
    assert not fix(root, "BLD-005").review
    assert text(root, "package.json").count('"node"') == 1
    assert json.loads(text(root, "package.json"))["engines"]["node"] == pinned


def test_a_project_held_to_an_old_node_is_not_moved(tmp_path: Path):
    root = project(tmp_path, {"app.js": "1;\n"}, {**EXPRESS, "engines": {"node": "8.x"}})
    assert "decision for its owner" in fix(root, "BLD-005").review[0].reason


def test_a_limiter_the_projects_express_refuses_is_not_added(tmp_path: Path):
    root = project(tmp_path, {"app.js": 'const express = require("express");\nconst app = express();\n'},
                   {**EXPRESS, "dependencies": {"express": "3.x"}})
    assert "stop npm installing" in fix(root, "API-001").review[0].reason
    assert "express-rate-limit" not in text(root, "package.json")


# ------------------------------------------------------------------ images


def test_a_react_image_serves_the_configuration_on_the_port_it_declares(tmp_path: Path):
    root = project(tmp_path, {"src/main.jsx": "export default 1;"}, VITE)
    assert not fix(root, "BLD-007", "BLD-009", ).review
    made = text(root, "Dockerfile")
    assert "COPY nginx.conf /etc/nginx/conf.d/default.conf" in made and "EXPOSE 8080" in made
    assert "listen 8080;" in text(root, "nginx.conf")


def test_pnpm_is_installed_and_its_lockfile_copied(tmp_path: Path):
    root = project(tmp_path, {"src/main.jsx": "1;", "pnpm-lock.yaml": "lockfileVersion: '6.0'\n",
                              "vite.config.js": 'export default { build: { outDir: "build" } };'}, VITE)
    fix(root, "BLD-007", "BLD-009")
    made = text(root, "Dockerfile")
    assert "RUN npm install -g pnpm@8\nCOPY package.json pnpm-lock.yaml ./\nRUN pnpm install --frozen-lockfile" in made
    assert "COPY --from=build /app/build /usr/share/nginx/html" in made


OWN = ('FROM node:18-alpine\nWORKDIR /srv\nENV A=1\nCOPY . .\nRUN npm install --production\n'
       'EXPOSE 4000\nCMD ["node", "app.js"]\n')


def test_an_owners_dockerfile_is_split_and_keeps_what_it_said(tmp_path: Path):
    root = project(tmp_path, {"app.js": "1;\n", "Dockerfile": OWN})
    assert not fix(root, "BLD-006").review
    made = text(root, "Dockerfile")
    assert made.count("FROM node:18-alpine AS") == 2 and "npm install --production" in made
    runtime = made.split("AS runtime")[1]
    assert all(x in runtime for x in ("ENV A=1", "EXPOSE 4000", 'CMD ["node", "app.js"]', "/srv"))


@pytest.mark.parametrize("old, new", [
    ("RUN npm install --production", "RUN apk add --no-cache ffmpeg && npm install"),
    ("FROM node:18-alpine", "ARG V=18\nFROM node:$V-alpine"),
])
def test_a_dockerfile_with_its_own_setup_is_left_alone(tmp_path: Path, old: str, new: str):
    root = project(tmp_path, {"app.js": "1;\n", "Dockerfile": OWN.replace(old, new)})
    assert "by hand" in fix(root, "BLD-006").review[0].reason
    assert text(root, "Dockerfile") == OWN.replace(old, new)


@pytest.mark.parametrize("image, user", [("node:20", "node"), ("mhart/alpine-node:14", "1000:1000")])
def test_an_image_only_runs_as_a_user_it_has(tmp_path: Path, image: str, user: str):
    """USER node on an image without one: Docker refuses to start the container."""
    root = project(tmp_path, {"app.js": "1;\n", "Dockerfile": f'FROM --platform=linux/amd64 {image}\nWORKDIR /a\nCMD ["node", "app.js"]\n'})
    assert not fix(root, "SEC-001").review
    assert f"USER {user}\nCMD" in text(root, "Dockerfile")


def test_nginx_settings_go_into_the_file_the_project_has(tmp_path: Path):
    conf = "server {\n  listen 80;\n  location / {\n    root /usr/share/nginx/html;\n  }\n}\n"
    root = project(tmp_path, {"docker/nginx.conf": conf, "src/a.jsx": "1;"}, VITE)
    assert not fix(root, "BLD-013", "OBS-005", "SEC-006").review
    got = text(root, "docker/nginx.conf")
    assert "root /usr/share/nginx/html;" in got and "try_files $uri $uri/ /index.html;" in got
    assert got.count("location / {") == 1 and not (root / "nginx.conf").exists()


def test_the_position_of_a_character_is_the_same_in_both_languages():
    source = 'f("😀");\ng("😀😀", h());'
    code = fitting.Code("a.js", source, parse(source))
    assert [code.of(n) for n in fitting.walk(code.tree.ast) if n["type"] == "CallExpression"] == [
        'f("😀")', 'g("😀😀", h())', "h()"]
