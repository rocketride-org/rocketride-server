# Tools

An app connected to `/mcp` sees five tools: `search`, `execute_read`, `execute_write`, `execute_destructive` and `upload_file`. Each execute tool runs only the functions of its own kind, asks the user before destructive calls and `@org` or `@public` changes, returns one result and error shape, and every call is logged.

## Sub-features

- `p01-five-tools`: only the 5 tools are listed on both engines; an old name errors and points to `search`. Body written.
- `p02-execute-split`: each of the 122 functions in `operations.yaml` runs only through its kind's tool; the wrong tool errors naming the right one. Body written.
- `p06-asks`: destructive calls and `@org` or `@public` changes ask through elicitation; declining stops the call. Body unwritten (piece 2).
- `p16-result-shapes`: results over 40,000 characters are cut with instructions; errors carry a hint; argument errors include the schema; untrusted content is marked. Body unwritten (piece 2).
- `p17-call-log`: every call is logged with user, team, tool and outcome. Body unwritten (piece 2).

## How to get to it (user POV)

- Connect any MCP app to the engine's `/mcp` with a key and list tools.
- Ask the model to do something; it calls `search`, then an execute tool with `{kind: "function", name, args}`.

## Driving it with rrv

Preconditions:

- `rrv doctor` reports the `redesign` surface on both engines.
- `packages/client-common/operations.yaml` exists with `description`, `group` and `kind` per function.

- **Five tools.** List tools as alice (SaaS) and as `oss`. Both lists are exactly the five names.
- **Old name.** Call `run_pipeline`. The answer is an error whose text names `search`.
- **Split.** For every row, call `{kind: "function", name, args: {}}` through all three execute tools with elicitation declined. The two wrong tools answer an error naming `execute_<kind>`; the right tool never answers "wrong tool". `function-table.json` and `split-misses.json` are the evidence.
- **Asks (p06, to write).** Seed `rrv/ask.txt` with `ctx.sdk('alice', [{method: 'fs_write_string', ...}])`. Call the table's destructive store-delete function through `execute_destructive` with `session.onElicit` declining: one `elicitation/create` arrives, the call returns declined, and `execute_read` with `fs_read` still returns the file. Accept: the file is gone. Then deploy alice's pipe to `@org` through `execute_write`: an elicitation arrives; decline leaves `deploy.list` without it.
- **Result shapes (p16, to write).** Seed a 100,000-character store file and read it through `execute_read`: the text stops at 40,000 characters and says how to get the rest. Call a function with a wrong argument type: the error has a hint and the function's input schema. Read a store file and a pipe's output: the content is marked as data.
- **Call log (p17, to write).** After a call as bob and one as `alice_alpha`, the log piece 2 names carries one entry per call with user, team, tool and outcome. Record where the log lives in this file.

## Gotchas

- The TypeScript SDK raises a JSON-RPC error for an unknown tool name on some servers instead of returning `isError`; p01 accepts either, but the text must name `search`.
- Keep elicitation declined in p02: a mis-routed destructive function must not run.
- Piece 2 also updates `bin/journeys/ops.mjs` (the redesign column) and reruns p18 and p21, which must still pass.
