# The whole chain, run on every sample

Every sample project in `tests/samples` taken through the audit, the fix loop, the
gate and the nine deploy stages by version 2.0.0, on 27 December 2026. The samples
are small on purpose, and most are broken on purpose.

| Result | |
| --- | --- |
| Projects | 23: the 22 samples, and one React sample again with an entry page and a lockfile so that it can build |
| Cleared the gate | 11 |
| Completed all nine stages | 7 |
| Fixes undone because they broke another rule | 0 |
| Unhandled failures | 0 |

A refused project is not a failure of the run. A sample that names no entry point, or
cannot build, should be refused, and the reason should say why.

Three samples ran at a time. `amb_two_roots` was run again on its own, because its
image had failed to build with no recognisable cause during the shared run; alone it
built, and stopped on the file the sample does not contain.

## How it is run

```bash
python tests/pipeline.py OUT.json              # every sample
python tests/pipeline.py --markdown OUT.json   # the tables below
```

What is real: the audit, every fix and the check that decides it, the loop with its
limits, the gate with a real build of the project in Docker, and the code of all nine
stages. Each sample is a real Git repository, and the push goes to a real bare
repository on disk. The Docker build stage builds the real image and runs it.

What is scripted: the answers of the Render and GitHub APIs, and the deployed
application that the smoke test asks. These stages show that the chain hands each
one what it needs. Deploys to the real Render service are recorded in the
[1.1.0 verification record](releases/1.1.0-verification.md).

The agent is replaced by `tests/apply.py`, which applies each exact change as
written. It cannot write code of its own, so the delegated rules go to manual review.

## Every sample, every stage

S, P and D are static, parametric and delegated fixes. "n/a" means the stage had
nothing to do, such as a project without a `.env` to seal.

| Sample | Stack | Start | Cycles | Fixed S/P/D | Review | Gate score | Gate | ProdPush |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `amb_two_drivers` | node_express | 23 | 1 | 15/5/0 | 1 | 96 | ready | wired |
| `amb_two_entries` | node_express | 12 | 2 | 13/2/0 | 5 | 75 | refused | stopped at scoring gate |
| `amb_two_lockfiles` | node_express | 16 | 2 | 15/1/0 | 5 | 77 | refused | stopped at scoring gate |
| `amb_two_roots` | node_express | 21 | 1 | 15/5/0 | 0 | 100 | ready | stopped at docker build test |
| `amb_unnamed_secret` | node_express | 12 | 1 | 15/5/0 | 2 | 91 | refused | stopped at scoring gate |
| `ambiguous_fullstack` | unrecognized | 0 | 1 | 0/0/0 | 0 | None | refused | stopped at scoring gate |
| `docker_ok` | node_express | 56 | 1 | 5/3/0 | 0 | 100 | ready | wired |
| `node_express_api` | node_express | 14 | 2 | 16/5/0 | 0 | 100 | ready | wired |
| `node_express_gated` | node_express | 100 | 1 | 0/0/0 | 0 | 100 | ready | wired |
| `node_express_hardened` | node_express | 69 | 1 | 5/3/0 | 0 | 100 | ready | stopped at docker build test |
| `node_express_insecure` | node_express | 13 | 2 | 16/5/0 | 2 | 98 | ready | wired |
| `node_express_ready` | node_express | 67 | 1 | 7/1/0 | 1 | 98 | ready | stopped at docker build test |
| `node_express_secrets` | node_express | 0 | 2 | 5/2/0 | 6 | 50 | refused | stopped at scoring gate |
| `node_express_secure` | node_express | 43 | 1 | 11/4/0 | 0 | 100 | ready | stopped at docker build test |
| `node_express_wildcard` | node_express | 9 | 2 | 16/6/0 | 0 | 100 | ready | wired |
| `react_vite_app` | react_vite | 29 | 1 | 11/3/0 | 1 | 99 | refused | stopped at scoring gate |
| `react_vite_hardened` | react_vite | 43 | 1 | 11/3/0 | 0 | 100 | refused | stopped at scoring gate |
| `react_vite_noroute` | react_vite | 29 | 1 | 11/3/0 | 1 | 99 | refused | stopped at scoring gate |
| `react_vite_ready` | react_vite | 99 | 1 | 0/0/0 | 1 | 99 | refused | stopped at scoring gate |
| `react_vite_ready+entry` | react_vite | 98 | 1 | 0/0/0 | 2 | 98 | ready | wired |
| `react_vite_ts_config` | react_vite | 29 | 1 | 11/3/0 | 0 | 100 | refused | stopped at scoring gate |
| `unrecognized_python_service` | unrecognized | 0 | 1 | 0/0/0 | 0 | None | refused | stopped at scoring gate |
| `vite_without_react` | unrecognized | 0 | 1 | 0/0/0 | 0 | None | refused | stopped at scoring gate |

