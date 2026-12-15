# Tools

An app connected to `/mcp` sees five tools: `search`, `execute_read`, `execute_write`, `execute_destructive` and `upload_file`. Each execute tool runs only the functions of its own kind, asks the user before destructive calls and `@org` or `@public` changes, returns one result and error shape, and every call is logged.

## Sub-features

- `p01-five-tools`: only the 5 tools are listed on both engines; an old name errors and points to `search`. Body written.
- `p02-execute-split`: each of the 120 functions in `operations.yaml` runs only through its kind's tool; the wrong tool errors naming the right one. A row with `starts_pipe` (`deploy.run`, and the calls that arm a schedule) runs through the tool for the deployed pipe's permission instead, which p03 checks. Body written.
- `p06-asks`: destructive calls and `@org` or `@public` changes ask through the 2026-07-28 round trip; declining stops the call. Body written.
- `p16-result-shapes`: results over 40,000 characters are cut with instructions; errors carry a hint; argument errors include the schema; untrusted content is marked. Body written.
- `p17-call-log`: every call is logged with user, team, tool and outcome. Body written.

## How to get to it (user POV)

- Connect any MCP app to the engine's `/mcp` with a key and list tools.
- Ask the model to do something; it calls `search`, then an execute tool with `{kind: "function", name, args}`.

## Driving it with rrv

Preconditions:

- `rrv doctor` reports the `redesign` surface on both engines.
- `packages/client-common/operations.yaml` exists with `description`, `group` and `kind` per function, plus `target` on the 15 functions that ask before `@org` or `@public`.

- **Five tools.** List tools as alice (SaaS) and as `oss`. Both lists are exactly the five names.
- **Old name.** Call `run_pipeline`. The answer is an error whose text names `search`.
- **Split.** For every row without `starts_pipe` (p03 checks `deploy.run`), call `{kind: "function", name, args: {}}` through all three execute tools. The two wrong tools answer `WrongTool` naming `execute_<kind>`; the right tool never answers `WrongTool`. Delete-kind rows go through `execute_destructive` on the 2026-07-28 client with the question declined (`ctx.mrtr`), so nothing destructive runs. `function-table.json` and `split-misses.json` are the evidence.
- **Asks (p06).** alice writes `rrv/ask.txt` with `execute_write fs_write`. On the 2026-07-28 client, `execute_destructive fs_delete` asks once, naming the function and the path; declining answers `Declined`, and `execute_read fs_read` still returns the file. Accepting deletes it (`fs_stat` says it is gone). alice adds a version with a README through the SDK, then `execute_write deploy.deploy` to `@org` asks, naming `@org`; declining leaves `deploy.list` without it, accepting deploys it. A change aimed at `@me` runs unasked. The 2025-11-25 TypeScript client gets no question and the delete runs, as decided on 12-07.
- **Result shapes (p16).** alice writes a 100,000-character file and reads it with `fs_read` (`length: 1000000`): the answer is cut at 40,000 characters, with `total_chars` and a hint naming `offset` and `length`. `fs_stat` with an object for `path` answers `InvalidArguments` naming `args.path`, with a hint and the function's schema, and never the value. An unknown function's hint points to `search`; an engine refusal carries a hint too. `fs_read` and `submit` answers carry the data note as a second text block after the JSON; `fs_stat` carries none.
- **Call log (p17).** Each tool call writes one line `MCP call {json}` to the engine's stderr, which the launch writes to `~/.rocketlib/verify-rocketride-mcp/instances/<instance>/logs/saas.log` (and `oss.log`). The JSON has `user`, `org`, `team`, `key_scope`, `tool`, `function`, `outcome` (`ok`, an error type, or `asked`) and `ms`. The journey reads the lines written after its own calls as bob (a success, a failed `fs_read`, a `WrongTool`) and as `alice_alpha`, and saves them as `call-log.json`.

## Gotchas

- The TypeScript SDK 1.30.0 speaks 2025-11-25 only, and the server is stateless, so it can never be asked a question: its calls run unasked. Asks are driven through `ctx.mrtr` (`bin/py/mrtr_call.py`, the official Python client in 2026-07-28 mode), which records each HTTP request body and the questions it answered.
- The TypeScript SDK raises a JSON-RPC error for an unknown tool name on some servers instead of returning `isError`; p01 accepts either, but the text must name `search`.
- A team-scoped key's line shows the key's user and their home team with `key_scope: null`, so it does not tell `alice_alpha` from alice when Alpha is her home team.
