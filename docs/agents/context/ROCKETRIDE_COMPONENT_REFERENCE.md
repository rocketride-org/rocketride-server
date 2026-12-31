---
description: "Agent reference for pipeline components: how to read the component catalog and schemas, the .pipe file format, required fields and component structure."
---

# RocketRide Component Reference

**Last Updated:** August 2026

---

## How Component Information Is Organized

The connected server's catalog describes every component. The client's `getServices()` lists each one's name, class, lanes, and `invoke` requirements, and `getService(name)` returns one component's full definition, config schema included (Python: `get_services()` / `get_service(name)`). In a local checkout, `rocketride init` and the RocketRide VS Code extension (on connect) also copy both into a `.rocketride/` directory in your workspace:

```text
.rocketride/
├── services-catalog.json    # Summary of ALL components (name, class, lanes, descriptions, digest)
├── services-sync.json       # Per node: the digest, server version and file hash it was fetched at
├── schema/                  # Full definition of each component, config schema included
│   ├── webhook.json
│   ├── llm_openai.json
│   ├── qdrant.json
│   └── ...                  # One file per component
└── docs/                    # Documentation files (these files)
```

**IMPORTANT:** Always check the catalog (`getServices()`, or `.rocketride/services-catalog.json` locally) for the current list of available components. The catalog is the single source of truth: it is generated from the connected server and may contain components not listed in this document.

> **See also:** the two files above are local copies of the working pair
> behind this reference. `.rocketride/services-catalog.json` (`getServices()`)
> is the node catalog: every node's class, lanes, and control-plane
> (`invoke`) requirements. `.rocketride/schema/{component_name}.json`
> (`getService(name)`) is that node's detailed config model: its fields,
> required fields, and defaults. Both are explained in the sections below.

### How the local copy is kept

The `.rocketride/` copy is a cache of what the server serves the workspace's connection, kept by one sync that `rocketride init` (both CLIs) and the VS Code extension share:

- **Each schema file is the node's full definition** as `getService(name)` answers it for the workspace's connection, written as served. `getService(name)` stays the live source.
- **A node is fetched only when** it has no schema file, `services-sync.json` has no record of it, its digest (`sha256` on its catalog entry) differs from the recorded one, the server's catalog `version` differs from the one it was fetched under, the file's bytes are not the ones the sync wrote (each record carries their SHA-256), or the server sends no digest (a server that predates them: such a node is fetched on every sync). Every other file is left as it is. Nodes are fetched one per request, at most four at a time.
- **A schema file edited by hand is fetched again** on the next sync: the folder holds what the server serves. So is every node after a sync record written by an older client.
- **A fetch that fails** leaves the node's previous file, or no file if it had none, keeps its old record, and is retried on the next sync. `rocketride init` reports it as an incomplete catalog and exits 1.
- **A local server must be restarted** after you edit a node's definition file before a sync sees the change: a server started from node sources computes each of its nodes' digests once, when it first reads them.
- **The schema folder holds exactly what the server serves**: one file per node. Every other file or folder in it (a node renamed or no longer served, anything else left there) is removed; a link there is removed without following it. One the platform will not let go of (a locked file) is named, and `rocketride init` reports the catalog as incomplete (`notRemoved` in its `catalog` result).
- **The files are what the connected account was served**: a node's definition is served per caller, so each file holds what the account whose sync wrote it was served. It stays on disk, readable by anyone who can read the workspace. A sync under another account rewrites `services-catalog.json` and `services-sync.json` whole, fetches each node whose digest or version differs, keeps a file whose digest matches, and removes the files of nodes that account is not served, but a node whose fetch fails keeps the previous account's file, as does a file it could not remove: after switching accounts on a shared workspace, sync again and check that it completed (`rocketride init` exits 0), or delete `.rocketride/schema` first. The files hold settings shapes and defaults, never credentials.
- **The sync is refused, and touches nothing**, when `.rocketride` or `.rocketride/schema` is a link (a symlink or a junction), is not a folder, or does not resolve to its place in the workspace; it checks again right before it writes. That check precedes the writes and is not atomic with them: it stops a workspace that arrives with a link in it (a cloned repository); a process that can already write inside the workspace while a sync runs has your own rights and is outside what it can stop. Every file the sync writes is written whole and replaces what was there.
- **Two syncs at once** (the CLI and the editor) never leave a file trusted under a record it does not match. They may fetch the same node twice, the catalog index of whichever finishes last stands until the next sync, and one may remove the other's temporary file, which fails that node until the next sync.

### Reading the Catalog

Each entry in `services-catalog.json` has this structure:

