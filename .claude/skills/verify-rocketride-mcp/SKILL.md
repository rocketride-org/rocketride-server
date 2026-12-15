---
name: verify-rocketride-mcp
description: Prove the RocketRide MCP redesign works end to end from any worktree off feat/mcp-redesign. Launches an isolated SaaS engine, OSS engine, pgvector and DB broker, runs every unit suite, drives /mcp through a real MCP client for one journey per plan promise, renders the dropper in an MCP Apps host, and writes proof to rocketride-saas/.verify/mcp-redesign/<piece>/<sha>/. `rrv evals` then runs the agent tests once per piece. Use before handing back any MCP redesign piece, when reviewing one, or when you need a running engine to test against.
---

# verify-rocketride-mcp

Every builder proves the whole system, not only its own piece (build.md, "Proof"). This skill is how.

## The one command

From your worktree, at the commit you are handing back:

```bash
.claude/skills/verify-rocketride-mcp/bin/rrv verify <piece>
```

`<piece>` is the build.md piece number (`0`, `1`, `4a`, ...). It takes about 35 minutes: launch under a minute, suites about 25, journeys a few. It prints the proof folder and a one-line tally, and exits 0 only when launch, doctor, every suite, every journey that is built, and both system checks pass. "Not built" fails only the piece that completes the promise, the last one its `pieces` lists; "fail" always fails.

Options: `--instance <name>` (default: the worktree folder name), `--suites none|all|<id,...>` (default `all`; `none` is for iterating on a journey, and makes p23 fail because it reads the suite results), `--only <journey-id,...>`, `--keep` (leave the instance running afterwards).

## Launch

`rrv launch` brings the instance up and is safe to rerun; `verify` calls it. It reuses running engines only when they started from the same clean commit and SaaS extension commit; otherwise, a dirty tree included, it restarts them (about 10 s). From nothing it:

1. Clones the integration worktree's engine (`cp -cR <W>/dist/.`, copy-on-write, about 17 MB) if the worktree has no engine in `dist/`. A worktree that configured its own engine (`build/CMakeCache.txt`, piece 3) runs `./builder server:build` instead. Any `./builder` call leaves state in `build/`, so `build/` alone does not count.
2. Runs `./builder mcp-widgets:build`, `./builder ai:sync` and `./builder client-python:sync-source`, so the dropper widget exists and doctor finds `dist` in step with the source. The engines import `ai`, `rocketlib` and the Python SDK from the worktree's own source, not from `dist`. An engine started as `<worktree>/dist/server/engine` puts `packages/ai/src`, `packages/client-python/src` and `packages/server/engine-lib/rocketlib-python/lib` ahead of its own copies (`packages/server/engine-lib/engLib/python/init.cpp`). So a piece that changes `rocketlib` needs no copy into `dist`. `ai:sync` never deletes, so launch then removes MCP module `.py` files the worktree no longer has (`bin/lib/prune.mjs`).
3. Takes the SaaS extension from `git archive` of `origin/feat/named-pipes` (cached by commit in `~/.cache/verify-rocketride-mcp/`), or from `RRV_SAAS_DIR` when you build a SaaS piece.
4. Starts Docker Desktop if needed, then a `pgvector/pgvector:0.8.0-pg16` container on the instance's own port, with TLS on from the image's snakeoil certificate. The SaaS account adds `sslmode=require` to every broker DSN (`AccountBase._pin_dsn_tls`), so without TLS the vector door cannot log in.
5. Starts the DB broker stand-in (`bin/py/broker.py`), so `rocketride_vector` gets one database per tenant in that container.
6. Migrates a fresh platform database `rrv_platform` in the container, creates the rights fixture (`bin/lib/fixture.mjs`): orgs A and B, teams Alpha, Beta and Gamma, users alice (org A admin), bob (org A member, Beta only), carol (org B admin), root (sys.app), a key scoped to Alpha, and `rocketride` in RocketRide's own org. It then starts the SaaS engine (`bin/py/boot_saas.py`) with the search settings, deploys the SaaS search pipelines as `rocketride`, and runs the first re-index as root (`rrext_search_reindex`), so the function rows are in the index before any journey searches (`features/search.md`).
7. Starts the OSS engine (`ai/eaas.py`, key `MYAPIKEY`).