| Sample | Gate | Pre-flight | Sealing | Build | Push | Deploy | Monitor | Smoke | CI/CD |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `amb_two_drivers` | pass | pass | n/a | pass | pass | pass | pass | pass | pass |
| `amb_two_entries` | FAIL | not reached | not reached | not reached | not reached | not reached | not reached | not reached | not reached |
| `amb_two_lockfiles` | FAIL | not reached | not reached | not reached | not reached | not reached | not reached | not reached | not reached |
| `amb_two_roots` | pass | pass | n/a | FAIL | not reached | not reached | not reached | not reached | not reached |
| `amb_unnamed_secret` | FAIL | not reached | not reached | not reached | not reached | not reached | not reached | not reached | not reached |
| `ambiguous_fullstack` | FAIL | not reached | not reached | not reached | not reached | not reached | not reached | not reached | not reached |
| `docker_ok` | pass | pass | n/a | pass | pass | pass | pass | pass | pass |
| `node_express_api` | pass | pass | n/a | pass | pass | pass | pass | pass | pass |
| `node_express_gated` | pass | pass | n/a | pass | pass | pass | pass | pass | pass |
| `node_express_hardened` | pass | pass | n/a | FAIL | not reached | not reached | not reached | not reached | not reached |
| `node_express_insecure` | pass | pass | n/a | pass | pass | pass | pass | pass | pass |
| `node_express_ready` | pass | pass | n/a | FAIL | not reached | not reached | not reached | not reached | not reached |
| `node_express_secrets` | FAIL | not reached | not reached | not reached | not reached | not reached | not reached | not reached | not reached |
| `node_express_secure` | pass | pass | n/a | FAIL | not reached | not reached | not reached | not reached | not reached |
| `node_express_wildcard` | pass | pass | n/a | pass | pass | pass | pass | pass | pass |
| `react_vite_app` | FAIL | not reached | not reached | not reached | not reached | not reached | not reached | not reached | not reached |
| `react_vite_hardened` | FAIL | not reached | not reached | not reached | not reached | not reached | not reached | not reached | not reached |
| `react_vite_noroute` | FAIL | not reached | not reached | not reached | not reached | not reached | not reached | not reached | not reached |
| `react_vite_ready` | FAIL | not reached | not reached | not reached | not reached | not reached | not reached | not reached | not reached |
| `react_vite_ready+entry` | pass | pass | n/a | pass | pass | pass | pass | pass | pass |
| `react_vite_ts_config` | FAIL | not reached | not reached | not reached | not reached | not reached | not reached | not reached | not reached |
| `unrecognized_python_service` | FAIL | not reached | not reached | not reached | not reached | not reached | not reached | not reached | not reached |
| `vite_without_react` | FAIL | not reached | not reached | not reached | not reached | not reached | not reached | not reached | not reached |

## Each sample

### `amb_two_drivers`

Gate: score 96 meets the threshold of 90 with no critical failures, and the project builds; the model puts its chance of deploying at 79%, which is advisory