```json
{
	"name": "component_provider_name",
	"classType": ["category"],
	"description": "What the component does",
	"lanes": {
		"input_lane": ["output_lane_1", "output_lane_2"]
	},
	"invoke": {
		"llm": { "description": "LLM used by the component", "min": 1 },
		"tool": { "description": "Tools available to the component", "min": 0 },
		"memory": { "description": "Memory store", "min": 0, "max": 1 }
	},
	"sha256": "digest of the node version the server serves"
}
```

**Key fields:**

- `name`: the `provider` value you use in pipeline files
- `classType`: component category: source, data, text, image, audio, video, embedding, llm, store, database, tool, agent, memory, infrastructure, target, preprocessor
- `lanes`: the definitive reference for data flow. Each key is an input lane; its value array lists the output lanes produced. An empty array `[]` means the component consumes data with no lane output (e.g., storage, response). Source components use `_source` as the input lane key
- `invoke`: (optional) defines what control-plane connections the component requires or accepts. Each key is a `classType` (e.g., `llm`, `tool`, `memory`) with `min`/`max` constraints and a description. Components with `invoke` need corresponding entries in the `control` array of the pipeline definition
- `sha256`: the digest of the node version the server serves your connection: a published node's publish digest, or for a node the server runs from its own node sources a digest of its definition. A server that predates it sends none

### Reading Component Schemas

For detailed configuration (fields, required fields, defaults), read the schema file:

```text
.rocketride/schema/{component_name}.json
```

Each schema file contains:

- `description`: full component description
- `classType`: component categories
- `lanes`: input/output lane mappings (same as catalog)
- `invoke`: control-plane connection requirements (same as catalog, if applicable)
- `properties`: the fields of the component's `config` object. Each field has a `path` (where its value goes in `config`), a `type`, usually a `default` and a `description`, and `required` when it must be set. A selector (such as `model` or `profile`) lists its choices under `enum`, each with its own `properties`. A field, group, choice or branch marked `"deprecated": true` still works where a pipeline already uses it, but do not write it in a new pipeline: it is never a default, and validation warns about it
- `credentials`: only on a node that takes a connection. It names the connection `type` and its `label`; the key and server are the connection's, never `config`. The node's config names the connection by name: `"connection": "<name>"`, by convention the type's standard name (the label with characters other than letters, digits, space, `-`, `_` and `.` turned into spaces), followed by the title of the one mode the node takes when that is not the type's default mode (`Google Service account`, `Google API key`). `credentialModes` (`["serviceAccount"]`) lists the ways of signing in (the connection's credential modes) the node takes: a connection in another mode is refused; without it the node takes every mode. A `when` (`{ "authType": ["connection"] }`) means the node takes a connection only while its config matches it; otherwise it takes none and names none. `scopes` (`[{ "field": "model" }]`) names the settings a connection may narrow: the value you write there must be one the person's connection allows
- `documentation`: link to external documentation (if available)

**Example:** To find what models `llm_openai` or `llm_anthropic` supports:

```text
Read .rocketride/schema/rocketride.llm_openai.json → the `enum` of the property named `model`
Read .rocketride/schema/rocketride.llm_anthropic.json → the `enum` of the property named `model`
```

---

## Pipeline File Format

Pipelines are directed acyclic graphs (DAGs) of components connected by typed data lanes, saved as `.pipe` JSON files.

### Required Fields

```json
{
	"components": [],
	"project_id": "<unique-uuid>",
	"viewport": { "x": 0, "y": 0, "zoom": 1 },
	"schema": 2
}
```

- `components`: array of component objects. **Must be the first field.**
- `project_id`: the pipeline's literal id, unique per pipeline file: one dot-free segment of letters, digits, `_` or `-` (a short id such as `echo`, or a GUID). Never a variable. Goes at the bottom.
- `viewport`: editor pan/zoom state. Goes at the bottom. Use `{ "x": 0, "y": 0, "zoom": 1 }` as default.
- `schema`: the pipeline format marker. Always `2`. Goes at the bottom. A pipeline without it is refused.
- `source`: optional. ID of the entry-point component. Managed automatically by the VS Code extension.

### Component Structure

```json
{
	"id": "<name>_<n>",
	"provider": "...",
	"config": {},
	"input": [{ "lane": "<lane_name>", "from": "<source_component_id>" }],
	"ui": {
		"position": { "x": 240, "y": 200 },
		"measured": { "width": 150, "height": 66 },
		"nodeType": "default",
		"formDataValid": true
	}
}
```

- `id`: unique within the pipeline. Pattern: `<name>_<n>`, where `<name>` is the provider without its `rocketride.` namespace (e.g., `chat_1`, `qdrant_1`, `llm_openai_1`)
- `provider`: exact key from the services catalog (`name` field)
- `config`: component-specific configuration (see Config Patterns below)
- `input`: array of lane connections. Source nodes have no `input`
- `ui`: (optional) visual layout for the graphic pipeline designer. See UI Layout below

### Multiple Pipelines

Each `.pipe` file contains a single pipeline (`{ components, project_id, viewport, schema }`). To build multi-pipeline workflows (e.g., an ingestion pipeline + a query pipeline sharing the same vector DB collection), create separate `.pipe` files and use the same collection name in the vector DB config to share data between them.

---

## Data Lanes

Lanes are typed data channels that connect components. A connection is valid ONLY when the output lane name from the source node matches an input lane name on the target node.

| Lane        | Data Type        | Description                                        |
| ----------- | ---------------- | -------------------------------------------------- |
| `tags`      | Metadata         | File metadata and raw file info from sources       |
| `text`      | Plain text       | Extracted or generated text content                |
| `table`     | Structured data  | Tables from documents or databases                 |
| `json`      | JSON objects     | Structured JSON records (webhook bodies, extracted data, JSON responses) |
| `words`     | Word tokens      | Word-level output (engine lane; no catalog node emits it today) |
| `documents` | Document objects | Chunked/processed documents with embeddings        |
| `questions` | Question objects | Questions to be answered (trigger LLMs and search) |
| `answers`   | Answer objects   | Answers from LLMs or vector stores                 |
| `image`     | Image data       | Images extracted from documents                    |
| `audio`     | Audio streams    | Audio content                                      |
| `video`     | Video streams    | Video content                                      |
| `classifications` | Classification results | Per-object classification labels (engine lane) |
| `classificationContext` | Classification context | Classification policy/rules context (engine lane) |

**Source components** use `_source` as the internal lane name in the catalog. You do not reference `_source` in pipeline files; source components automatically produce their output lanes.

### Lane Flow Rules

1. **Type Compatibility**: The output lane from one component must match the input lane of the next
2. **Multiple Inputs**: A component can accept multiple inputs from different components
3. **Multiple Outputs**: One component's output can feed multiple downstream components
4. **Empty output `[]`**: Means the component consumes data with no lane output (storage, response), these are valid terminal nodes
5. **If lane types don't match, you need a converter node.** For example, `image` can't go directly to `questions`: you need `accessibility_describe` (image -> text), then `question` (text -> questions). Consult the catalog to find nodes that accept your source lane type and produce your target lane type.

---

## Key Concepts

### Source Components

Source components are pipeline entry points (classType `source`). They have no `input` array: they produce data. Read the catalog to find all available sources and what lanes they produce.

**Critical Distinction:**

- Use `chat` for **ALL conversational interfaces** (web, console, API, mobile). Use with `client.chat()` method.
- Use `webhook` for **document/data processing** (file uploads, ETL). Use with `client.send()` or `client.sendFiles()` methods.

### Response Components

Response components (classType `infrastructure`) send processed data back to the requesting client. Each response component handles a **specific lane type**: use the one that matches the output lane of your pipeline (e.g., `response_answers` for answers from an LLM, `response_text` for extracted text).

```json
{
	"id": "response_answers_1",
	"provider": "rocketride.response_answers",
	"config": { "laneName": "answers" },
	"input": [{ "lane": "answers", "from": "llm_1" }]
}
```

The `laneName` in config determines the key name in the JSON response returned to the client.

**When NOT to use response nodes:** Ingestion pipelines (webhook -> process -> store) do NOT need a response node: the data flows into the vector DB and stops there. The store node is the terminal node. Only add a response node when results need to be returned to the client.

### The Prompt Node (Context Merging)

Use the `prompt` node when you need to merge multiple data sources or add custom instructions before an LLM:

- **Input lanes:** `documents`, `text`, `table` (collected silently), `questions` (triggers the merge)
- **Output lane:** `questions` (enhanced with all collected context + instructions)

```json
{
	"id": "prompt_1",
	"provider": "rocketride.prompt",
	"config": {
		"instructions": ["Use the provided context to answer the question."]
	},
	"input": [
		{ "lane": "documents", "from": "qdrant_1" },
		{ "lane": "questions", "from": "qdrant_1" }
	]
}
```

This is useful in RAG pipelines where you want control over how retrieved documents are combined with the user's question before sending to an LLM.

### Embeddings: Required Before Any Store

**Vector stores cannot accept data without embedding vectors.** You must always place an embedding component before a store in your pipeline. The embedding component adds vector representations to the data so the store can index and search it.

- **Documents:** Run through an embedding component (e.g., `embedding_transformer`, `embedding_openai`) which takes `documents` in and outputs `documents` with vectors added
- **Questions:** Run through the same embedding component: it takes `questions` in and outputs `questions` with vectors added, enabling similarity search against stored documents
- **Images:** Use `embedding_image` which takes `image` or `documents` containing images and outputs `documents` with image vectors

**Correct: embedding before store:**

```text
webhook → parse → preprocessor → embedding_transformer → qdrant
```

**Wrong: no embedding, store has no vectors to work with:**

```text
webhook → parse → preprocessor → qdrant   ← WILL NOT WORK
```

**For search (questions), the same embedding model must be used:**

```text
chat → embedding_transformer → qdrant → llm → response_answers
```

The embedding model used for ingestion and the one used for search **must be the same** (same model, same vector dimensions): a pipeline search with a question embedded by another model is refused, naming both models.

### Vector Databases (Stores)

All vector database components (classType `store`) follow a dual-mode pattern visible in their `lanes`:

- **Store mode** (`documents` input → `[]` output): Stores embedded documents, no output, terminal node
- **Search mode** (`questions` input → `[documents, answers, questions]` output): Retrieves similar documents

---

## Control Connections (invoke / control)

Some components require control-plane connections: typically an LLM, tools, or memory. The catalog's `invoke` field describes these requirements with `min`/`max` constraints.

**CRITICAL: The `control` array goes on the CONTROLLED node, NOT on the invoking component.** The LLM/tool/memory node declares which component invokes it via `control`, with `from` pointing to the invoker. The agent (or other invoking component) itself has NO `control` array.

```json
// The AGENT has no control array — only input lanes:
{
  "id": "agent_rocketride_1",
  "provider": "rocketride.agent_rocketride",
  "config": { "instructions": [], "max_waves": 10 },
  "input": [{"lane": "questions", "from": "chat_1"}]
}

// The LLM declares it is controlled BY the agent (OpenAI):
{
  "id": "llm_openai_1",
  "provider": "rocketride.llm_openai",
  "config": { "connection": "OpenAI", "model": "gpt-6.2-sol" },
  "control": [{"classType": "llm", "from": "agent_rocketride_1"}]
}

// The same LLM node with Anthropic: provider, model and the connection it names change
{
  "id": "llm_anthropic_1",
  "provider": "rocketride.llm_anthropic",
  "config": { "connection": "Anthropic", "model": "claude-sonnet-5-5" },
  "control": [{"classType": "llm", "from": "agent_rocketride_1"}]
}

// The tool declares it is controlled BY the agent:
{
  "id": "tool_http_request_1",
  "provider": "rocketride.tool_http_request",
  "config": { "type": "rocketride.tool_http_request" },
  "control": [{"classType": "tool", "from": "agent_rocketride_1"}]
}

// The memory declares it is controlled BY the agent:
{
  "id": "memory_internal_1",
  "provider": "rocketride.memory_internal",
  "config": {},
  "control": [{"classType": "memory", "from": "agent_rocketride_1"}]
}
```

A single LLM/tool/memory node can be shared by multiple invokers: just add multiple entries in its `control` array:

```json
{
	"id": "llm_openai_1",
	"control": [
		{ "classType": "llm", "from": "agent_rocketride_1" },
		{ "classType": "llm", "from": "agent_crewai_1" },
		{ "classType": "llm", "from": "tool_chartjs_1" },
		{ "classType": "llm", "from": "db_postgres_1" }
	]
}
```

This applies to agents, but also to non-agent components like `summarization`, `extract_data`, `dictionary`, `db_postgres`, and `tool_chartjs`: any component whose catalog entry has an `invoke` field.

### Memory Requirements by Agent Type

| Agent                      | LLM                  | Memory                   | Tools         | Sub-agents                             |
| -------------------------- | -------------------- | ------------------------ | ------------- | -------------------------------------- |
| `agent_rocketride`         | Required (exactly 1) | **Required (exactly 1)** | Optional      | -                                      |
| `agent_crewai`             | Required (min 1)     | Not supported            | Optional      | -                                      |
| `agent_crewai_manager`     | Required (min 1)     | Not supported            | Optional      | Required (min 1, classType `crewai`)   |
| `agent_crewai_subagent`    | Required (min 1)     | Not supported            | Optional      | -                                      |
| `agent_deepagent`          | Required (min 1)     | Not supported            | Optional      | Optional (min 0, classType `deepagent`) |
| `agent_deepagent_subagent` | Required (min 1)     | Not supported            | Optional      | -                                      |
| `agent_langchain`          | Required (min 1)     | Not supported            | Optional      | -                                      |
| `agent_llamaindex`         | Required (min 1)     | Not supported            | Optional      | -                                      |

Only `agent_rocketride` supports a `memory_internal` control connection. No other agent type has a memory port, do not wire memory to any of them.

Framework-specific notes:

- `agent_crewai_manager` takes an **optional `tool` port** (min 0) for cross-cutting tools the manager itself calls; task tools normally attach to its sub-agents instead. Each `agent_crewai_subagent` joins the crew by declaring `control: [{ "classType": "crewai", "from": "<manager_id>" }]`, and at least one sub-agent is required.
- `agent_deepagent` can optionally delegate to `agent_deepagent_subagent` nodes, which declare `control: [{ "classType": "deepagent", "from": "<agent_id>" }]`.
- The sub-agent nodes (`agent_crewai_subagent`, `agent_deepagent_subagent`) have no data lanes: they live entirely on the control plane, with their own required LLM and optional tools declaring `control` entries that point at the sub-agent.

### Multi-Agent Pipelines

An agent can invoke another agent as a tool. The sub-agent declares `control: [{ classType: "tool", from: "parent_agent_id" }]`. The sub-agent's own dependencies (LLM, memory) are controlled by the sub-agent, not the parent.

```text
  chat → Agent_1 → response_answers
           |
    +------+------+
    |      |      |
   LLM  Tool  Memory
          |
       Agent_2    ← control: [{ classType: "tool", from: "agent_1" }]
          |
     +----+----+
     |         |
   LLM_2   Memory_2
```

Agent_2 has no `input` lanes: it is invoked as a tool by Agent_1. LLM_2 and Memory_2 have `control` pointing to Agent_2.

### Tool Components

Tool components (classType `tool`) have empty `lanes` (`{}`). They are not connected via data lanes: they are invoked by agents at runtime. The tool declares which agent controls it via the `control` array with `"classType": "tool"`.

---

## Config Patterns

### Source Nodes

Source node config must include `hideForm`, `mode`, and `type`:

```json
"config": { "hideForm": true, "mode": "Source", "type": "rocketride.chat" }
```

Replace `"rocketride.chat"` with the source's full name, the same value as its `provider` (`"rocketride.webhook"`, `"rocketride.dropper"`, etc.). A source whose schema declares no `mode` (`telegram`, `filestore_source`) takes neither `hideForm` nor `mode`: name it in the pipeline's top-level `source` field instead.

### LLM Nodes

The `model` field selects the model. Every LLM node for a hosted provider takes a connection and holds no key: its config names the connection (over MCP, `describe_component` gives the setup steps), and a run whose name finds no connection of the node's type is refused. Validate refuses an `apikey` written for such a node. `model` must be one the connection allows. A local model node (`llm_ollama`, `llm_vision_ollama`) takes an Ollama connection, which holds the server address (`serverbase`) and no key; its config holds no address. Read the schema file for available models. Pipeline file:

```json
"config": { "connection": "OpenAI", "model": "gpt-6.2-sol" }
```

The same for `llm_anthropic`:

```json
"config": { "connection": "Anthropic", "model": "claude-sonnet-5-5" }
```

On RocketRide Cloud, over MCP and on a self-hosted engine alike, the key comes from the connection: add an Anthropic or OpenAI connection by the name the node gives in Settings > Agent Connections (the web app, or the VS Code extension), then validate the pipeline. From code, `client.credentials.create()` adds the connection.

### Embedding Nodes

`embedding_transformer` runs on the server with no key; `profile` selects the model:

```json
"config": { "profile": "miniLM" }
```

`embedding_openai` selects with `model` (`{ "connection": "OpenAI", "model": "text-embedding-3-small" }`); its key is the OpenAI connection its config names.

### Vector DB Nodes

`qdrant` reaches its server through the connection its config names, so its config holds the
connection's name and the collection, which the connection must allow (never a `${...}`
placeholder). Pipeline file:

```json
"config": { "connection": "Qdrant", "collection": "my_collection" }
```

`milvus`, `postgres`, `chroma`, `astra_db`, `pinecone` and `weaviate` reach their servers through
a connection too: the address and the key are the connection's, never the node's. So is the kind
of server, as the connection's credential mode: Pinecone's index type and where a new index is
created (a serverless index on AWS, Google Cloud or Azure and its region, or a pod-based index),
Weaviate's host (your own server with its gRPC port, or Weaviate Cloud). Neither node has a
`profile`: their config holds the connection's name, the collection and the score; their schemas
(`.rocketride/schema/<provider>.json`) give each one's fields.

### RocketRide Cloud Database Nodes

`rocketride_sql` (relational, SQL), `rocketride_vector` (vector store) and `rocketride_graph`
(Apache AGE graph, Cypher) use the managed database RocketRide keeps for each organization,
team and person. Their config has no host, user, password, database name or connection: the
node names only a `scope`, and the server picks the database, holds the connection and runs
every statement. No connection string reaches the task.

```json
"config": { "scope": "@org", "table": "orders" }
```

| `scope` | A request with a caller (webhook, chat, dropper, tool call; any rung) | A run with no caller (listener, scan; on demand or scheduled) |
| --- | --- | --- |
| `@org` (default; also what an absent or `""` `scope` means) | the caller's organization | the run's organization |
| `@team` | the caller's default team (first in their team order); refused with no team | a person's run: the run's team; a team deployment: that team; an org deployment: refused |
| `@me` | the caller's own database in the caller's organization | a person's run: that person; a team or org deployment: refused |
| `@<team name>` | that team of the caller's organization, any case, members only | refused |
| `=team/<team id>` | that team of the caller's organization by id: a team the caller is a member of (any team for an org admin) | a person's run: one of that person's teams (any team for an org admin); a team deployment: its own team only; an org deployment: refused |

