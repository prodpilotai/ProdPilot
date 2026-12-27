# ProdPilot

**Takes a web app you built with an AI coding assistant from "it works on my machine" to a live, verified deployment, without leaving your IDE.**

[![Tests](https://github.com/prodpilotai/ProdPilot/actions/workflows/tests.yml/badge.svg)](https://github.com/prodpilotai/ProdPilot/actions/workflows/tests.yml)
[![Python 3.11 to 3.14](https://img.shields.io/badge/python-3.11%20to%203.14-blue)](https://github.com/prodpilotai/ProdPilot/blob/main/pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/prodpilotai/ProdPilot/blob/main/LICENSE)
[![Version 2.0.0](https://img.shields.io/badge/version-2.0.0-brightgreen)](https://github.com/prodpilotai/ProdPilot/blob/main/CHANGELOG.md)

AI coding assistants make it quick to build a Node.js API or a React app that
runs on your laptop. Getting it to run in production is where it breaks:
credentials hardcoded in the source, no security headers, no container setup,
no health check, and a deploy that fails with an error you have never seen.

ProdPilot finds those gaps, has your IDE's own coding agent fix them one at a
time, checks every fix itself, and deploys the project to Render with a CI/CD
pipeline once it is ready. It works as a Model Context Protocol (MCP) server: a
small program on your machine that the agent in VS Code with GitHub Copilot,
Cursor or Devin can call as a set of tools. ProdPilot calls no AI service
itself.

It is for developers building **Node.js with Express** APIs or **React with
Vite** apps who want them deployed properly, not just deployed.

## Features

- **A production audit of 50 rules** across security, secrets, environment,
  build, connectivity, API, structure, observability and git hygiene, scored
  from 0 to 100.
- **Fixes fitted to your project.** ProdPilot reads your source first: the name of
  your app, its module format and the order of its middleware. A fix your project
  cannot take is refused with the reason.
- **Your agent applies, ProdPilot verifies.** The agent reports a fix; ProdPilot
  re-runs that rule's own check on your files and decides. A fix that breaks
  another rule is undone.
- **A check that the project still behaves.** `prodpilot verify --behaviour` runs
  the project as it was and as it is, and compares what it does.
- **Predictable changes.** 44 of the 50 rules come with an exact change for the
  agent to apply; only 6 ask it to write code, inside limits ProdPilot sets.
- **A gate before every deployment.** A score of at least 90, no critical
  failures and a build that succeeds. An estimate from a model trained on 684 real
  Render deployments is shown beside the decision and does not make it.
- **Deployment in one call.** Nine stages, from a local Docker build to a live,
  smoke tested Render service with a GitHub Actions pipeline. It stops at the
  first stage that fails and tells you why.
- **Your credentials stay yours.** They live in a file only your account can
  read, never in the project, and repository secrets are encrypted before they
  leave your machine.
- **Works in the IDE you already use.** One command connects VS Code, Cursor or
  Devin, formerly Windsurf.

## Quick start

You need Python 3.11 to 3.14, Node.js 20 or later, Docker running, git, a
GitHub token and a Render API key.

```bash
pipx install prodpilot          # 1. install
prodpilot setup                 # 2. store your GitHub token and Render API key
prodpilot connect vscode        # 3. connect your IDE: vscode, cursor, or devin --project PATH
```

To pin the version, ask for `prodpilot==2.0.0`.

Then check that everything ProdPilot needs is in place:

```bash
prodpilot doctor
```

```text
ProdPilot doctor

Config file: ~/.prodpilot/config.toml
  found
  github_token: stored
  render_api_key: stored
  permissions: access is limited to the current user

Tools ProdPilot runs:
  git: git version 2.54.0.windows.1
  Node.js: v26.3.0
  Docker: daemon 29.7.2

All checks passed.
```

In VS Code, run **MCP: List Servers** and start `prodpilot`. Open your project
and ask the agent:

> Use ProdPilot to audit this project and fix what it reports, one rule at a time.

## Installation

| Method | Command |
| --- | --- |
| pipx, recommended | `pipx install prodpilot` |
| uv | `uv tool install prodpilot` |
| pip | `pip install prodpilot` |
| From source | `git clone https://github.com/prodpilotai/ProdPilot && cd ProdPilot && pip install .` |

`pip install prodpilot` works and is the shortest route. pipx and uv are
recommended because ProdPilot is a command line tool: they keep it and its
dependencies in their own environment, so it cannot clash with the packages of
whatever project you are working on. That matters here because ProdPilot pins
scikit-learn to the version that saved the model it ships, which only that
version is guaranteed to read.

Check the install with `prodpilot --help`, which lists every command.

| Requirement | Why |
| --- | --- |
| Python 3.11, 3.12, 3.13 or 3.14 | ProdPilot itself |
| Node.js 20 or later | The audit parses your JavaScript with Node |
| Docker, running | The gate and the deploy build your project in a container first |
| git, and a GitHub repository set as the project's `origin` | Deploys push the files ProdPilot generated |
| A GitHub token | A classic token with the `repo` and `workflow` scopes, or a fine grained one with read and write access to contents, secrets and workflows |
| A Render account and API key | Render is where the project is deployed |

ProdPilot is developed on Windows 11, and its test workflow runs the suite on
Linux, macOS and Windows for Python 3.11 to 3.14. The same workflow installs
the built wheel outside the repository on all three systems and loads the
shipped model, which is what `pip install prodpilot` gives you.

## Usage

### Audit and fix

> Use ProdPilot to audit this project and fix what it reports, one rule at a
> time, reporting each fix with prodpilot_fix_applied.

The agent asks ProdPilot for the exact change each failing rule needs, applies
it, and reports back. ProdPilot re-runs the rule's check and answers
`resolved`, `unresolved` or `blocked`, whatever the agent claimed. On one of
the deliberately broken sample projects in this repository, the first audit
scores 13 out of 100 with 6 critical failures; after the fix loop it scores 98
with none.

To see that the project still does what it did, compare it with the version you
started from:

```bash
prodpilot verify --behaviour --baseline main
```

It installs and starts both versions of an Express project in containers, sends
both the same GET requests and compares the answers. For a React project it
compares the build.

### Deploy

Commit your changes, then:

> Deploy this project with prodpilot_deploy.

The deploy creates a real Render service on the free plan and pushes to your
GitHub repository, so the agent is told to confirm with you first. You get a
live URL and a GitHub Actions workflow that redeploys on every push and checks
the service afterwards. A small Express API that the fix loop took from 69 to
100 went live on Render this way, all nine stages passing, in 82 seconds.

Deploying again goes to the same service. If the new deploy then fails its
smoke test, ProdPilot rolls the service back to the previous version and says
so; `--no-rollback` turns that off. See [docs/rollback.md](https://github.com/prodpilotai/ProdPilot/blob/main/docs/rollback.md).

### When something is refused

ProdPilot always says which condition failed. These are real messages:

```text
score 89 but 1 critical rule(s) still fail: SEC-003
score 99 meets the threshold of 90 with no critical failures, but the project does not build: npm error Missing script: "build"
build failed, missing dependency: npm error The `npm ci` command can only install with an existing package-lock.json or
```

### In CI

The ProdPilot GitHub Action audits the project on every push and pull request,
uploads the findings to code scanning, writes a report to the job summary, and
fails the job when the project is not ready:

```yaml
permissions:
  contents: read
  security-events: write

jobs:
  prodpilot:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
      - uses: prodpilotai/ProdPilot@v2
        with:
          fail-on: p0
          min-score: "70"
```

Outside GitHub, `prodpilot audit --ci` exits 0 when the project passes, 1 when
it does not and 2 for a tool or usage error. See
[docs/github-action.md](https://github.com/prodpilotai/ProdPilot/blob/main/docs/github-action.md) for every input, flag and exit
code.

## Tools and commands

The five tools your IDE's agent sees:

| Tool | What it does |
| --- | --- |
| `prodpilot_ping` | Confirms the server is running |
| `prodpilot_detect_stack` | Identifies the project's stack and returns what a production-ready version must contain |
| `prodpilot_fix_instruction` | Returns the exact change, or the limits for the change, that fixes one failing rule |
| `prodpilot_fix_applied` | Takes the agent's report of a fix and answers from the rule's own check |
| `prodpilot_deploy` | Runs the nine deploy stages; creates a real Render service and pushes to GitHub |

The commands you run:

| Command | What it does |
| --- | --- |
| `prodpilot setup` | Stores the GitHub token and Render API key in `~/.prodpilot/config.toml`, readable only by you |
| `prodpilot doctor [--project PATH]` | Checks the credentials, git, Node.js and Docker; with `--project`, that the project's state file is kept out of git |
| `prodpilot connect vscode\|cursor\|devin [--project PATH]` | Adds ProdPilot to that IDE's configuration; `--project` is for Devin, which is set up per project |
| `prodpilot serve` | Starts the MCP server over stdio; your IDE runs this for you |
| `prodpilot audit [PROJECT] [--ci] [--min-score N] [--fail-on p0\|p1\|none] [--baseline REF]` | Audits read-only and exits 0, 1 or 2 for CI |
| `prodpilot report --format sarif\|md\|html --out PATH [PROJECT]` | Writes a SARIF, Markdown or HTML report of the audit |
| `prodpilot verify --behaviour [PROJECT] [--baseline REF]` | Runs the project as it was and as it is, compares what it does, and exits 0, 1 or 2 |
| `prodpilot fix --dry-run [PROJECT] [--rule ID]` | Shows the fix loop's changes as diffs, in loop order, and writes nothing |
| `prodpilot deploy [PROJECT] [--no-rollback]` | Runs the nine deploy stages, as `prodpilot_deploy` does |

## How it works

```mermaid
flowchart LR
    A[Your project] --> B[Audit: 50 rules, score 0 to 100]
    B --> C[Fix loop: your agent applies, ProdPilot verifies]
    C --> B
    C --> D{Gate: score 90 or more, no critical failure, builds}
    D -- refused --> C
    D -- cleared --> E[Deploy: 9 stages]
    E --> F[Live on Render, with CI/CD]
```

Each rule has its own check, and a fix only counts when that check passes on
the files on disk. Each rule gets three attempts, and the loop runs up to five
times while the gate stays shut. The deploy stages are pre-flight checks,
environment sealing, a local Docker build and run, a push of the generated
files, the Render deployment, deploy monitoring, a smoke test of the live
service, and CI/CD wiring. The design, the model and the data behind it are in
[docs/architecture.md](https://github.com/prodpilotai/ProdPilot/blob/main/docs/architecture.md).

## Privacy and security

- ProdPilot talks only to GitHub, Render, and, while building your project,
  Docker Hub and the npm registry. It sends no telemetry.
- Your GitHub token and Render API key are stored outside every project, in a
  file restricted to your account.
- Secrets go to the test container at run time, never into the image, and to
  GitHub encrypted with your repository's public key.

Report a vulnerability privately as described in [SECURITY.md](https://github.com/prodpilotai/ProdPilot/blob/main/SECURITY.md).

## Limitations

- Two stacks only: Node.js with Express, and React with Vite.
- One deployment target: Render, on its free plan.
- A fix can satisfy its rule and still change what a project does. That was 2.4%
  of the projects in the test described under [What's new](#whats-new-in-20), so
  review the changes and run `prodpilot verify --behaviour`.
- A project whose code requires a file it does not contain can pass the audit;
  the Docker build during the deploy catches it and names the missing module.
- Render's own automatic deploy stays on, so a push can start a second deploy
  beside the workflow's; the workflow waits for the newer one.
- Rolling back needs Render to still hold the earlier build, which it keeps for
  a limited number of recent deploys.
- A project held to a Node release that is no longer supported gets no generated
  image or workflow until its owner names a newer one; see
  [docs/node-versions.md](https://github.com/prodpilotai/ProdPilot/blob/main/docs/node-versions.md).
- Version 2.0 was tested in VS Code and Cursor. Devin was last tested with 1.1;
  see [docs/compatibility.md](https://github.com/prodpilotai/ProdPilot/blob/main/docs/compatibility.md).

## What's new in 2.0

Version 1.1 satisfied its own checks and could still break a working project. We
measured that on 500 public repositories, half of them kept aside while ProdPilot
was improved. In that half, 1.1 left 29 of 247 projects (11.7%) with something
that no longer worked. Version 2.0 leaves 6 of 248 (2.4%).

- Every fix is fitted to the project's parsed source, or refused with the reason.
- The gate asks that the project builds. The model's estimate is advisory.
- `prodpilot verify --behaviour` compares the project before and after.
- Existing Dockerfiles, nginx settings, start scripts and API addresses are kept
  and edited, not replaced.
- The lockfile is kept in step when a fix adds a package.
- An edit outside the files a fix may change is reported.

Upgrading from 1.x keeps your settings and your editor connection. The score of a
project can change, because some rules now see layouts they used to miss. The full
list is in [CHANGELOG.md](https://github.com/prodpilotai/ProdPilot/blob/main/CHANGELOG.md).

## Documentation

- [Quick start and troubleshooting](https://github.com/prodpilotai/ProdPilot/blob/main/docs/quickstart.md)
- [Architecture: the audit, the fix loop, the gate, the model and the data](https://github.com/prodpilotai/ProdPilot/blob/main/docs/architecture.md)
- [IDE compatibility, observed in each client](https://github.com/prodpilotai/ProdPilot/blob/main/docs/compatibility.md)
- [The whole chain run on every sample project](https://github.com/prodpilotai/ProdPilot/blob/main/docs/pipeline.md)
- [What was measured, and the results](https://github.com/prodpilotai/ProdPilot/blob/main/docs/metrics.md)
- [The deployability model's evaluation](https://github.com/prodpilotai/ProdPilot/blob/main/docs/evaluation.md)
- [What 2.x keeps stable](https://github.com/prodpilotai/ProdPilot/blob/main/docs/stability.md)
- [ProdPilot in CI: the GitHub Action, audit and report](https://github.com/prodpilotai/ProdPilot/blob/main/docs/github-action.md)
- [Previewing fixes with --dry-run](https://github.com/prodpilotai/ProdPilot/blob/main/docs/dry-run.md)
- [Redeploys and rollback](https://github.com/prodpilotai/ProdPilot/blob/main/docs/rollback.md)
- [Node.js versions](https://github.com/prodpilotai/ProdPilot/blob/main/docs/node-versions.md)
- [2.0.0 verification record](https://github.com/prodpilotai/ProdPilot/blob/main/docs/releases/2.0.0-verification.md)

## Contributing

```bash
git clone https://github.com/prodpilotai/ProdPilot
cd ProdPilot
python -m venv .venv
.venv/bin/pip install -e . --group dev     # on Windows: .venv\Scripts\pip; needs pip 25.1 or later
.venv/bin/python -m pytest
```

The tests reach no live service: Render and GitHub are scripted. Tests that
build real Docker images are skipped when no Docker daemon is running. Please
open an issue before a large change, and run the suite before sending a pull
request.

Questions and bug reports go to
[GitHub issues](https://github.com/prodpilotai/ProdPilot/issues).

## License

MIT, see [LICENSE](https://github.com/prodpilotai/ProdPilot/blob/main/LICENSE). Bundled third-party code is listed in
[THIRD_PARTY_NOTICES.md](https://github.com/prodpilotai/ProdPilot/blob/main/THIRD_PARTY_NOTICES.md).

## Credits

ProdPilot is built and maintained by Muhammad Sudais Khalid, Muhammad Farooq Khan
and Muhammad Talha Khan. Thanks to Rehan Naveed Abbasi, Muhammad Tahir,
Rana Fayyaz Ahmad and Muhammad Junaid Asif for their guidance.
