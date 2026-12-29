---
description: "Condensed pipeline rules for wiring the graph: lane types, the lane transform table, and the structural and control-plane rules."
---

# Pipeline Rules Summary

**Load this when:** wiring the DAG — lane types, the lane-transform table, and the structural +
control-plane rules.

Condensed from the RocketRide pipeline/component reference. The authoritative source is the live
engine (`validate()`); this is the design-time checklist.

## What a pipeline is
A directed **acyclic** graph of components joined by **typed lanes**, saved as a `.pipe` JSON file.
One resolvable **source** (rule 1 below); data flows to a terminal. A connection is valid only when an **output lane
name** of the source node matches an **input lane name** of the target node.

## Lane types
| Lane | Carries |
|---|---|
| `tags` | raw file metadata/bytes (source output) |
| `text` | plain text |
| `table` | structured tables |
| `documents` | chunked docs (optionally with embedding vectors) |
| `questions` | questions to answer (optionally vectorized) |
| `answers` | answers from LLMs / stores |
| `image` / `audio` / `video` | media streams |

## Lane transformations (input → component → output)
| In | Component | Out |
|---|---|---|
| `tags` | parse | `text`, `table`, `image`, `audio`, `video` |
| `text` | preprocessor_langchain | `documents` |
| `text` | question | `questions` |
| `documents` | embedding_* | `documents` (with vectors) |
| `questions` | embedding_* | `questions` (with vectors) |
| `documents` | store (ingest) | — (terminal) |
| `questions` | store (search) | `documents`, `answers`, `questions` |
| `questions` | llm_* | `answers` |
| `image` | ocr / accessibility_describe | `text` |

If two nodes' lanes don't line up, insert the converter that bridges them. `image` cannot go
straight to `questions` — go `image → accessibility_describe → text → question → questions`.

## Structural rules
1. **A resolvable source.** A run starts at one `source`-classType node (chat / webhook / dropper /
   filesys / telegram). The engine resolves it in order: the `source` option passed at launch,
   else the top-level `source` field, else the single component with `config.mode: "Source"`.
   Several Source-mode components are fine when `source` names the one that starts the run; with
   no `source` named they are ambiguous and the run is refused, and with nothing to imply the run
   is refused too. Source nodes have no `input` array.
2. **Acyclic.** No loops anywhere in the data flow.
3. **No orphans.** Every non-source node must be reachable from the source.
4. **Inputs.** A node fed through the data plane declares `input: [{lane, from}]` (one entry per
   incoming edge; multiple entries = a merge / fan-in). Nodes with no lanes (e.g. `memory_internal`,
   `"lanes": {}`) take no `input`; they are attached through `control` instead (see below).
5. **Lane compatibility.** Output lane type of one node must match the input lane type of the next.
6. **Embedding before store.** Vector stores cannot accept data without embedding vectors; use the
   **same** embedding model for ingestion and query.
7. **One terminal kind per goal.** Answers/replies end in `response_*` (`response_answers`,
   `response_text`, …). Ingestion ends in the store (no response node needed).

## Control plane (agents, NL-DB, and other `invoke` nodes)
Some nodes don't take their LLM/tool/memory through a data lane — they **invoke** it. The index
`invoke` field declares the requirement (`{llm:{min:1}, tool:{min:0}, memory:{min:1,max:1}}`, etc.).

**The `control` array goes on the CONTROLLED node, pointing back at the invoker — never on the
invoker.** Example (an agent with an LLM, a tool, and memory):
```jsonc
// agent: only data-lane input, NO control array
{ "id": "agent_rocketride_1", "provider": "rocketride.agent_rocketride",
  "input": [{"lane": "questions", "from": "chat_1"}] }
// the llm declares it is controlled BY the agent:
{ "id": "llm_openai_1", "provider": "rocketride.llm_openai",
  "control": [{"classType": "llm", "from": "agent_rocketride_1"}] }
// the tool: controlled BY the agent:
{ "id": "tool_http_request_1", "provider": "rocketride.tool_http_request",
  "control": [{"classType": "tool", "from": "agent_rocketride_1"}] }
// the memory: controlled BY the agent:
{ "id": "memory_internal_1", "provider": "rocketride.memory_internal",
  "control": [{"classType": "memory", "from": "agent_rocketride_1"}] }
```
A single LLM/tool/memory node may be **shared** by several invokers (add multiple entries to its
`control` array). `agent_rocketride` requires exactly 1 llm and exactly 1 memory; crewai/langchain
agents require ≥1 llm and don't support memory. `db_*` nodes require 1 llm (to craft SQL/Cypher).
Always read the node's `invoke` cardinality in the index and satisfy min/max.

## File shape (for reference; you assemble this in Phase 2)
A skeleton of the shape, not a pipeline: its `"..."` values are placeholders, so it is not
meant to validate.
```text
{
  "components": [ { "id": "...", "provider": "...", "config": {}, "input": [] } ],
  "project_id": "literal-guid-here",
  "viewport": { "x": 0, "y": 0, "zoom": 1 },
  "schema": 2
}
```
`components` and `"schema": 2`, the format marker every pipeline carries, are required: a
pipeline without the marker is refused. `project_id` is required too: a start without one is
refused. Write it as a literal id, one dot-free segment of letters, digits, `_` or `-` (a GUID is
one). `viewport` and `source` are **optional** — keep `components` first. The `source` field is
managed by the editor; omit it when hand-writing.

## Freshness notes (reconcile against the live engine / docs)
- **No placeholders:** nothing fills a `${ROCKETRIDE_...}` placeholder: it is text like any other
  in its setting (a setting that takes a number refuses it). Validate and every start refuse the engine's `$ENV[...]` macro. A secret is a
  field of the node's connection, which the node's config names (`"connection": "<name>"`, first
  key, by default the type's standard name); any other value (model, URL,
  collection, prompt) is written in the node's setting; a value that varies per request is a
  pipeline parameter, only for a field the node marks `"param": true`, never a secret.
- **Response node:** the current docs show a single `response` provider with `config.laneName`
  (e.g. `{ "provider": "rocketride.response", "config": { "laneName": "answers" } }`). Our bundled catalog
  snapshot still lists lane-specific variants (`response_answers`, `response_text`, …). Use whatever
  the **live index / `get_services()` / `validate()`** confirms for your engine — that's authoritative;
  the bundled examples use `response_answers` to match the bundled catalog.
- **Fan-in:** a node can merge the same lane from several upstream nodes by listing multiple `input`
  entries, e.g. a `response` merging `answers` from two agents:
  `"input": [{"lane":"answers","from":"agent_1"},{"lane":"answers","from":"agent_2"}]`.
