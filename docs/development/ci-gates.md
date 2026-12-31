---
description: "What must pass before a pull request can merge, and how to reproduce each CI check on your own machine."
---

# CI Gates

What has to pass before a PR can merge, and how to reproduce each check on your
machine. Sources of truth: `.github/workflows/ci.yml`, `.github/workflows/_build.yaml`,
`.github/workflows/docs-schemas.yml`, and `lefthook.yml`.

## The one required check

**`CI OK`** (job `ci-ok`) is the *only* job marked required in branch protection.
It aggregates the results of `init`, `changes`, `build`, `helm-changes`,
`helm-lint`, `ruff-check`, `eslint-scripts`, `gitleaks`, `shell-contract`, and
`sanitize`, and fails if any of them failed or was cancelled. Jobs that were
correctly **skipped** do not fail it — which is the whole point: a docs-only PR
skips the 90-minute three-platform build and still merges.

`sanitize` builds the engine, its C++ test programs and the C++ nodes with ASan
and UBSan (`.github/workflows/_sanitize.yaml`) and runs `server:test` and
`nodes:test` on them. It runs on every PR that changes C++ code (`cpp` below), on
the weekly schedule and on manual runs. It never runs on push, and in the merge
queue it is skipped (`changes` runs on PRs only), so there it does not hold
`CI OK`.

- It fails on any sanitizer report except the exact entries of the known list
  `KNOWN_THIRD_PARTY` in `scripts/ci/sanitizer-report.mjs`. The list is empty
  today, so every report fails, also one that stops inside a toolchain library.
  An entry names a report's header and the function and library of the first
  frame outside the sanitizer runtime in its freeing and allocating stacks, with
  a reason and a link; the job summary lists the groups an entry matched in a
  "Known third-party" section, and a note names an entry that matched nothing.
- Processes write their reports without symbolization (`symbolize=0`): a test
  server kills a task 5 s after it asks it to stop, and a report written while
  the task stops would be cut short by the seconds that in-process symbolizing
  takes. After the tests, `scripts/ci/sanitizer-symbolize.mjs` adds function,
  file and line to every report.
- Before the build, a canary program with two planted errors
  (`scripts/ci/sanitizer-canary.cpp`) must be reported and symbolized, so a run
  whose sanitizer runtime, options, symbolize script or report script cannot
  report an error fails. The canary does not cover engine task processes.
- Its vcpkg binary cache is read-only: a PR that changes ports builds those
  dependencies from source in this job. `sanitize` starts in parallel with
  `build`, so on such a PR it may reach its 120-minute limit; re-run it after
  Build has finished.
- Each PR is checked on its own. The weekly schedule also runs the job on
  `develop`, but it is best effort: GitHub may skip a scheduled run, and a red
  scheduled run notifies only the last editor of the cron line.