- One database per scope backs all three nodes: `rocketride_sql` sees `rocketride_vector`'s
  collection tables, and graphs live in the same database. Each scope is a separate database,
  created empty on first use; switching scope moves no data.
- Nothing crosses an organization: a caller from another organization reaches their own
  organization's databases, never the publisher's. A named team needs membership only.
- `""` (or no `scope`) is read as `@org`, the organization's database shared by every caller,
  never a database per caller. Only `@me` gives every caller a database of their own; use it
  only when callers' data must stay apart. Keep `@org` for shared data.
- A pipeline saved with the old values (`org`, `team`, `user`) is refused when it is
  validated, started or published, with a message naming the scope word to write instead: `@org`
  for `org`, `@team` for `team`, `@me` for `user`. An empty scope is still taken, as `@org`. The old hidden `target` (another
  team's or person's database by id) is no setting any more and is refused by name; write
  `=team/<id>` for a team's database. Write the scope words; never write the old values or
  `target`.
- A self-hosted server without a database broker serves `rocketride_sql` and `rocketride_vector`
  from a SQLite file per scope and refuses `rocketride_graph` ("the graph door needs Postgres
  with Apache AGE; set RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN"). For a database of your own,
  use `db_postgres`, `postgres` (pgvector), `graph_neo4j` or `graph_falkordb` instead.
- The other fields (`table`, `collection`, `graph`, `db_description`, `allow_execute`, ...) are in
  `.rocketride/schema/<provider>.json`.

### Response Nodes

The `laneName` identifies the key in the JSON response returned to the client:

```json
"config": { "laneName": "answers" }
```

### Prompt Nodes

The `instructions` array defines the system prompt:

```json
"config": { "instructions": ["You are a helpful assistant. Use the provided context to answer questions."] }
```

### Agent Nodes

Agent config is flat: `instructions` and `max_waves` go directly in `config`:

```json
"config": { "instructions": ["You are a research assistant."], "max_waves": 10 }
```

`max_waves` applies to `agent_rocketride` only. `agent_crewai` and `agent_langchain` use `instructions` plus their own fields.

### Memory Nodes

`memory_internal` takes no config:

```json
"config": {}
```

**Only wire memory to `agent_rocketride`.** `agent_crewai` and `agent_langchain` do not have a memory port and cannot accept memory connections.

### No Placeholders: Where Values Go

Nothing fills a `${ROCKETRIDE_<NAME>}` placeholder. A `${...}` in a pipeline is ordinary text: neither the server, the engine nor a client fills it, and its setting takes it as it takes any other text (a setting that must be a number refuses it). The engine's `$ENV[...]` macro is refused at validate and every start. Stored org, team and user environment variables have been removed: nothing reads them, and the account calls that read or wrote them are refused. Write every value in one of three places:

```json
"config": {
  "instructions": ["Answer questions about our refund policy."]
}
```

- **A secret (API key, token, password, sign-in grant) is a field of the node's connection.** No node holds a secret in its settings. A node that needs one has a `credentials` block, and its config names a connection of that type: `"connection": "<name>"`. A run finds the name as the person's own connection, else their home team's, else the workspace's. Google and Microsoft 365 nodes take one connection type each (`google`, `microsoft`), in the ways of signing in the node takes (its `credentialModes`): the Google Workspace nodes a person's sign-in or a service account, the Microsoft 365 nodes a person's sign-in or an app registration (Excel the sign-in only), with the standard names `Google` and `Microsoft 365`, a sign-in signed in on the connection screen; Firestore, Cloud Storage and Vertex AI Vector Search a Google service account (`Google Service account`); the Gemini nodes a Gemini API key (`Google API key`). See ROCKETRIDE_PIPELINES.md "Connections".
- **Any other value is written in the node's setting:** model name, URL, collection, ids, paths, prompts. A setting the connection narrows (its `credentials.scopes`, such as `model` or Azure Blob Storage's `containers`) must hold a value the connection allows.
- **A value that should vary per request is a pipeline parameter:** a field the node marks `"param": true`, mapped in the pipeline's `parameters` and passed per call with `submit`/`pipe`/`send` params. Only a param field can be one, never a secret, never `connection`. A narrowed setting may be one: the node refuses a value its connection does not allow.