Wired: 3 commit(s) pushed to the mirror, 3 Render call(s), 3 secret(s) sealed for GitHub.

Manual review:

- CON-002 (DYNAMIC-PARAMETRIC): src/server.js relies on having one connection of its own, so a pool there would change what it does

### `amb_two_entries`

Gate: score 75 but 1 critical rule(s) still fail: SEC-001

Manual review:

- BLD-004 (DYNAMIC-PARAMETRIC): 3 candidate entry points exist and package.json names none. Candidates: src/server.js, src/app.js, src/index.js
- BLD-001 (DYNAMIC-PARAMETRIC): 3 candidate entry points exist and package.json names none. Candidates: src/server.js, src/app.js, src/index.js
- BLD-006 (DYNAMIC-PARAMETRIC): there is no Dockerfile to split into stages yet
- SEC-001 (STATIC): there is no Dockerfile to set a user in
- API-002 (DYNAMIC-PARAMETRIC): the application mounts no paths to version

### `amb_two_lockfiles`

Gate: score 77 but 1 critical rule(s) still fail: SEC-001

Manual review:

- BLD-001 (DYNAMIC-PARAMETRIC): 2 lockfiles are present, so the package manager is unclear. Candidates: package-lock.json, yarn.lock
- BLD-006 (DYNAMIC-PARAMETRIC): there is no Dockerfile to split into stages yet
- SEC-001 (STATIC): there is no Dockerfile to set a user in
- BLD-003 (DYNAMIC-PARAMETRIC): 2 lockfiles are present, so the package manager is unclear. Candidates: package-lock.json, yarn.lock
- API-002 (DYNAMIC-PARAMETRIC): the application mounts no paths to version

### `amb_two_roots`

Gate: score 100 meets the threshold of 90 with no critical failures, and the project builds; the model puts its chance of deploying at 84%, which is advisory

Stopped at docker build test: amb_two_roots: image built, container not healthy: the container exited on start with code 1: Error: Cannot find module './routes/orders'

### `amb_unnamed_secret`

Gate: score 91 but 1 critical rule(s) still fail: SCR-002

Manual review:

- SCR-002 (DYNAMIC-PARAMETRIC): the value is not bound to a named identifier, so no environment variable name can be derived from it
- GIT-003 (DYNAMIC-DELEGATED): unresolved after 3 attempt(s): the rule still fails after the agent's change

### `ambiguous_fullstack`

Gate: ambiguous project, express and react with vite are both declared. Split the frontend and backend into separate project roots so each can be matched to its own blueprint

### `docker_ok`

Gate: score 100 meets the threshold of 90 with no critical failures, and the project builds; the model puts its chance of deploying at 67%, which is advisory

Wired: 3 commit(s) pushed to the mirror, 3 Render call(s), 3 secret(s) sealed for GitHub.

### `node_express_api`

Gate: score 100 meets the threshold of 90 with no critical failures, and the project builds; the model puts its chance of deploying at 84%, which is advisory

Wired: 3 commit(s) pushed to the mirror, 3 Render call(s), 3 secret(s) sealed for GitHub.

### `node_express_gated`

Gate: score 100 meets the threshold of 90 with no critical failures, and the project builds; the model puts its chance of deploying at 84%, which is advisory

Wired: 2 commit(s) pushed to the mirror, 3 Render call(s), 3 secret(s) sealed for GitHub.

### `node_express_hardened`

Gate: score 100 meets the threshold of 90 with no critical failures, and the project builds; the model puts its chance of deploying at 74%, which is advisory

Stopped at docker build test: node_express_hardened: image built, container not healthy: the container exited on start with code 1: Error: Cannot find module '../controllers/orderController'

### `node_express_insecure`

Gate: score 98 meets the threshold of 90 with no critical failures, and the project builds; the model puts its chance of deploying at 82%, which is advisory

