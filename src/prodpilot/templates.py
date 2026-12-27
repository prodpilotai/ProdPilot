"""STATIC fix templates for the bounded agentic loop.

This module holds the fixed template dictionary for every rule the frozen store
classifies STATIC, and renders each into the first form of the fix contract.

It produces no DYNAMIC-PARAMETRIC extraction, no DYNAMIC-DELEGATED
constraint, no MCP wiring and no verification.

What is fixed and what is fitted
--------------------------------
The design defines a STATIC rule as one whose correct fix is the same for every
codebase, resolved by a fixed dictionary lookup. Every template here is a
constant, and which one applies depends on the rule alone.

What the project calls its application, whether it loads packages with require
or import, where its routes begin and which port it already used are not part of
the fix, but a fix that ignores them does not work. Module fitting supplies them
from the parsed source once the project is known. 1.x left them out, wrote app
everywhere, and stopped apps that had chosen another name.

Where file_path comes from
--------------------------
The fix contract carries a file_path. It arrives on the audit finding, which
the audit already produced. A template that targets a fixed path, such as
.dockerignore, carries that path itself and ignores the finding.

Anchors
-------
The contract allows an exact existing line or a locator. These templates use a
small set of named locators, listed in ANCHORS below, and fitting replaces each
one that lies in source code with the exact line it means in this project. An
agent is told line 14, not "before the first route".

Applying the same contract twice
---------------------------------
The loop retries a rule that still fails, so a contract can reach the same file
more than once. Every content contract is therefore idempotent: content already
present at its place is left as it is, and the constraint says so. Without that,
a retry duplicates middleware, and a duplicated metrics registration throws at
startup.

Packages a contract depends on
-------------------------------
Content that requires a package is only correct if the project declares it, or
the service crashes on its first require. Each such template lists the packages
it needs with a version range, the instruction carries them, and the constraint
asks for any that package.json does not already declare to be added to its
dependencies. A range already declared is left alone.

Content that reads an environment key lists that key the same way, and an
existing .env.example that does not declare it gains it as KEY=. Without that
the fix makes ENV-001 fail and the regression guard reverts it, which the full
chain run saw SEC-003 do on four projects.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from prodpilot.audit import RuleResult
from prodpilot.findings import Finding
from prodpilot.rules import FixType, Rule, get_rule

logger = logging.getLogger(__name__)

CONSTRAINT = (
    "Apply exactly this change. If the content is already in place, leave the "
    "file as it is. Add any listed package that package.json does not already "
    "declare to its dependencies, and any listed environment key that an "
    "existing .env.example does not declare to that file as KEY=. Put any "
    "listed import with the imports at the top of the same file. When packages "
    "were added and the project has a lockfile, bring it up to date with the "
    "package manager. Make no other modifications."
)

# The locator a fitted contract uses. line:12 names line 12 and line:12-15 the
# lines from 12 to 15, replaced whole, or inserted after when the action is
# insert_after. line:0 is the top of the file.
LINE = "line:"


class Action(str, Enum):
    """The three actions the design allows."""

    CREATE_FILE = "create_file"
    INSERT_AFTER = "insert_after"
    REPLACE_BLOCK = "replace_block"


# Named locators, used where no literal line can be promised across projects.
ANCHORS = {
    "file:end": "the end of the file",
    "package:root": "inside the top level object of package.json",
    "package:scripts": "inside the scripts object of package.json",
    "docker:before-cmd": "immediately before the CMD or ENTRYPOINT instruction",
    "express:before-routes": "after the app is created and before the first route",
    "express:after-routes": "after the last route registration",
    "express:after-listen": "after the call that starts the server",
    "express:listen-call": "the existing call that starts the server",
    "express:cors-call": "the existing cors registration, or before the first route if there is none",
    "nginx:server": "inside the server block",
    "nginx:root-location": "the location block that serves the application root",
}


class TemplateError(Exception):
    """Raised when a template is asked for a rule it does not cover."""


@dataclass(frozen=True)
class Template:
    """One fixed fix, invariant across every codebase."""

    template_id: str
    action: Action
    anchor: str
    content: str
    rationale: str
    path: str | None = None
    packages: tuple[tuple[str, str], ...] = ()
    env: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.action is Action.CREATE_FILE and not self.path:
            raise TemplateError(f"{self.template_id}: create_file needs a fixed path")
        if self.anchor not in ANCHORS and self.action is not Action.CREATE_FILE:
            raise TemplateError(f"{self.template_id}: unknown anchor {self.anchor}")


@dataclass(frozen=True)
class Instruction:
    """The first form of the fix contract."""

    rule_id: str
    action: Action
    file_path: str
    anchor: str
    content: str
    rationale: str
    constraint: str = CONSTRAINT
    packages: tuple[tuple[str, str], ...] = ()
    env: tuple[str, ...] = ()
    imports: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "action": self.action.value,
            "file_path": self.file_path,
            "anchor": self.anchor,
            "content": self.content,
            "rationale": self.rationale,
            "constraint": self.constraint,
            "packages": dict(self.packages),
            "env": list(self.env),
            "imports": list(self.imports),
        }


# --------------------------------------------------------------------------
# file bodies, kept as constants so a template is a lookup and nothing more
# --------------------------------------------------------------------------

NODE_DOCKERIGNORE = """\
node_modules
npm-debug.log*
.git
.gitignore
.env
.env.*
!.env.example
coverage
.vscode
Dockerfile
.dockerignore
README.md
"""

REACT_DOCKERIGNORE = """\
node_modules
npm-debug.log*
.git
.gitignore
.env
.env.*
!.env.example
coverage
dist
build
.vscode
Dockerfile
.dockerignore
README.md
"""

NODE_GITIGNORE = """\
node_modules/

