---
description: "Observed mistakes when configuring RocketRide nodes and assembling a .pipe file, as a checklist to run before validate()."
---

# Pipeline Anti-Patterns & Checklist

**Load this when:** configuring a node or assembling the `.pipe` — run the 9-point checklist as a
gate before `validate()`.

The real, observed mistakes when building RocketRide pipelines (condensed from the RocketRide
"Common Mistakes" reference). Treat the checklist at the bottom as a **gate**, not a reading.

## The 9-point Pipeline Checklist (run per node / per pipeline, state yes/no)
1. **`.pipe` extension** — the pipeline file ends in `.pipe`, not `.json`. (RocketRide only loads
   `.pipe`.)
2. **`components` first; meta last** *(editor convention)* — keep `components` as the first key;
   `project_id`, `viewport`, `schema` at the bottom. The schema marks key order optional, but the
   visual editor is happiest this way. (`--static` flags this as a warning, not an error.)
3. **`project_id` is a literal id** — one dot-free segment of letters, digits, `_` or `-` (a short
   id or a GUID), never a placeholder (nothing fills a `${...}` placeholder anywhere in a pipeline).
   A start without a `project_id` is refused, so always include one.
4. **`source` matches a real component id** (if you include the optional `source` field).
5. **All component ids unique.**
6. **Every non-source node has an `input` array** — `[{lane, from}]`. Sources have none.
7. **Lane types match across every edge** — output lane type of `from` = input lane type here, or
   a converter sits between them.
8. **Acyclic, no orphans** — no loops; every node reachable from the source.
9. **No keys in the pipeline** — never literal API keys, and no `${ROCKETRIDE_...}` placeholder of
   any kind (nothing fills one). A node's key is a field of its connection: the node's config
   names the connection, `"connection": "<name>"` (first key; by default the type's standard
   name), and a node that takes none names none. Any other value is written in the node's
   setting, or passed per call as a pipeline parameter where the node marks the field
   `"param": true` (never `connection`).

## Configuration anti-patterns
- **Empty source config.** Source nodes need the full block, not `{}`:
  `{ "hideForm": true, "mode": "Source", "type": "<provider>" }` (use the
  provider's full name as `type`: `"rocketride.webhook"`, `"rocketride.chat"`, `"rocketride.dropper"`, …). `memory_internal` takes an
  empty config, `{}`: it declares no `type`, so write none there.
- **Missing LLM model.** LLM nodes select their model with `model`:
  `{ "connection": "OpenAI", "model": "gpt-5" }` (omitted, the schema's default model runs, when
  the connection allows it). Their key is not config but a field of the connection the config
  names (`describe_component` over MCP gives the setup steps). Read the schema's `model` field for the models it offers.
- **No connection name.** A node that takes a connection and names none is refused at validate
  (`no_connection_name`), at start and at publish. Write `"connection": "<name>"` first in its
  config; validate's `credentials[]` must say `bound` for each such node.
- **Guessing field names.** Fetch the schema; e.g. LLM token limit is `modelTotalTokens`, not
  `max_tokens`. Selector keys and their values are provider-specific.
- **Ignoring conditional constraints.** Schema prose like "if `batch_size` set, `max_batch_wait_ms`
  required" is binding — required fields are not the whole story.

## Wiring anti-patterns
- **Mismatched lane types.** Insert a converter (`tags → parse → text`, `text → preprocessor →
  documents`, `documents → embedding → documents`, `questions → llm → answers`).
- **Store without embedding.** Vector stores need embedded input; embed first, same model for
  ingest + query.
- **Agent control plane backwards.** The `control` array lives on the controlled node
  (`{classType, from: <agent>}`), not on the agent. (See PIPELINE_RULES_SUMMARY.)
- **Wrong source for use case.** `chat` source → conversational (`client.chat()`); `webhook`/
  `dropper` → data/files (`client.send()` / `client.send_files()`). Don't add a `question` node
  after a `chat` source — `chat` already emits `questions`.
- **One response node per agent.** In multi-agent pipelines use a single `response_answers` with
  one `input` entry per agent, not one response node each.

## Response-key anti-pattern
- **Customizing `laneName`** changes the response JSON key and breaks client code. Defaults:
  `answers`→`answers`, `text`→`text`, `documents`→`documents`, `questions`→`questions`. When in
  doubt, don't customize — use the lane-specific node (`response_answers`, `response_text`, …).

## Common build-time errors (TL;DR — full catalog elsewhere)
The complete error catalog (build-time **and** runtime, with owning phase) is the **single source of
truth** in `../rocketride-debugging-pipelines/ERROR_TABLE.md`. The three you'll most likely hit while
configuring:
| Error | Likely cause | Fix |
|---|---|---|
| `The service <provider> was not found` | bad/misspelled `provider` | check the node index (cite it) |
| validate error contains `input has unknown lane` | wrong lane type on an edge | match lanes / add a converter |
| validate/run failure mentioning `project_id` | variable in `project_id` | use a literal GUID |

> Note: the "Common Mistakes" doc also numbers SDK/runtime mistakes (event-loop blocking,
> `use_existing`, resource cleanup, `ROCKETRIDE_` prefix). Those belong to running the pipeline —
> see `rocketride-running-pipelines`. The items above are the build-time ones.