Never put a key in `.env` or any other file: validate's `credentials[]` reports, per node that takes a connection, whether it is `bound`, `unbound`, `insufficient` or `unchecked`, with a `reason` and a sentence.

**For MCP callers**: the `describe_component` function reports a node's connection
readiness in its `credentials` field. A node that takes a connection reports its `connectionType` (the
type) and `connectionName` (its standard name), and a status: `connected` (the
standard name finds an active connection of the type for the caller),
`not active` (it finds one that is disabled or needs signing in again),
`available` (it finds none: the user adds one in Settings > Agent Connections),
`unconfirmed` (a read failed) or `unavailable here` (this server does not serve
the type). Write `"connection": "<connectionName>"` in the node's config; the
`config` takes no key. `describe_component` returns no secret value, and no reply
proposes a placeholder: nothing fills a `${...}` in a pipeline.

---

## UI Layout (Optional)

The `ui` field is optional and is used by the graphic pipeline designer. When building pipelines programmatically, include `ui` with a `position` so the visual editor renders the pipeline with a clean layout, **do not leave all nodes at `x:0, y:0`**.

```json
"ui": {
  "position": { "x": 20, "y": 200 },
  "measured": { "width": 150, "height": 66 },
  "nodeType": "default",
  "formDataValid": true
}
```

