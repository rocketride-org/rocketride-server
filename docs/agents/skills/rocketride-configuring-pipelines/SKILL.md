---
name: rocketride-configuring-pipelines
description: Use when filling in a RocketRide pipeline's node configuration and validating it — fetching each node's schema, setting required fields, running the anti-pattern checklist, and validating against the engine before a run.
---

# Configuring & Validating RocketRide Pipelines

Takes an approved topology (from `rocketride-designing-pipelines`) to a **validated**
`pipeline.pipe` ready to run. Reliability comes from tools and a checklist, not cleverness:
fetch schema → fill only real fields → checklist gate → `validate()` → re-validate until clean.
Gate rules + forcing functions: `../rocketride-building-pipelines/GATE_PROTOCOL.md`.

## Step 1 — Configure each node (schema-driven, one at a time)

For every node in the approved topology, in order:

1. **Fetch the schema** (L2): `execute_read` `describe_component` / `python3 tools/fetch-node-schema.py <node>` /
   `.rocketride/schema/<node>.json`. Never configure from memory. (Forcing function 5.) Fetch **one
   node at a time** — never bulk-load every schema (FF#17). If you already fetched this node's schema
   while designing (Phase 1b) this session, reuse it with `--cache-ok` (serves the cached copy with
   no reconnect — still schema-grounded, just not re-fetched); a full re-fetch only on a cache miss.
2. **State what the schema says** before filling: the **required** fields, any **conditional**
   rules in prose ("if `batch_size` set, `max_batch_wait_ms` is required"), and the selector
   (`model`, `profile`, ...) and its branches for LLM/embedding/store nodes. (Forcing function 10.)
3. **Fill only fields the schema defines.** No node holds a key. A node whose schema has a
   `credentials` block (and whose `when`, if any, holds for its config) takes a connection: write
   `"connection": "<name>"` as the first key of its config, by default the type's standard name
   (`credentials.label` with characters other than letters, digits, space, `-`, `_`, `.` turned
   into spaces: `OpenAI`, `Qdrant`, `Telegram bot`). Never a literal key, never a
   `${ROCKETRIDE_...}` placeholder (nothing fills one). A node that takes no connection names
   none. Every other value is written in the node's setting; a setting the connection narrows
   (`credentials.scopes`, such as `model`) must hold a value the connection allows. Secret
   **values** never travel through tools or the model: over MCP, connections are set up
   out-of-band — `describe_component` reports a node's readiness in `credentials` (`connectionType`,
   `connectionName`, `status`) and returns concrete setup steps to relay to the
   user. An LLM node selects its model with its `model` selector (other nodes name theirs in the
   schema, e.g. `embedding_transformer`'s `profile`). Pipeline file:
   ```json
   "config": { "connection": "OpenAI", "model": "gpt-5" }
   ```
   Source nodes need the full source config, not `{}`:
   `{ "hideForm": true, "mode": "Source", "type": "<provider>" }`.

   The block above is the `<Good>` shape. The `<Bad>` shape — guessed from memory — fails validation
   and leaks a key:
   ```json
   "config": { "model": "gpt-5", "apikey": "sk-...", "max_tokens": 4096 }
   ```
   Three bugs in one line: an **`apikey` the LLM schema does not have** (a literal or a
   placeholder: remove it and name the node's connection, `"connection": "OpenAI"`),
   **no `connection`**, and **`max_tokens` is not a real field** (the schema calls it
   `modelTotalTokens`). Validate, start and publish refuse this line, naming `apikey` and
   `max_tokens` as settings the schema does not declare. Fetch the schema, then copy the `<Good>`
   shape — never type config from memory.
4. **Run the 9-point checklist as a gate** (full list in `PIPELINE_ANTIPATTERNS.md`). State each
   item yes/no for this node before moving on — do not skip and claim "applied":
   > Node `<id>`: 1 ext✓ 2 components-order✓ 3 literal-guid✓ 4 source-match✓ 5 unique-id✓
   > 6 input-array✓ 7 lane-types✓ 8 acyclic/no-orphan✓ 9 ROCKETRIDE_ env✓

## Step 2 — Assemble & validate (→ Gate C)

1. **Assemble** the `.pipe`: `components` first (each with `id`, `provider`, `config`, and
   `input` for non-source nodes; `control` on controlled nodes), then a **literal-GUID**
   `project_id`, `viewport`, `"schema": 2`. File extension **`.pipe`**.
2. **validate()** the whole pipeline (L3): `execute_read` `validate` / `python3 tools/validate-pipeline.py <file>`
   (calls `client.validate()` → `{errors, warnings}`) / `--static` lint if no engine.
3. **The re-validation loop** (Forcing function 11): if `errors` is non-empty, show them
   **verbatim**, fix the offending node (loop back to Step 1 for that node — don't restart
   design), then **call validate() again**. Repeat until `errors == []`. Never write "validation
   passed" without a clean result in hand. Address warnings or explain why each is acceptable.
4. **Gate C** is a tool gate, not a user gate — it is "passed" only when validate() returns zero
   errors. Quote it: `validate(): 0 errors, K warnings`.

## Step 3 — Cost approval (→ Gate C.5)

Before handing off to run, estimate cost and gate it (GATE_PROTOCOL §5):
- Count paid/LLM nodes × expected calls × rough token cost; note if it runs on cloud compute
  (billed to the wallet) vs the user's own dev keys locally.
- **Gate C.5:**
  > This run will cost ≈ $X (<basis>). Approve this run? (yes / no)
  Then **Write `.context/GATE_STATE.md`** = `GATE C.5 | presented | status: AWAITING` (§2), and STOP
  and wait. "Just run it" earlier is not cost approval. A tiny local test on the user's own key can
  be a one-line confirm; cloud/large runs always gate.

Hand the validated `.pipe` to `rocketride-running-pipelines`.

## Red flags

| Thought | Reality |
|---|---|
| "I'll set apikey/model from what I remember" | Fetch the schema; field names differ per provider (`modelTotalTokens`, profile keys). |
| "Required fields only; prose constraints are optional" | Conditional rules ("if X then Y") are required too — state and satisfy them. |
| "I'll run the checklist once at the end" | Per node, as a gate, stated yes/no. A checklist skimmed once is a checklist skipped. |
| "validate() erred but I fixed it in the text" | A fix you didn't re-validate is a guess. Re-call validate() until errors == []. |
| "Zero errors but warnings — ship it" | Read each warning; fix or justify. Warnings are often the real bug. |
| "Hardcode the key just for the test" | Never on a node with a connection: its key is its connection, and a literal key leaks. A node with no connection takes its key in its own setting. A `${...}` placeholder is never filled. |
| "Skip the cost gate, it's a small run" | Present Gate C.5 regardless; let the user decide. |

## Supporting files

- `PIPELINE_ANTIPATTERNS.md` — the real common mistakes, the 9-point checklist, the error table
- `tools/fetch-node-schema.py` — `get_service(name)` (live) or read `.rocketride/schema/<name>.json`
- `tools/validate-pipeline.py` — `client.validate(pipeline)`; `--static` = local lint, no engine
- **deep docs** — for provider-specific config nuance/profiles the schema alone doesn't explain,
  fetch the node's doc page: `python3 ../rocketride-building-pipelines/tools/fetch-doc.py "<node-name>"`
  (→ `/nodes/<name>.md`). The schema gives exact fields; the page gives the why. Never `llms-full.txt`.
