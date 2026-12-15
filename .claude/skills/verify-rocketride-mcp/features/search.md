# Search

`search` finds functions and published pipes by keyword and by meaning in one ranked list, showing only what the caller may see. Pipe READMEs are indexed when published, updated on edit and removed when the pipe or its serving version goes. Self-hosted engines search by keyword only.

## Sub-features

- `p05-search-params`: each pipe hit shows its execute tool and the parameters the model may set; any other parameter is refused. Not built until `tools/search.py` calls the catalog command (`rrext_public_catalog`). Body unwritten (pieces 3 and 4e).
- `p07-search-visibility`: no hit or count reveals a pipe the caller can't see, across two orgs, every audience, a scoped key and a switched-off version. Body written for the catalog command (piece 4c, `bin/journeys/search.mjs`); the `search` tool half is "Not covered" until piece 4e writes it.
- `p08-retrieval-scores`: hit rate at 3, recall at 10, MRR, nDCG at 10 and no-answer questions, scored each release. Not scheduled: the scoring sets are out for now and run on staging.
- `p09-index-lifecycle`: publish makes a pipe findable; editing its README updates it; removing it or switching off its version takes it out. Body written (piece 4d, `bin/journeys/search.mjs`).
- `p10-index-retry`: a failed index update is retried, a persistent failure logged, and the re-index command rebuilds. Body written (piece 4d, `bin/journeys/search.mjs`).
- `p22-self-hosted`: the OSS engine serves the same 5 tools with keyword search over functions and its own pipes. Body written for the functions half (piece 2); the pipes half is "Not covered" until 4e.
- `s2-vector-store`: system check. A SaaS pipeline embeds text with local MiniLM and writes `rocketride_vector` rows into the org database the broker made.

## How to get to it (user POV)

- The model calls `search` with a question, optionally `group` and `count`, and reads one list of functions and pipes, each with the tool and arguments to call it.

## Driving it with rrv

Preconditions:

- The redesign surface is listed and the search pipelines are live in RocketRide's org. Launch does this: the fixture user `rocketride` admins the platform org (`platform_org_id()`, developer id `rocketride`), launch deploys the SaaS `apps/mcp-search/src/index.pipe` and `search.pipe` there at `@org` with the app's README, and the SaaS engine starts with `RR_MCP_SEARCH_PIPE` and `RR_MCP_INDEX_PIPE` (their addresses, `rocketride.<project_id>`) and `RR_MCP_SEARCH_KEY` (the `rocketride` user's key). Launch then runs the first re-index as root, as a deployment would, so the engine's function rows are written before any journey searches and none of them is rewritten under a journey (piece 4d). `searchPipes(state, fixtures)` in `bin/lib/launch.mjs` gives a journey both addresses.
- For visibility: alice publishes one pipe per audience (`@me`, `@Alpha`, `@org`, `@public` after `submit_app` and root's `admin_approve`, as p21 does), bob publishes to `@Beta`, carol to `@Gamma`.

- **Visibility (p07).** The journey also writes the rows itself (the engine's index update writes the same ids): `submit` to the index pipe's address as `rocketride`, one row per publication (`pipe:<address>|<audience>`), a row for a pipe that no longer exists, and `function:fs_read` under `@functions`. Then `rrext_public_catalog` with `kind: "search"`, `query` (the shared word) and `count`, through the SDK as alice, bob, carol, `alice_alpha` and root. Each list and its `count` hold exactly the pipes that caller can reach: bob sees `@org`, `@Beta` and `@public`, not `@me` or `@Alpha`; carol sees org B's and `@public` only; `alice_alpha` sees nothing from Beta; root sees `@public`; everyone sees the function; nobody sees the removed pipe. `count: 3` gives 3. Arguments naming other audiences change nothing. Switch off the version serving one pipe (MCP `deploy.disable`): once the index update has taken its row out, write it back (an index that hasn't caught up holds it); it leaves results and counts all the same. Piece 4e adds the same checks through the `search` tool.
- **Params (p05, to write).** A pipe hit names its execute tool and each settable parameter with name, type, default and description; a parameter marked `"tool": false` is absent, and passing it is refused by name.
- **Lifecycle (p09).** alice publishes a pipe to `@Alpha` (SDK `deploy.add_pipe`); its row `pipe:<address>|=team/<alpha>` appears holding the README (vector node `get` through the index pipe, as `rocketride`) and catalog search finds it. A second version with an edited README to `@Alpha`: the row holds the new text and none of the old, and the new word finds it. MCP `deploy.disable` at `@Alpha` takes the row out and search stops finding it. A second pipe at `@me`, then MCP `deploy.remove`: the same. Each step waits up to 90 s, past the update's tries (about 31 s).
- **Retry (p10).** RocketRide switches off the index pipeline (MCP `deploy.disable` at the platform org's `@org`), alice publishes a pipe: the publish succeeds, and the SaaS engine log shows `index update of pipe <address> failed (attempt n of 6)` lines, then one `failed 6 times` line naming `rrext_search_reindex`. The index pipeline is switched back on in a `finally`. A pipe live from before the README rule (`py/publish_before_rule.py`) is added, alice is refused the re-index (sys.admin only), root runs it (SDK `rrext_search_reindex`): the pipe's row is back and found, the README-less pipe has no row, and `@functions` holds one row per function but `send_files`.
- **Self-hosted (p22).** On the OSS engine: the same 5 tools; `search` for "read a file" finds `fs_read` with its tool and schema; `search` with a group lists it, with nothing returns the 8 groups; the self-hosted-only `send_files` is offered; a found function runs through its tool. Piece 4e adds: a pipe published there is found by keyword.
- **Vector store (s2).** `execute_write submit` with webhook, `preprocessor_langchain`, `embedding_transformer` (`profile: miniLM`) and `rocketride_vector` (`collection`, `scope: @org`); then read the tenant database: a table for the collection holds rows with `vector(384)`.

## Gotchas

- s2 fails today (2026-12-14, 491776ab4): the run reaches `rocketride_vector`, the broker hands out the org's DSN, and the node answers "could not connect to the vector database". The same DSN connects through the door's own `_PgStore._connect` in a fresh engine process, so the cause is inside the running server's door path. Pieces 4a and 4b start there.
- The full doors folder (`packages/ai/tests/ai/egress/doors`) fails 4 memory and timing bounds on macOS because `ru_maxrss` is bytes on macOS and KiB on Linux. The suites run `test_vector.py` live, which is what piece 4a changes.
- Search pipelines run as RocketRide: the `rocketride` fixture user's key. An instance whose `fixtures.json` predates that user refuses to launch; run `rrv cleanup` first.
- Launch adds a version of each search pipeline every time it runs (`search-pipes` step), so the engine always runs the SaaS worktree's current files.
- On a kept instance the index still holds earlier runs' rows, and meaning search finds their near-identical READMEs. p07 therefore checks this run's rows exactly and requires every earlier pipe it finds to be in the caller's own Catalog (`kind: "app"`), never only by count.
- p10 makes index updates fail by switching off the index pipeline, not by stopping the broker: the vector door caches each org's DSN for 5 minutes (`DSN_TTL`) and the pipeline keeps its open connection, so a broker stop would likely show nothing for minutes (read in code, not tried). Switching the pipeline off fails each try at once, through the product's own deploy path.
- Meaning search can still match a README's old words through a near-identical new text, so p09 proves an edit from the row's content, not from the old words dropping out of results.
- The catalog command answers a search with `{results, count, match}`: `match` is `hybrid` when the engine has a search pipeline and `keyword` (own pipes through `catalog_filter`) when it has none, as on the OSS engine.