### Layout Rules

- **Horizontal flow:** Position nodes left-to-right with ~220px horizontal spacing
- **Starting position:** Begin at `x:20, y:200`
- **Width:** 150px for all nodes
- **Node heights:**
  - Standard nodes (response, LLM, embedding, memory): **66**
  - Agent nodes (`agent_rocketride`, `agent_crewai`, `agent_langchain`): **86**
  - Tool nodes: **40**
  - Multi-lane nodes (vector DBs): **135**
- **Control-plane nodes go below their invoker:** LLM, tool, and memory nodes sit ~160px below the agent that controls them
- **Multi-agent tiers:** Sub-agents and their dependencies form vertical tiers below the parent agent

### Layout Example: Simple Agent Pipeline

```text
x:  20        240         460
    Chat  →  Agent   →  Response     y: 200
              |
         +----+----+
         |         |
        LLM      Memory              y: 360
```

```json
{ "id": "chat_1",            "ui": { "position": { "x": 20,  "y": 200 }, "measured": { "width": 150, "height": 66 } } },
{ "id": "agent_rocketride_1","ui": { "position": { "x": 240, "y": 200 }, "measured": { "width": 150, "height": 86 } } },
{ "id": "response_answers_1","ui": { "position": { "x": 460, "y": 200 }, "measured": { "width": 150, "height": 66 } } },
{ "id": "llm_openai_1",      "ui": { "position": { "x": 170, "y": 360 }, "measured": { "width": 150, "height": 66 } } },
{ "id": "memory_internal_1", "ui": { "position": { "x": 340, "y": 360 }, "measured": { "width": 150, "height": 66 } } }
```

### Layout Example: Parallel Agent Fan-Out

For multiple agents reading from the same chat source, stack them vertically with ~160px spacing, then converge into a single response node:

```text
x:  20        240         460
    Chat  →  Agent_1  →
          →  Agent_2  →  Response    y: 200, 360, 520...
          →  Agent_3  →
```

Space each parallel agent 160px apart on the y-axis. The response node sits at the vertical midpoint of all agents.

**Example layout for an agent pipeline:**

```text
  Chat (x:20, y:200)  →  Agent (x:240, y:200)  →  Response (x:460, y:200)
                              |
                   +----------+-----------+
                   |          |           |
                LLM (x:130  Tool (x:350  Memory (x:570
                    y:360)      y:360)       y:360)
```

---

## Component Selection Guide

### Choose a Source Component

| Need                                  | Use                | Client Method                                               |
| ------------------------------------- | ------------------ | ----------------------------------------------------------- |
| Chat/Q&A system                       | `chat`             | `client.chat()`                                             |
| Document uploads                      | `webhook`          | `client.send()`, `client.sendFiles()`                       |
| Drag & drop                           | `dropper`          | `client.sendFiles()`                                        |
| Local file system ingestion           | `filesys`          | None: reads the server's file system when the pipeline runs |
| Platform file-store ingestion         | `filestore_source` | None: reads the platform file store                         |
| Telegram bot (text/image/audio/video) | `telegram`         | None: messages arrive via the Telegram Bot API              |
| Host tools with no data flow          | `tools`            | None: transfers no data, exists only to host tool nodes     |

### Choose an LLM