.env
.env.*
!.env.example

coverage/
*.log
.DS_Store
"""

REACT_GITIGNORE = """\
node_modules/
dist/
build/

.env
.env.*
!.env.example

coverage/
*.log
.DS_Store
"""

NGINX_CONF = """\
server {
    listen 8080;
    server_name _;
    root /usr/share/nginx/html;

    access_log /dev/stdout;
    error_log /dev/stderr warn;

    add_header Content-Security-Policy "default-src 'self'" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header X-Frame-Options "DENY" always;
    add_header Referrer-Policy "no-referrer" always;

    location /health {
        access_log off;
        add_header Content-Type text/plain;
        return 200 "ok";
    }

    location / {
        try_files $uri $uri/ /index.html;
    }
}
"""

ERROR_MIDDLEWARE = """\
app.use((err, req, res, next) => {
  const status = err.status || 500;
  res.status(status).json({ error: { message: "Request failed", status } });
});
"""

# Fitting puts this under the name the project's server has.
GRACEFUL_SHUTDOWN = """\
process.on("SIGTERM", () => {
  server.close(() => {
    process.exit(0);
  });
});
"""

HELMET = """\
app.use(require("helmet")());
"""

CORS_FROM_ENV = """\
app.use(require("cors")({ origin: process.env.CORS_ORIGIN }));
"""

# Render and most platforms terminate TLS at a proxy, so without trusting it
# every client shares the proxy's address and one limit throttles them all.
RATE_LIMIT = """\
app.set("trust proxy", 1);
app.use(require("express-rate-limit")({ windowMs: 60000, limit: 300 }));
"""

CSP_HEADERS = """\
app.use(require("helmet").contentSecurityPolicy());
app.use(require("helmet").hsts({ maxAge: 31536000 }));
app.use((req, res, next) => {
  if (req.headers["x-forwarded-proto"] === "http") {
    return res.redirect(301, "https://" + req.headers.host + req.originalUrl);
  }
  next();
});
"""

METRICS_HOOKS = """\
if (!require("prom-client").register.getSingleMetric("process_cpu_seconds_total")) {
  require("prom-client").collectDefaultMetrics();
}
app.get("/metrics", async (req, res) => {
  res.set("Content-Type", require("prom-client").register.contentType);
  res.end(await require("prom-client").register.metrics());
});
"""

# Version ranges for the packages the Node code templates require, checked
# against the registry when they were set.
HELMET_PKG = ("helmet", "^8.1.0")
CORS_PKG = ("cors", "^2.8.5")


def tpl(
    template_id: str,
    action: Action,
    anchor: str,
    content: str,
    rationale: str,
    path: str | None = None,
    packages: tuple[tuple[str, str], ...] = (),
    env: tuple[str, ...] = (),
) -> Template:
    return Template(template_id, action, anchor, content, rationale, path, packages, env)


# --------------------------------------------------------------------------
# the dictionary, one entry per STATIC rule
# --------------------------------------------------------------------------

TEMPLATES: dict[str, Template] = {
    # ---- Node, files and configuration ----
    "BLD-002": tpl(
        "tpl.node.dockerignore", Action.CREATE_FILE, "", NODE_DOCKERIGNORE,
        "Keeps dependencies, git metadata and environment files out of the image.",
        path=".dockerignore",
    ),
    "GIT-001": tpl(
        "tpl.node.gitignore", Action.CREATE_FILE, "", NODE_GITIGNORE,
        "Keeps dependencies, build output and environment files out of the repository.",
        path=".gitignore",
    ),
    "GIT-002": tpl(
        "tpl.node.gitignore_node_modules", Action.INSERT_AFTER, "file:end",
        "node_modules/\n",
        "Dependencies are reinstalled from the manifest and must not be committed.",
        path=".gitignore",
    ),
    "SCR-001": tpl(
        "tpl.node.gitignore_env", Action.INSERT_AFTER, "file:end",
        ".env\n.env.production\n!.env.example\n",
        "Environment files carry real credentials and must never be committed.",
        path=".gitignore",
    ),
    "BLD-005": tpl(
        "tpl.node.engine_pin", Action.INSERT_AFTER, "package:root",
        '"engines": {\n    "node": ">=24 <25"\n  },\n',
        "Pins the runtime to one LTS release line so the platform cannot pick another version.",
        path="package.json",
    ),
    "SEC-001": tpl(
        "tpl.node.non_root_user", Action.INSERT_AFTER, "docker:before-cmd",
        "USER node\n",
        "Runs the process as an unprivileged user so a compromise cannot own the container.",
        path="Dockerfile",
    ),

    # ---- Node, code ----
    "SEC-002": tpl(
        "tpl.node.helmet_registered", Action.INSERT_AFTER, "express:before-routes",
        HELMET,
        "Registers security headers before any route so every response carries them.",
        packages=(HELMET_PKG,),
    ),
    "SEC-003": tpl(
        "tpl.node.cors_from_env", Action.REPLACE_BLOCK, "express:cors-call",
        CORS_FROM_ENV,
        "Reads the allowed origin from the environment instead of trusting every caller. "
        "An existing configuration is corrected in place, since a second one would leave "
        "the first still answering with the old origin.",
        packages=(CORS_PKG,),
        env=("CORS_ORIGIN",),
    ),
    "SEC-004": tpl(
        "tpl.node.csp_headers", Action.INSERT_AFTER, "express:before-routes",
        CSP_HEADERS,
        "Sets a Content Security Policy, enables HSTS and redirects plain HTTP to HTTPS.",
        packages=(HELMET_PKG,),
    ),
    "ENV-002": tpl(
        "tpl.node.port_from_env", Action.REPLACE_BLOCK, "express:listen-call",
        "app.listen(process.env.PORT || 3000);\n",
        "Reads the listening port from the environment, which is how the platform assigns "
        "it. The port the project used stays as the fallback, and so does the callback.",
        env=("PORT",),
    ),
    "API-001": tpl(
        "tpl.node.rate_limiting", Action.INSERT_AFTER, "express:before-routes",
        RATE_LIMIT,
        "Bounds how often a single client can call the API, counted per client behind the "
        "platform's proxy.",
        packages=(("express-rate-limit", "^8.0.0"),),
    ),
    "API-003": tpl(
        "tpl.node.error_middleware", Action.INSERT_AFTER, "express:after-routes",
        ERROR_MIDDLEWARE,
        "Returns one consistent error shape and never leaks a stack trace to a caller.",
    ),
    "OBS-001": tpl(
        "tpl.node.health_endpoint", Action.INSERT_AFTER, "express:before-routes",
        'app.get("/health", (req, res) => res.status(200).json({ status: "ok" }));\n',
        "Gives the platform a cheap endpoint to confirm the service is running.",
    ),
    "OBS-002": tpl(
        "tpl.node.structured_logging", Action.INSERT_AFTER, "express:before-routes",
        'app.use(require("pino-http")({ logger: require("pino")() }));\n',
        "Emits structured request logs that a log platform can parse.",
        packages=(("pino", "^10.0.0"), ("pino-http", "^11.0.0")),
    ),
    "OBS-003": tpl(
        "tpl.node.monitoring_hooks", Action.INSERT_AFTER, "express:before-routes",
        METRICS_HOOKS,
        "Exposes process and request metrics for the platform to scrape.",
        packages=(("prom-client", "^15.1.0"),),
    ),
    "OBS-004": tpl(
        "tpl.node.graceful_shutdown", Action.INSERT_AFTER, "express:after-listen",
        GRACEFUL_SHUTDOWN,
        "Drains in flight requests on SIGTERM so a redeploy does not cut live traffic.",
    ),

    # ---- React, files and configuration ----
    "BLD-008": tpl(
        "tpl.react.dockerignore", Action.CREATE_FILE, "", REACT_DOCKERIGNORE,
        "Keeps dependencies, build output and environment files out of the image.",
        path=".dockerignore",
    ),
    "BLD-009": tpl(
        "tpl.react.nginx_conf", Action.CREATE_FILE, "", NGINX_CONF,
        "Serves the built assets with SPA routing, a health path, logging and security headers.",
        path="nginx.conf",
    ),
    "GIT-004": tpl(
        "tpl.react.gitignore", Action.CREATE_FILE, "", REACT_GITIGNORE,
        "Keeps dependencies, build output and environment files out of the repository.",
        path=".gitignore",
    ),
    "GIT-005": tpl(
        "tpl.react.gitignore_node_modules", Action.INSERT_AFTER, "file:end",
        "node_modules/\n",
        "Dependencies are reinstalled from the manifest and must not be committed.",
        path=".gitignore",
    ),
    "GIT-006": tpl(
        "tpl.react.gitignore_dist", Action.INSERT_AFTER, "file:end",
        "dist/\nbuild/\n",
        "Build output is regenerated on every build and must not be committed.",
        path=".gitignore",
    ),
    "SCR-003": tpl(
        "tpl.react.gitignore_env", Action.INSERT_AFTER, "file:end",
        ".env\n.env.production\n!.env.example\n",
        "Environment files carry real credentials and must never be committed.",
        path=".gitignore",
    ),
    "BLD-011": tpl(
        "tpl.react.build_script", Action.INSERT_AFTER, "package:scripts",
        '"build": "vite build",\n',
        "Declares the command that produces the production bundle.",
        path="package.json",
    ),
    "BLD-013": tpl(
        "tpl.react.spa_fallback", Action.REPLACE_BLOCK, "nginx:root-location",
        "location / {\n        try_files $uri $uri/ /index.html;\n    }\n",
        "Falls back to index.html so a client side route resolves on refresh.",
        path="nginx.conf",
    ),
    "SEC-005": tpl(
        "tpl.react.non_root_user", Action.INSERT_AFTER, "docker:before-cmd",
        # nginx's image leaves its cache and pid file to root, so the unprivileged
        # user cannot start it without these. Found by running the whole chain,
        # where every React container ProdPilot repaired crashed on start.
        "RUN chown -R nginx:nginx /var/cache/nginx /var/log/nginx /etc/nginx/conf.d "
        "&& touch /var/run/nginx.pid && chown nginx:nginx /var/run/nginx.pid\n"
        "USER nginx\n",
        "Runs the server as an unprivileged user so a compromise cannot own the container.",
        path="Dockerfile",
    ),
    "OBS-005": tpl(
        "tpl.react.health_path", Action.INSERT_AFTER, "nginx:server",
        'location /health {\n        access_log off;\n'
        "        add_header Content-Type text/plain;\n"
        '        return 200 "ok";\n    }\n',
        "Serves a health path the platform can probe without loading the application bundle.",
        path="nginx.conf",
    ),
    "OBS-006": tpl(
        "tpl.react.access_logging", Action.INSERT_AFTER, "nginx:server",
        "access_log /dev/stdout;\n    error_log /dev/stderr warn;\n",
        "Writes access and error logs to the container log stream where the platform reads them.",
        path="nginx.conf",
    ),
    "SEC-006": tpl(
        "tpl.react.security_headers", Action.INSERT_AFTER, "nginx:server",
        'add_header Content-Security-Policy "default-src \'self\'" always;\n'
        '    add_header X-Content-Type-Options "nosniff" always;\n'
        '    add_header X-Frame-Options "DENY" always;\n'
        '    add_header Referrer-Policy "no-referrer" always;\n',
        "Sets a Content Security Policy and related headers on every served response.",
        path="nginx.conf",
    ),
}


# --------------------------------------------------------------------------
# lookup and rendering
# --------------------------------------------------------------------------


def covers(rule_id: str) -> bool:
    """Whether this module has a template for a rule."""
    return rule_id in TEMPLATES


def get(rule_id: str) -> Template:
    """The template for a rule.

    Raises rather than returning None. A STATIC issue reaching the loop with no
    template is a gap in the dictionary, not a condition to handle quietly.
    """
    found = TEMPLATES.get(rule_id)
    if found is None:
        raise TemplateError(f"no STATIC template for {rule_id}")
    return found


def target(template: Template, where: Finding | None) -> str:
    """The file the fix applies to.

    A template with a fixed path owns it. Otherwise the path comes from the
    audit finding, which already recorded where the rule failed.
    """
    if template.path:
        return template.path
    if where is not None and where.file:
        return where.file
    raise TemplateError(
        f"{template.template_id} has no fixed path and the finding names no file"
    )


def render(issue: RuleResult, root: str | Path | None = None) -> Instruction:
    """Build the fix instruction for one STATIC issue.

    With root, the template is fitted to that project: exact lines, and the
    names the project uses. Without it, the plain template is returned.

    Raises TemplateError when the rule is not STATIC or has no template, so a
    misrouted issue fails loudly rather than producing a wrong fix.
    """
    rule = issue.rule
    if rule.fix_type is not FixType.STATIC:
        raise TemplateError(
            f"{rule.rule_id} is {rule.fix_type.value}, not STATIC, so it does not "
            f"belong to this module"
        )
    template = get(rule.rule_id)
    where = issue.where[0] if issue.where else None
    plain = Instruction(
        rule_id=rule.rule_id,
        action=template.action,
        file_path=target(template, where),
        anchor=template.anchor,
        content=template.content,
        rationale=template.rationale,
        packages=template.packages,
        env=template.env,
    )
    if root is None:
        return plain
    from prodpilot import fitting
    try:
        return fitting.fit(plain, root)
    except fitting.FitError as exc:
        raise TemplateError(str(exc)) from exc


# --------------------------------------------------------------------------
# the integration point dispatch.py wired
# --------------------------------------------------------------------------

# dispatch.py supplies this: send an instruction to the agent over MCP, let verify.py re-run
# the rule checker, and report whether the rule actually passes now. It returns
# the verified answer, never the agent's own claim.
Apply = Callable[[Instruction], bool]


def resolver(apply: Apply, root: str | Path | None = None):
    """Build a resolve step for STATIC issues, shaped for the loop controller.

    Returns a callable matching the controller's resolve(issue, attempt) so 3.5
    can register it without changing loop.py. Kept here rather than in loop.py
    because the controller owns sequencing and must not know how any fix type
    is produced.

    A non-STATIC issue is reported as blocked rather than attempted, since
    another module owns it and retrying would waste the budget.
    """
    from prodpilot.loop import Outcome, Step

    def resolve(issue: RuleResult, attempt: int) -> Step:
        try:
            instruction = render(issue, root)
        except TemplateError as exc:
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


def static_rules() -> tuple[Rule, ...]:
    """Every STATIC rule in the frozen store, for coverage checks."""
    from prodpilot.rules import ALL_RULES

    return tuple(r for r in ALL_RULES if r.fix_type is FixType.STATIC)
