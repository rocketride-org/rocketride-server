# Publishing

Publishers ship pipes with a README from the SDK, the CLI and the browser. After piece 4f, a version without a real README can't go live, while pipes already live without one stay live but out of search.

## Sub-features

- `p12-readme-rule`: a version with no real README is refused for every audience; live pipes without one stay live and out of search. Detected by behavior; body unwritten (piece 4f).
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
- **README on the version.** `deploy_versions` for each project shows a manifest `readme`.
- **Publish tests.** The `client-python` and `ai-quick` suites in the same verify passed.
- **README rule (p12).** `built()` publishes a pipe with no README to `@me`: accepted means not built. Once refused (body to write): refused for `@me`, `@Alpha`, `@org` and `@public` with an error that says how to fix it, a README that is the unchanged starter text is refused too, and a pipe made live before the rule (insert it through the SDK on a run of the previous commit, or record another way here) stays live and is absent from search.

## Gotchas

- The browser route has no test (`packBundle.ts` has none) and this skill drives no browser UI, so p23 reports it as "Not covered"; it stays a manual check.
- The CLI never deploys through the development connection (`ROCKETRIDE_URI`); it needs the `DEPLOY` pair.
- p23 reads the suite results, so `--suites none` makes it fail.
