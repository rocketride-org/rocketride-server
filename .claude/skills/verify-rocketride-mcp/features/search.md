# Search

`search` finds functions and published pipes by keyword and by meaning in one ranked list, showing only what the caller may see. Pipe READMEs are indexed when published, updated on edit and removed when the pipe or its serving version goes. Self-hosted engines search by keyword only.

## Sub-features

- `p05-search-params`: each pipe hit shows its execute tool and the parameters the model may set; any other parameter is refused. Not built until `tools/search.py` calls the catalog command (`rrext_public_catalog`). Body unwritten (pieces 3 and 4e).
- `p07-search-visibility`: no hit or count reveals a pipe the caller can't see, across two orgs, every audience, a scoped key and a switched-off version. Not built until `tools/search.py` calls the catalog command. Body unwritten (pieces 4c and 4e).
- `p08-retrieval-scores`: hit rate at 3, recall at 10, MRR, nDCG at 10 and no-answer questions, scored each release. Not scheduled: the scoring sets are out for now and run on staging.
- `p09-index-lifecycle`: publish makes a pipe findable; editing its README updates it; removing it or switching off its version takes it out. Body unwritten (piece 4d).
- `p10-index-retry`: a failed index update is retried, a persistent failure logged, and the re-index command rebuilds. Body unwritten (piece 4d).
- `p22-self-hosted`: the OSS engine serves the same 5 tools with keyword search over functions and its own pipes. Body written for the functions half (piece 2); the pipes half is "Not covered" until 4e.
- `s2-vector-store`: system check. A SaaS pipeline embeds text with local MiniLM and writes `rocketride_vector` rows into the org database the broker made.

## How to get to it (user POV)

- The model calls `search` with a question, optionally `group` and `count`, and reads one list of functions and pipes, each with the tool and arguments to call it.

## Driving it with rrv

Preconditions:

- The redesign surface is listed, `tools/search.py` exists, and the SaaS search pipelines from piece 4b are deployed in the RocketRide org (record how in this file when 4b lands).
- For visibility: alice publishes one pipe per audience (`@me`, `@Alpha`, `@org`, `@public` after `submit_app` and root's `admin_approve`, as p21 does), bob publishes to `@Beta`, carol to `@Gamma`.

- **Visibility (p07, to write).** Search one shared word in every README as alice, bob, carol, `alice_alpha` and root. Each list and its `count` hold exactly the pipes that caller can reach: bob sees `@org`, `@Beta` and `@public`, not `@me` or `@Alpha`; carol sees org B's and `@public` only; `alice_alpha` sees nothing from Beta. Switch off the version serving one pipe: it leaves results and counts at once, before any re-index.
- **Params (p05, to write).** A pipe hit names its execute tool and each settable parameter with name, type, default and description; a parameter marked `"tool": false` is absent, and passing it is refused by name.
- **Lifecycle (p09, to write).** Publish, search (found), publish a version with an edited README, search the new words (found) and the old (gone), switch off, remove; each step shows in search within the trigger's retry window.
- **Retry (p10, to write).** Stop the broker (`kill` the broker pid from the instance's `pids/`, never by name) while publishing: the engine log shows retries and then the failure; restart the broker with `rrv launch`; the re-index command brings the pipe back.
- **Self-hosted (p22).** On the OSS engine: the same 5 tools; `search` for "read a file" finds `fs_read` with its tool and schema; `search` with a group lists it, with nothing returns the 8 groups; the self-hosted-only `send_files` is offered; a found function runs through its tool. Piece 4e adds: a pipe published there is found by keyword.
- **Vector store (s2).** `execute_write submit` with webhook, `preprocessor_langchain`, `embedding_transformer` (`profile: miniLM`) and `rocketride_vector` (`collection`, `scope: @org`); then read the tenant database: a table for the collection holds rows with `vector(384)`.

## Gotchas

- s2 fails today (2026-12-14, 491776ab4): the run reaches `rocketride_vector`, the broker hands out the org's DSN, and the node answers "could not connect to the vector database". The same DSN connects through the door's own `_PgStore._connect` in a fresh engine process, so the cause is inside the running server's door path. Pieces 4a and 4b start there.
- The full doors folder (`packages/ai/tests/ai/egress/doors`) fails 4 memory and timing bounds on macOS because `ru_maxrss` is bytes on macOS and KiB on Linux. The suites run `test_vector.py` live, which is what piece 4a changes.
- Search pipelines run as RocketRide; the fixture has no RocketRide-org user yet. Piece 4b adds one to `bin/lib/fixture.mjs`.