Ready means an MCP client lists tools on both engines, not just that a port answers.

Isolation: an instance claims one of three slots (`~/.rocketlib/verify-rocketride-mcp/slots/`). Slot n owns ports `48000 + 350n` to `+306`: three 100-port task windows (SaaS, OSS, test engine), then SaaS, OSS and test-engine HTTP, pgvector, broker, host page and conformance proxy. It keeps its stores, temp dir, logs and keys in `~/.rocketlib/verify-rocketride-mcp/instances/<name>/`, its databases in its own container, and nothing in the local MySQL or Postgres. Engines start from a clean environment with every inherited `RR_*`, `ROCKETRIDE_*` and `MCP_*` variable removed. Each engine advertises local OAuth metadata: `MCP_RESOURCE_IDENTIFIER` is its own `/mcp` and `MCP_AUTHORIZATION_SERVER` is `http://127.0.0.1:9`, where nothing listens. Left unset, both default to production, and an OAuth client pointed at a local engine registered itself at `auth.rocketride.ai`. Two or three builders run at once. One instance runs one verify at a time (`locks/<name>.pid`); a second on the same instance is refused, because its end would stop the first one's test engine.

## Doctor

```bash
.claude/skills/verify-rocketride-mcp/bin/rrv doctor
```

Read-only. It checks the slot claim, that each process is alive and is ours (by pid and command line), that it owns its port, the container, pgvector and that it offers TLS, the broker, that `dist/server/ai/modules/mcp` matches the worktree's source (run `./builder ai:sync` if not), the built widget, no `dist/server/.env`, `tools/list` on both engines, reporting the tool surface (`legacy` today, `redesign` once piece 2 lands), and that each engine's OAuth protected-resource metadata, found through its 401 challenge as a client finds it, names only local hosts. Run it first whenever anything looks off.

## Drive

`bin/journeys/index.mjs` holds one journey per promise in plan section 5, with the promise text, the piece that builds it, a `built()` detector and a body. The feature map in `features/` is the recipe for each journey; read it before writing or changing one.

- The client is the official MCP TypeScript SDK 1.30.0 over streamable HTTP (`bin/lib/mcp.mjs`). It records every JSON-RPC message both ways, answers elicitation with whatever the journey sets on `session.onElicit` (decline by default), and exposes `client.experimental.tasks` for MCP tasks.
- Callers: `ctx.as('alice' | 'bob' | 'carol' | 'root' | 'alice_alpha' | 'oss')`.
- Setup no MCP tool covers yet goes through `ctx.sdk(caller, calls)` (the Python SDK), recorded as `sdk` lines.
- Journeys call functions through `bin/journeys/ops.mjs`, which takes the execute tool from the function's kind in `operations.yaml`; refusals are matched on their reason. Calls that must be asked first go through `ctx.mrtr(caller, calls)` (`bin/py/mrtr_call.py`, the official Python client in 2026-07-28 mode, recorded as `mrtr` lines): the TypeScript client speaks 2025-11-25, which the stateless server can't ask anything. Calls that should come back as MCP tasks go through `ctx.tasks(caller, calls, other)` (`bin/py/tasks_call.py`, the same client with a tasks extension that polls `tasks/get`, recorded as `tasks` lines); `other` is a caller who then tries to read and cancel each task.
- `built()` returns the observed reason a feature is missing ("not built"). When it returns null the body runs. A body still marked `unwritten` then fails: the piece that builds the feature writes the body from its feature file in the same change.

Run one journey while iterating: `rrv verify <piece> --suites none --only p13-pipe-by-address --keep`.

## Evidence