Wired: 3 commit(s) pushed to the mirror, 3 Render call(s), 3 secret(s) sealed for GitHub.

Manual review:

- STR-001 (DYNAMIC-DELEGATED): unresolved after 3 attempt(s): the rule still fails after the agent's change
- STR-002 (DYNAMIC-DELEGATED): unresolved after 3 attempt(s): the rule still fails after the agent's change

### `node_express_ready`

Gate: score 98 meets the threshold of 90 with no critical failures, and the project builds; the model puts its chance of deploying at 84%, which is advisory

Stopped at docker build test: node_express_ready: build failed, missing dependency: npm error The `npm ci` command can only install with an existing package-lock.json or

Manual review:

- API-002 (DYNAMIC-PARAMETRIC): the application mounts no paths to version

### `node_express_secrets`

Gate: score 50 but 2 critical rule(s) still fail: SCR-002, SEC-001

Manual review:

- SCR-002 (DYNAMIC-PARAMETRIC): the value is not bound to a named identifier, so no environment variable name can be derived from it
- BLD-004 (DYNAMIC-PARAMETRIC): no entry point is declared and none of the conventional names exist
- BLD-001 (DYNAMIC-PARAMETRIC): no entry point is declared and none of the conventional names exist
- BLD-006 (DYNAMIC-PARAMETRIC): there is no Dockerfile to split into stages yet
- SEC-001 (STATIC): there is no Dockerfile to set a user in
- GIT-003 (DYNAMIC-DELEGATED): unresolved after 3 attempt(s): the rule still fails after the agent's change

### `node_express_secure`

Gate: score 100 meets the threshold of 90 with no critical failures, and the project builds; the model puts its chance of deploying at 82%, which is advisory

Stopped at docker build test: node_express_secure: image built, container not healthy: the container exited on start with code 1: Error: Cannot find module '../models/User'

### `node_express_wildcard`

Gate: score 100 meets the threshold of 90 with no critical failures, and the project builds; the model puts its chance of deploying at 84%, which is advisory

Wired: 3 commit(s) pushed to the mirror, 3 Render call(s), 3 secret(s) sealed for GitHub.

### `react_vite_app`

Gate: score 99 meets the threshold of 90 with no critical failures, but the project does not build: error during build:

Manual review:

- STR-003 (DYNAMIC-DELEGATED): unresolved after 3 attempt(s): the rule still fails after the agent's change

### `react_vite_hardened`

Gate: score 100 meets the threshold of 90 with no critical failures, but the project does not build: error during build:

### `react_vite_noroute`

Gate: score 99 meets the threshold of 90 with no critical failures, but the project does not build: error during build:

Manual review:

- STR-004 (DYNAMIC-DELEGATED): unresolved after 3 attempt(s): the rule still fails after the agent's change

### `react_vite_ready`

Gate: score 99 meets the threshold of 90 with no critical failures, but the project does not build: error during build:

Manual review:

- STR-003 (DYNAMIC-DELEGATED): unresolved after 3 attempt(s): the rule still fails after the agent's change

### `react_vite_ready+entry`

Gate: score 98 meets the threshold of 90 with no critical failures, and the project builds; the model puts its chance of deploying at 83%, which is advisory

Wired: 2 commit(s) pushed to the mirror, 3 Render call(s), 3 secret(s) sealed for GitHub.

Manual review:

- STR-003 (DYNAMIC-DELEGATED): unresolved after 3 attempt(s): the rule still fails after the agent's change
- GIT-007 (DYNAMIC-DELEGATED): unresolved after 3 attempt(s): the rule still fails after the agent's change

### `react_vite_ts_config`

Gate: score 100 meets the threshold of 90 with no critical failures, but the project does not build: Enable error reporting in type-checked JavaScript files.

### `unrecognized_python_service`

Gate: no package.json found at the project root

### `vite_without_react`

Gate: vite is present but react is not. Only React with Vite is supported in v1