Local commands: [Sanitizer build](builder/reference.md#sanitizer-build-sanitize).

One job is deliberately **outside** `ci-ok` and cannot block a merge:

- `container-scan` — runs on push/schedule only, never on PRs. Adding it to the
  required list would block every merge, since it is always skipped on a PR.

The doc-schema and docs-site-build checks are not in `ci.yml` at all: they live
in `.github/workflows/docs-schemas.yml`, which triggers on PRs into `develop`
(and pushes to it) that touch doc-related paths — `docs/**`, `docs/docusaurus/**`,
node READMEs and `services*.json`, the validators, and the lockfile.

The **Changelog entry** check is a workflow of its own too
(`.github/workflows/changelog.yml`): it is red when a pull request into
`develop` changes the product and adds no file to `changelog.d/`
([rules](../../changelog.d/README.md)). It is not a required check.

CodeQL is GitHub's "Default setup" (repo Settings → Code security), not a job in
this workflow; findings land in the Security tab.

---

## What decides which jobs run

The `changes` job (`dorny/paths-filter`) computes these booleans:

| Filter | Paths |
| --- | --- |
| `code` | every file a suite of `builder test` reads, but the docs and `deploy/`: `packages/**`, `nodes/**`, `apps/**`, `scripts/**`, `builder`, `builder.cmd`, `.github/workflows/**`, `package.json`, `docker/**`, `testdata/**`, `tests/**`, `examples/**`, `pipelines/**`, `tools/contract_checks/**`, `patches/**`, `pyproject.toml`, `pnpm-lock.yaml`, `pnpm-workspace.yaml`, `tsconfig*.json`, `eslint.config.mjs`, `.gitattributes`, `.gitignore`, `.env.template`, `.config` |
| `container` | `docker/**`, `nodes/scripts/tasks.js`, `nodes/scripts/container-checks.js`, the `requirement*.txt` and `overrides.txt` files under `nodes/` and `packages/ai/`, `packages/rocketlib/lib/depends.py`, `packages/server/scripts/tasks.js`, `.github/workflows/_build.yaml`, the task launchers `packages/ai/src/ai/modules/task/launcher/**` |
| `cpp` | `packages/server/**`, the C/C++ sources and `CMakeLists.txt` files under `nodes/`, `packages/vcpkg/**`, the C++ build scripts (`scripts/build.js`, `scripts/compiler.js`, `scripts/compiler-unix.js`, `scripts/compiler-unix.sh`, `scripts/lib/cmake.js`, `scripts/lib/toolchain.js`, `nodes/scripts/node-build.js`, `nodes/scripts/tasks.js`), `packages/ai/src/ai/modules/task/task_engine.py`, `.github/workflows/_sanitize.yaml`, `scripts/ci/**` |

`code == false` skips `build` (a `build-skip` job reports success under the same
check names so branch protection stays satisfied) and skips `shell-contract`.
`container == true` adds the node image test to the Linux build (outside pull
requests it always runs; with `CI_TEST_SCOPE` set to `on`, the pick below
decides it instead). `cpp == true` runs `sanitize` on a PR.

`helm-changes` is a separate filter on `deploy/helm/**` gating `helm-lint`.

### Which test suites a pull request runs

Every event but a pull request runs every suite (`./builder test`). For a pull
request, the `changes` job chooses them, as the repository variable
`CI_TEST_SCOPE` says:

- **unset, or anything but `on` (shadow)**: every suite, or only
  `shell:test shared:test rocket-ui:test client-typescript:test` when every
  changed file is under `packages/shell/`, `packages/client-typescript/`,
  `apps/` or `changelog.d/`. The job also runs the pick below, and its summary
  shows what the pick would run, to compare.
- **`on`**: the pick below. A pick that fails or takes over 10 minutes, a base
  branch that has no pick, or outputs the job cannot read start the build, even
  of a pull request with no code, and run every suite and `container:test`.

The pick, `scripts/ci/select-tests.mjs`, reads the changed files through
`scripts/ci/test-scope.json`. The map gives every tracked path an area; an area
names the suites that read it and the areas above it (`usedBy`), and a changed
file runs its area's suites and those of every area above. A change to the
engine or to the `ai` module runs the engine, ai, node and client suites and
`rocket-ui:test` (the engine's tests import `ai`; rocket-ui's staging test runs
the ai store handler in the engine), and one to a node that node's tests
(`nodes:test --nodes=<node>`), the tests of the nodes that import it, whose
tests use it or whose test groups (`chain`, `controls`) put it in their
pipeline, and the suites whose tests run it. Whatever its area, a file a
suite's tests read runs that suite too: a test that names a file or folder by
its path (from the checkout's top or from the test's own folder, a glob
included) or imports a module the map's `reads.modules` lists. A node test that
reads it runs with its node; a helper of the node tests that is no test itself
(`conftest.py`, a module they import) runs every node. The ai tests check every
node's services files and Python, so every node change runs `ai:test` as well.
Every suite runs for a build or CI file, a test requirement file (the suites
share one engine environment), a file in no area, the label `ci:full`, and a
pull request into `main`, `stage` or `release/*`.
`container:test` runs when a file of the node image changed (the map's
`container` list, the same files as the `container` filter above; a test of the
script keeps the two equal), or with `ci:full`.

The script and its map are taken from the base branch (`HEAD^1` of the merge
commit), so a pull request that changes them cannot narrow its own run; the
pull request's own copy never runs in that job. A base branch without them has
no pick. The
labels are read when the job runs: to run every suite, add `ci:full`, then
**Re-run all jobs** (a re-run keeps the event it started from, with the labels
it had then). With `CI_TEST_SCOPE=on`, `ci:full` or a file in no area also
starts the build of a pull request in which the `code` filter finds no code
(docs only, say). A pull request into a feature branch still needs `ci:test` to
run tests at all.

```bash
node scripts/ci/select-tests.mjs --base origin/develop   # what your branch would run, and why
node scripts/ci/select-tests.mjs --check-map             # tracked files in no area (they run every suite)
```

`eslint-scripts` runs the script's tests. They fail when a tracked file is in
no area of the map (a new top-level file or folder, a new package under
`packages/`, `apps/` or `tools/`), when a file a suite reads is not in the
`code` filter, and when the map's `suites` are not the suites `builder test`
runs. For a new `<module>:test`, add it to `suites` and to the area of the
module's folder; a module inside another one's folder needs an area of its own,
above the other's (the first area that matches a file takes it).

A file in the docs or under `deploy/` builds nothing on a pull request that
changes nothing else, though some tests read them (the ai tests check the
pipelines written in the docs); those tests run on the push to `develop`.

---

## The gates, and how to run each locally

### Ruff — `ruff-check` (blocking, always runs)

```bash
ruff check
ruff format --check
```

Runs on every PR with no path gating. It mirrors the local lefthook hook so a
contributor who commits with `--no-verify` is still caught.

### Docs export drift — `./builder docs:check` (doc-path PRs and post-merge)

```bash
node scripts/build.js docs:check      # or ./builder docs:check
```

Runs in the `Docs site build` job of `docs-schemas.yml` (PRs into `develop`
touching doc paths) and again in `docs.yml` after merge. It fails when a generated copy
under `packages/` has drifted from its source under `docs/`. Fix with
`./builder docs:export`; never hand-edit the destination. See
[The Docs Pipeline](docs-pipeline.md).

### Docs site build — `Docs site build` in `docs-schemas.yml` (blocking, doc-path PRs)

```bash
node scripts/build.js docs:test       # the gather/export helpers themselves
node scripts/build.js docs:build      # stage + compile the site
```

Runs on PRs into `develop` (and pushes to it) that touch doc-related paths.
Catches what only a full build can: broken internal links, a file under
`docs/public/` that no mount covers, and a spine id with no backing page (which
would otherwise publish a live "coming soon" URL). Without this gate those
failures surface after merge, in `docs.yml` on `develop`.

### gitleaks (blocking, always runs)

```bash
gitleaks detect --config .gitleaks.toml --verbose --redact --log-opts="<base-sha>..HEAD"
```

CI installs the binary directly rather than using the upstream action, which
requires a paid licence for org-owned repos. Mirrors the local pre-commit hook.

### Build and tests — `build` (blocking, code PRs only)

```bash
./builder build          # add --autoinstall on a fresh machine
./builder test --sequential
```

`_build.yaml` runs a three-platform matrix (Ubuntu 22.04, Windows Server 2022,
macOS ARM64), each doing `./builder build`, then `./builder engine:test` when
it compiled the engine (the three C++ test programs compile in one build, and `aptest`,
`engtest`, `nodetest` and the Java suites of the engine's jars and the parse node's jar
run before the engine's bundle is uploaded for the engine cache),
then `./builder test --verbose`, or on a pull request the suites the `changes` job chose ([Which test suites a pull request runs](#which-test-suites-a-pull-request-runs)) (plus `--sequential` when the repo variable `CI_TEST_SEQUENTIAL` is `true`), with a 150-minute timeout (360 on Ubuntu, which also runs `container:test` and the live database tests). The test step boots a local engine on `:5565` and
connects a test client, so both sides need a matching `ROCKETRIDE_APIKEY` — CI
uses the literal `MYAPIKEY`, the same placeholder as `.env.template`. Ubuntu also
starts moto (S3), Azurite, and Postgres (pgvector on `:55432`, Apache AGE 1.5.0 on
`:55433` and 1.6.0 on `:55434`) for the storage tests and the live database node
tests (`nodes/test/test_*_live.py`), then runs the graph suite once more against
AGE 1.6.0.

Ubuntu also runs `./builder container:test` — the node image probes, then the
node tests with every task in a container (`--runtime=docker`) — on a PR only
when the image's inputs or the task launchers changed (the `container` path
filter in `ci.yml`), or with the `ci:full` label once `CI_TEST_SCOPE` is `on`,
and on every other trigger. CI has no Kubernetes cluster,
so `nodes:test --runtime=k8s` runs only on your machine: see
[Testing the task runtimes](engine/task-runtimes.md).

Per-module equivalents when you only touched one area:

```bash
./builder nodes:test            # node tests
./builder nodes:test-contracts  # contract tests only
./builder client-python:test
./builder client-typescript:test
./builder client-mcp:test
./builder ai:test
./builder server:test
```

### The long tests (no CI job runs them, for now)

The test step above runs `./builder test`, which leaves out the long-running
tests: the cases marked `full` (and, in the ai suite, `slow`), the node
tests in `test_*_full` files, and Rocket UI's `*.full.test.*` files. Each
module has a task that runs them and then its ordinary suite:

```bash
./builder ai:test-full
./builder nodes:test-full
./builder client-python:test-full
./builder client-typescript:test-full
./builder rocket-ui:test-full
```

No CI job in this repository runs them, for now: not a pull request run, not a
push run, not the prerelease that follows a merge to `develop`, and not a
scheduled run. A green build says nothing about these tests, and a failure in
one of them stays unseen until someone runs it. They are run by hand, with the
builder, on your own machine: run the one for the area you changed before you
merge a change to what it covers (outbound proxy and CA settings, the OSS
default grant, task crashes, engine statuses, frame injection, and the timing
bounds are all among the ai cases marked `full`). The doors' tests are the one
exception to the area rule: they live in the ai package
(`packages/ai/tests/ai/doors`), but `ai:test-full` leaves them out and
`nodes:test-full` runs them, because the door nodes are what use the doors. To
run only them, use `./builder ai:run-pytest-doors` (see
[What `test` and `test-full` run](nodes/testing.md#what-test-and-test-full-run)).
That step builds nothing: build the engine and the nodes first with
`./builder ai:build nodes:build`, the builds `ai:test` runs before its tests.

For scale, measured on 2026-12-16 while a step ran them in every build: the ai
cases marked `full` are 359 cases in 49 files and took 12 minutes on the
Windows runner, 13 on Ubuntu and 17 on macOS. The other three tasks have never
run in CI and have no measured time.

### Shell API contract — `shell-contract` (blocking, code PRs only)

```bash
node scripts/build.js shell:check
node scripts/build.js shell:regen-derived && git diff --exit-code -- \
  packages/shell/src/contract-check.generated.ts \
  packages/shell/contract/index.ts packages/shell/contract/latest.ts \
  packages/shell/src/apiver.ts
```

`shell:check` fails on a removed or broken frozen export (via per-version tsc
floors), on an added export that was never `shell:freeze`d, and on a changed
body of an existing exported declaration (for example a new member on an
interface) that was never frozen. Comments and whitespace are ignored. The
inlined `RocketRideClient` class is exempt from the body comparison so additive
SDK method changes don't fail every PR. The second step
regenerates the floors from the immutable frozen versions and fails on any diff,
so a floor cannot be hand-edited to launder a removed export past tsc.

The job runs two more gates. Locally, on a feature branch, pass the commit the
branch left its pull request's base branch at (`develop` below; `HEAD^1` there
is only your previous commit, which may already hold an earlier floor edit):

```bash
node scripts/build.js client-typescript:regen && git diff --exit-code -- \
  packages/client-typescript/src/contract-check.generated.ts \
  packages/client-typescript/contract/index.ts \
  packages/client-typescript/contract/latest.ts
git fetch origin develop
node packages/client-typescript/scripts/freeze-client-api.js \
  --released "$(git merge-base HEAD origin/develop)"
```

The first regen-checks the client-typescript SDK's derived contract files the
same way, after running the floor-scoping tests
(`scripts/contract-floors.test.js`). It proves the barrels and the conformance
file match the floors in the tree, not that a floor itself is untouched: a
floor edited together with the live surface regenerates the same derived
files. The second closes that gap: every floor the base revision holds must be
in the tree unchanged, except the in-progress floor keyed to the package's own
`MAJOR.MINOR`, which a re-freeze may replace, and the package version may not
be behind any floor. CI checks out with `fetch-depth: 2` and names the base by
event: `HEAD^1` on a pull request's (or the merge queue's) merge commit, which
is the base branch; the pre-push tip (`github.event.before`, fetched) on a
push, which may carry several commits; and `HEAD^1` on a push that creates a
branch, which has no pre-push tip. Use `HEAD^1` locally only on a checkout of
a pull request's merge commit. Each type floor also requires the live type to
keep every key the frozen one declares, so dropping an optional member within
a major fails as surely as dropping a required one. Unlike the
shell contract, which is not semver and stays append-only forever, the SDK
floors are held per major: a 2.x surface is checked against the 2.x floors
only, and the 1.x floors stay in `contract/versions/` as immutable history. A
major bump is the one place the SDK surface may narrow, and `regen` fails until
`./builder client-typescript:freeze` has cut the new major's first floor. The
frozen floors check out with LF line endings on every platform
(`.gitattributes`), and both freeze scripts compare them with line endings
normalized.

#### Two branches froze the same shell-api version

Two branches cut from the same base can each freeze the next version, say
v16, with different surfaces. `git merge` reports an add/add conflict on
`packages/shell/contract/versions/v16.d.ts`; the derived files (`index.ts`,
`latest.ts`, `apiver.ts`, `contract-check.generated.ts`) usually merge on
their own. Do not resolve it with `./builder shell:freeze`: that keeps one
side's v16 and appends v17, so one release carries two versions. While the
surface has moved past an unreleased version, `shell:check` names
`shell:remint` for this reason. The second branch to land does this instead:

1. Resolve every other conflict first.
2. If v16 is not on `origin/develop` or `origin/main` and no build that
   carries either side's v16 has been deployed:
   1. `git checkout --ours packages/shell/contract/versions/v16.d.ts` (either
      side will do; the re-mint rewrites it).
   2. `./builder shell:remint`, never the script on its own: the builder
      rebuilds the TypeScript SDK from the merged source first, without which
      the pre-check fails on types the other side added. The re-mint fetches
      `origin/develop` and `origin/main` and refuses if v16 is on either. v16
      now holds both sides' surface; the version number does not change. Its
      `Source commit:` line names the merging branch's HEAD before the merge.
3. Otherwise v16 is fixed: resolve the file to the side that was released or
   deployed (`git checkout --theirs` or `--ours`), then run
   `./builder shell:freeze`, which appends v17 with the other side's members.
4. Check: `./builder shell:check` reports "Up to date", the
   `shell:regen-derived` diff above is empty, and the shell, shared and
   rocket-ui type-checks and `./builder shell:test` pass.
5. The re-mint and the freeze stage nothing: `git add` the version file and
   the four derived files, then commit the merge.

`shellApiVersion` in an app's manifest entry is only the number, and the
shell refuses only a newer one, so builds from the two branches must not be
deployed together while both still say v16 with different surfaces.

### Sanitizers — `sanitize` (blocking, C++ PRs only)

Linux only. Run the build, the tests and the report script with the sanitizer
variables as [Sanitizer build](builder/reference.md#sanitizer-build-sanitize)
shows. The job fails when the canary's two planted errors are not reported, or
when `node scripts/ci/sanitizer-report.mjs <dir>` exits `1` (a report that is
not on the script's known list).

### Helm — `helm-lint` (blocking, `deploy/helm/**` PRs only)

```bash
helm lint deploy/helm/rocketride
helm template rocketride deploy/helm/rocketride \
  --values deploy/helm/rocketride/tests/values_test.yaml \
  | kubeconform -strict -summary -kubernetes-version 1.29.0
```

### Doc schemas — `docs:validate` (inside `docs:test`; CI runs it via the `Docs site build` job)

```bash
./builder docs:validate
```

Three deterministic checkers, run as a builder task rather than a bespoke CI
job: node READMEs against [the node README schema](nodes/readme-schema.md),
client-doc parity against
[the client README schema](clients/readme-schema.md), and the CLI docs
against the commands both CLIs register (`scripts/validate-cli-docs.py`). The
task validates the nodes changed relative to the merge base with `develop`
(blocking), checks client-doc parity (blocking), checks the CLI docs
(blocking), and validates the whole node corpus (`--all`, blocking).

The CLI check reads the Python CLI's parser and the TypeScript CLI's sources
directly, so it needs `pnpm install` but no client build. It fails when
`ROCKETRIDE_CLI.md` leaves out a command, when its table of commands and flags
that only one package has is wrong, when a `rocketride <command> --flag`
example in either CLI doc uses a flag the command lacks, or when the Commands
table in `docs/public/product/connect/cli.mdx` misses a top-level command. It
does not check flags named in prose or in `cli.mdx`'s "Key flags" tables. The
`Doc schemas` workflow also runs on changes to either client SDK or to
`client-common`, which the CLIs import, so a new command fails CI until the
docs list it. `docs:test` runs it first, so `./builder test` and the
`Docs site build` CI job both carry it. CodeRabbit reviews the *accuracy* of a
node README; this task owns its *structure*.

Check a single node while you work:

```bash
python3 scripts/validate-node-readme.py nodes/src/nodes/<node>
```

The validators' own unit tests (`tests/test_validate_node_readme.py` and
`tests/test_validate_cli_docs.py`) run inside `docs:validate` on every PR,
alongside the checks above.
`./builder nodes:test` also runs the node README tests as part of the node contract
suite; that invocation stays in place, but `docs:validate` is what gates it on
every doc-path PR.

`docs:validate` runs under the engine's Python when `dist/server/engine` is
built, and otherwise under the first working Python 3.10+ on `PATH` (`python3`,
then `python`). Without the engine, the unit tests need `pytest` installed for
that Python; the task skips them when it is missing.

---

## The local pre-commit hook

`lefthook.yml` runs three commands sequentially (sequential on purpose — parallel
ruff invocations fight over the cache):

| Command | Scope |
| --- | --- |
| `gitleaks protect --staged` | every commit |
| `ruff check {staged_files}` | staged `*.py` |
| `ruff format --check {staged_files}` | staged `*.py` |

ESLint and Prettier are commented out — they are staged for a later rollout in
both lefthook and CI, so `npx eslint .` and `npx prettier --check .` are useful
locally but gate nothing yet.

Every hook here has a CI counterpart, so `--no-verify` postpones the failure
rather than avoiding it.

---

## Reproducing a full PR run

```bash
ruff check && ruff format --check
node scripts/build.js docs:check
node scripts/build.js docs:test && node scripts/build.js docs:build   # if you touched docs
./builder build && ./builder test --sequential                        # if you touched code
node scripts/build.js docs:validate                                # node README, client-doc, and CLI-doc checks
```

---

## After merge

`.github/workflows/docs.yml` rebuilds and deploys the docs site to GitHub Pages on
every push to `develop` that touches a doc source. It runs `docs:build` and
`docs:check` again, and checks out with full history so `docs:gather` can stamp
each page with its source file's real last-commit date.