Proof goes to `/Users/dylansavage/Desktop/RocketRide-Project/rocketride-saas/.verify/mcp-redesign/<piece>/<short-sha>/` (`-dirty` is appended when the worktree has uncommitted changes; an older folder for the same sha is renamed `.prev-<time>`, never deleted; while another instance is verifying the same commit, the run writes `<short-sha>-<instance>/` instead):

- `report.md`: each plan promise with pass, fail or not built, why, and its evidence folder; then suites with exit code and counts, system checks, every check inside each journey, stand-ins, launch steps, doctor and cleanup.
- `suites/<id>.log`: each suite command's full output, its command line first.
- `journeys/<id>/mcp.jsonl`: every MCP request and response, SDK call and check, in order. Plus `result.json` and anything the journey saved (screenshots, logs).
- `logs/`: launch steps, engines, broker, with secrets redacted. `run.json`: the whole record.

Proof standards: drive the real path a user's app takes (`/mcp` with a bearer key), never internal setters or test-only routes. Capture the action and the resulting state. Check side effects in a second view (a store file read back, rows in the tenant database). A failing journey is never weakened to pass, and a refusal is matched on its reason.

## Cleanup

```bash
.claude/skills/verify-rocketride-mcp/bin/rrv cleanup
```

Stops only processes whose pid file this instance wrote and whose command line still carries its marker, removes its container by name and label, releases its slot and deletes its scratch folder. It never touches the proof folder, Docker Desktop itself, the shared tool cache or the clone in `<worktree>/dist`. `verify` runs it at the end unless `--keep`, then confirms `report.md` and `run.json` still exist. `rrv status` lists instances on this machine. A verify or launch stopped by SIGINT, SIGTERM or SIGHUP kills the commands it was running and cleans up its instance, `--keep` or not. If one dies another way (SIGKILL), run `rrv cleanup` for its instance; the next verify takes over the locks a dead run left.

## Agent evals

```bash
.claude/skills/verify-rocketride-mcp/bin/rrv evals <piece>
```

Run it once per piece, after `rrv verify <piece>` passes and before the `sol-loop` review (build.md, "How each piece is built"). Never inside verify: it costs money and its results vary run to run. If review changes code, verify again, but don't rerun evals.

- It needs the verify proof folder for this commit, launches or reuses the instance, and cleans up afterwards unless `--keep`.
- An mcp-use `MCPAgent` (Claude Opus 5.5) does each task with the task's disallowed tools hidden. Claude Haiku 5.5 judges the final answer against the task's criteria, and the tool calls are checked against `required-tools` and `disallowed-tools`. A task passes when the agent finished, the score meets its threshold and every tool check passes.
- Tasks live in `bin/evals/suites/*.yaml`, in Manufact's eval format plus one key of ours, `callers`. Each caller is one run: `oss` on the OSS engine, and `alice`, `bob`, `carol`, `root` or `alice_alpha` on the SaaS engine with that fixture key. For now the folder holds only the 3 samples from `claude/research/mcp-redesign/manufact-local.md`. Dylan writes the real task list.
- The caller's key goes to mcp-use as `"auth"`, a static bearer. Without it mcp-use falls into OAuth against whatever authorization server the engine advertises.
- `ANTHROPIC_API_KEY` comes from the environment or from `rocketride-saas/.env.local`, where tokenstash keeps it (`RRV_EVALS_ENV_FILE` overrides the path). Only the runner's own process reads that file. Never read, print or copy it. With no key the runner exits 2 and writes no results.
- Results go to `<proof>/evals/`: `results.json` (transcript, score, judge reason, tool checks, tokens, dollars at list price and model names per run), `report.md` and `log.txt`. The proof's `report.md` gets an "Agent evals" section. A rerun moves the old `evals/` to `evals.prev-<time>`. Anything shaped like an Anthropic key is redacted from the proof.
- The 3 samples as `oss` and `alice` are 6 runs: about $1.50 and 17 s, run in parallel.