| Priority      | Suggested Providers                     |
| ------------- | --------------------------------------- |
| Best quality  | `llm_openai`, `llm_anthropic`           |
| Speed         | `llm_openai`, `llm_gemini`, `llm_qwen`  |
| Cost          | `llm_mistral`, `llm_gemini`, `llm_qwen` |
| Local/Private | `llm_ollama`                            |
| Long context  | `llm_anthropic`                         |

### Choose a Vector Database

| Priority          | Suggested Providers         |
| ----------------- | --------------------------- |
| Easy setup        | `chroma`                    |
| Production        | `qdrant`, `pinecone`        |
| Existing Postgres | `postgres`                  |
| Hybrid search     | `weaviate`, `elasticsearch` |
| Large scale       | `milvus`                    |
| No setup, managed | `rocketride_vector`         |

---

## Transformation Chains

### Data Lane Chains

**Video to searchable text:**

```text
video → frame_grabber → image → accessibility_describe → text
```

**Audio to searchable text:**

```text
audio → audio_transcribe → text
```

**Text to LLM answer:**

```text
text → question → questions → llm → answers
```

**Document to vector storage (RAG ingest):**

```text
tags → parse → text → preprocessor_langchain → documents → embedding_transformer → documents → qdrant (stored)
```

In the flows below, `llm_anthropic` can take the place of `llm_openai` in the model step: both take `questions` and give `answers`. The model node then names an Anthropic connection (`"connection": "Anthropic"`): a name finds only a connection of the node's own type, so add an Anthropic connection by that name and validate the changed pipeline. `embedding_openai` is a separate node with its own OpenAI connection; `embedding_transformer` needs none.

**Question to RAG answer (simple):**

```text
questions → embedding_openai → questions → qdrant → questions → llm_openai → answers
```

**Question to RAG answer (with prompt node for context merging):**

```text
questions → embedding_openai → questions → qdrant → documents + questions → prompt → questions → llm_openai → answers
```

**Image OCR to searchable documents:**

```text
tags → parse → image → ocr → text → preprocessor_langchain → documents → embedding_transformer → documents → qdrant (stored)
```

**Text extraction with anonymization:**

```text
tags → parse → text → anonymize_text → text → response_text
```

**Document summarization (requires LLM via invoke):**

```text
tags → parse → text → summarization → text → response_text
    [controlled by summarization: llm]
```

**Structured data extraction (requires LLM via invoke):**

```text
tags → parse → text → extract_data → answers → response_answers
    [controlled by extract_data: llm]
```

### Agent + Control-Plane Chains

**Simple agent with tools:**

```text
questions → agent_rocketride → answers
    [controlled by agent: llm_openai, memory_internal, tool_http_request, tool_python]
```

**Agent with database tools:**

```text
questions → agent_rocketride → answers
    [controlled by agent: llm_openai, memory_internal, db_postgres, db_mysql, tool_chartjs]
```

**Multi-agent comparison (fan-out from single chat):**

```text
chat → agent_rocketride → response_answers (laneName: "Wave")
chat → agent_crewai → response_answers (laneName: "CrewAI")
chat → agent_langchain → response_answers (laneName: "LangChain")
    [all three agents share the same llm_openai and tool nodes via control]
```

**Hierarchical agents (agent as tool):**

```text
questions → agent_rocketride_1 → answers
    [controlled by agent_1: llm_openai_1, memory_1, agent_rocketride_2 (as tool)]
        [controlled by agent_2: llm_openai_2, memory_2, tool_http_request]
```

**Video ingestion + chat query (two pipelines, shared collection):**

Pipeline 1: Ingestion (no response node):

```text
dropper → video → frame_grabber → [images] → accessibility_describe → [text] → preprocessor_langchain → [documents] → embedding_openai → [documents] → qdrant (collection: "scenes")
```

Pipeline 2: Query:

```text
chat → [questions] → embedding_openai → [questions] → qdrant (collection: "scenes") → [prompt] → llm_openai → [answers] → response_answers
```

---

## Discovering Components

**List all available components:**

```text
client.getServices()        (local copy: .rocketride/services-catalog.json)
```

**Get detailed config for a specific component:**

```text
client.getService('{component_name}')   (local copy: .rocketride/schema/{component_name}.json)
```

**Find components by category:**
Filter the catalog entries where `classType` includes the desired category.

**Find what lanes a component supports:**
Check the `lanes` field in the catalog entry. Keys are input lanes, values are output lane arrays.

**Find what control-plane connections a component needs:**
Check the `invoke` field in the catalog entry. Each key is a `classType` with `min`/`max` constraints.

---

**Remember:** The connected server's catalog (`getServices()`, copied locally to `.rocketride/services-catalog.json`) is the authoritative source. Always consult it for the current list of components available on your connected server.
