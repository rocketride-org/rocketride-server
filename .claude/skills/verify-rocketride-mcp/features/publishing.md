# Publishing

Publishers ship pipes with a README from the SDK, the CLI and the browser. After piece 4f, a version without a real README can't go live, while pipes already live without one stay live but out of search.

## Sub-features

- `p12-readme-rule`: a version with no real README is refused for every audience; live pipes without one stay live and out of search. Detected by behavior. Body written (piece 4f), except "out of search", which pieces 4c to 4e check in p07 and p09.
- `p23-publish-still-works`: publishing a pipe with a README still works from the SDK and the CLI, and the publish tests pass. Body written.

## How to get to it (user POV)

- SDK: `client.deploy.add_pipe('<dir>/x.pipe', deploy_to='@Alpha')` with `README.md` beside the pipe.
- CLI: `rocketride deploy add <dir>/x.pipe --deploy-to @Alpha`, with `ROCKETRIDE_DEPLOY_URI` and `ROCKETRIDE_DEPLOY_APIKEY` set.
- Browser: the Deploy card in rocket-ui, which packs with `apps/rocket-ui/src/surfaces/pipelines/packBundle.ts`.

## Driving it with rrv

Preconditions:

- alice can publish to `@Alpha`.

- **SDK.** `ctx.sdk('alice', [{method: 'deploy.add_pipe', args: [file], kwargs: {deploy_to: '@Alpha'}}])` succeeds.
- **CLI.** `dist/server/engine -m rocketride.cli.main deploy add <file> --deploy-to @Alpha` exits 0 (`cli-deploy-add.log`).
- **README on the version.** `execute_read deploy.versions` for each project shows a manifest `readme`.
- **Publish tests.** The `client-python` and `ai-quick` suites in the same verify passed.
- **README rule (p12).** `built()` publishes a pipe with no README to `@me`: accepted means not built. The body:
  - Three versions that aren't real: no README, a whitespace README, and the starter README `deploy.create_pipe` (the SDK's `pipe new`) scaffolds.
  - Door 1, a version added with a target: each is refused at `@me`, `@Alpha`, `@org` and `@public` (SDK `add_pipe`), and a pipeline with no README is refused at `@me` (MCP `execute_write deploy.add`). Every refusal names `"readme": "README.md"`, which is how to fix it.
  - Door 2, an audience pointed at a stored version: each is added as a draft (allowed, no target), then refused at `@me`, `@Alpha` and `@org` (MCP `execute_write deploy.deploy`). The one with no README is submitted and approved, then refused at `@public`.
  - A real README goes live at `@me` and `@org` (SDK) and `@Alpha` (MCP).
  - Live before the rule: `bin/py/publish_before_rule.py` makes a README-less pipe live at `@Alpha` through the account calls the door made before the rule. It stays enabled (MCP `execute_read deploy.get`), still runs by address (SDK `submit`), and pointing `@me` at it is refused.

## Gotchas

- The browser route has no test (`packBundle.ts` has none) and this skill drives no browser UI, so p23 reports it as "Not covered"; it stays a manual check.
- The CLI never deploys through the development connection (`ROCKETRIDE_URI`); it needs the `DEPLOY` pair.
- p23 reads the suite results, so `--suites none` makes it fail.
- MCP `deploy.add` takes a pipeline dict and no README, so it can't make a version go live; the filestore `deploy.add_pipe` reads one from the store. Journeys that need a live pipe add the version through the SDK from files under `ctx.scratch`, then point the audience at it through MCP.