## Retrieval scores (local)

```bash
RRV_SAAS_DIR=<saas tree with apps/mcp-search> .claude/skills/verify-rocketride-mcp/bin/rrv scores [--keep]
```

A preliminary quality check of search, not a release gate (plan section 8; staging keeps the 10,000-pipe run). It takes about 2 minutes and no API key.

- The labelled sets are `bin/scores/functions.yaml` (questions over the function table) and `bin/scores/pipes.yaml` (about 50 pipes with READMEs, near-duplicates included, and questions over them). Some questions in each have no right answer. Write a question as a need, without the description open; `answers` are right, `also` partly right (half gain, nDCG only).
- It launches or reuses the instance. alice publishes every pipe to `@me` with SDK `deploy.add_pipe`, so the engine's serve-change trigger indexes it beside the function rows launch wrote; it waits until each row holds its README. The OSS engine gets the same pipes.
- Each question then goes through the `search` tool over MCP (`count: 10`) as alice and on the OSS engine, and through the catalog command's own index call (`py/scores_index.py`, `catalog_search.query_index`) within alice's `@me` and `@functions`. That call returns every row of both lists with its keyword and meaning rank (the vector node keeps the door's `keywordRank` and `meaningRank` in each hit's metadata), so keyword only, meaning only and the merge come from one search.
- Scores per set and mode: hit rate at 3, recall at 10, MRR at 10, nDCG at 10, and the share of no-answer questions that got nothing back. A search result the server cuts at its size cap counts only the hits before the cut.
- It prints the table and writes `report.md` (table, misses, no-answer results) and `results.json` (every question's top 10 per mode) to `PROOF_ROOT/p08-local/<sha>/`. Cleanup follows unless `--keep`; a kept instance keeps the 51 pipes in alice's `@me` on both engines, so run `rrv cleanup` before a verify. Run it on a fresh instance: pipes other journeys published to alice show up as `p?<address>` hits and are named in the report.
- The scoring math's test: `node --test .claude/skills/verify-rocketride-mcp/bin/scores/metrics.test.mjs`.

## Helpers

All under `bin/`, run with the `rrv` entry point, which installs the pinned tools from `bin/package.json` once into `~/.cache/verify-rocketride-mcp/tools-<hash>/` (about 284 MB, Chromium headless shell included). `rrv evals` installs `bin/evals/requirements.txt` with `uv` once into `~/.cache/verify-rocketride-mcp/evals-py-<hash>/` (about 124 MB):

- `rrv verify|launch|doctor|cleanup|status|evals|scores` (`rrv.mjs`).
- `evals/run_evals.py` runs the suites; `rrv evals` calls it.
- `py/boot_saas.py`, `py/saas_tool.py <module> [args]`, `py/saas_users.py <spec> <out>`, `py/broker.py <port>`, `py/sdk_call.py <uri> <key>`, `py/publish_before_rule.py <spec>`, `py/mrtr_call.py`, `py/tasks_call.py`, `py/sleep_node.py` and `py/scores_index.py` run on the worktree's engine Python (`dist/server/engine`); launch and journeys call them, so you rarely do.
- `conformance-baseline.yaml`: the conformance scenarios that need the suite's reference server. Add one only with its reason.

## Gotchas

- Unit suites run as direct commands on the worktree's engine (`bin/lib/suites.mjs`). Never use `./builder <x>:test` in a light worktree: it compiles a whole engine (about 4 GB).
- After the integration worktree's engine is rebuilt (piece 3 merged), delete your `dist/` so launch clones the new one.
- Disk: stop and report if free space would drop under 5 GB (Dylan, 12-14). An instance costs little; a full engine build about 4 GB.
- `.pipe` and README files a journey writes live in the instance temp dir, never in a worktree, where the Cursor extension rewrites `.pipe` files.
- The MCP endpoint takes the bearer header only. In SaaS mode only `rr_` keys work here; OAuth is not exercised.
