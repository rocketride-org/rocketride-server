# RocketRide MCP verification map

This folder is the maintained recipe for verifying what the MCP redesign promises users: one journey per promise in `claude/tasks/mcp-redesign/plan.md` section 5, grouped by feature. Read the index, then the feature file, before writing or changing a journey in `bin/journeys/`.

## Baseline preconditions

- `rrv launch` reports ready and `rrv doctor` passes for your instance.
- The SaaS engine serves the rights fixture: org A (`rrv_org_a`) with teams Alpha and Beta, org B (`rrv_org_b`) with team Gamma; alice admins org A and sits in Alpha and Beta; bob is an org A member in Beta only; carol admins org B; root holds `sys.admin` and `sys.app`; `alice_alpha` is alice's key scoped to Alpha. RocketRide's own org holds the user `rocketride`, whose key runs the search pipelines (search.md).
- The OSS engine answers the key `MYAPIKEY`, as a self-hosted engine does.
- pgvector and the broker are up, so `rocketride_vector` in a SaaS run gets the org's own database.

## Driving conventions

- Drive `/mcp` as an app does: `ctx.as(caller)` gives a recorded MCP session with a bearer key.
- Use `ctx.sdk(caller, calls)` only for setup no MCP tool covers (seeding a store file, review approval), and say so in the check name.
- Call functions through `bin/journeys/ops.mjs` (`opsFor(ctx, session)`): it picks the execute tool from the function's kind in `operations.yaml`, so a journey can't route a function through the wrong tool.
- Drive anything that must be asked first through `ctx.mrtr(caller, calls)`, the 2026-07-28 client: the TypeScript client can't be asked anything by the stateless server.
- Name each check as the user-visible outcome, for example `bob cannot monitor alice's run`.
- Write files a pipe needs under `ctx.scratch`, never in a worktree.

## Proof and skip reporting

- A journey is pass only when every check it ran passed and it ran at least one.
- "Not built" comes only from `built()`, with the observed reason (a tool not listed, a file missing, a behavior absent). It is never a way to skip a check that fails.
- Match a refusal on its reason, never on "some error".
- Anything the journey cannot reach stays in its report row as "Not covered" (`ctx.uncovered`), never silently passed.

## Feature entry contract

Each feature file starts with an H1 and one paragraph on the user-visible behavior, then exactly four H2 sections: `Sub-features` (journey ids, one line each), `How to get to it (user POV)`, `Driving it with rrv` (starting with `Preconditions:`, then labeled bullets pairing each action with its call and observable result), and `Gotchas`.

## Features

- [Tools](./tools.md): the 5 tools, the execute split, asks, result shapes, the call log (p01, p02, p06, p16, p17).
- [Pipes](./pipes.md): node and pipe permission, running by address, long runs, `monitor` (p03, p04, p11, p13, p14).
- [Search](./search.md): search results, visibility, retrieval scores, the index, self-hosted search, and the vector store check (p05, p07, p08, p09, p10, p22, s2).
- [Publishing](./publishing.md): the README rule and publishing that must keep working (p12, p23).
- [Uploads](./uploads.md): `upload_file`, single-use links, the dropper in a host (p15, s1).
- [Rights](./rights.md): runs isolation and the rights matrix (p18, p21).
- [Conformance and real apps](./conformance.md): the MCP conformance suite and hosted apps (p19, p20).
