# Example Pipeline Templates

Ready-to-use `.pipe` templates for common AI workflows. Open any template in the RocketRide VS Code extension to view it in the visual canvas builder, or run it programmatically with the Python or TypeScript SDK.

## Templates

### rag-pipeline.pipe

**Full RAG (Retrieval-Augmented Generation) system** with separate ingestion and query flows.

```
Ingestion:  webhook -> parse -> preprocessor -> embedding -> Qdrant
Query:      chat -> embedding -> Qdrant -> prompt -> LLM -> response
```

- Ingests documents via webhook, chunks text, embeds with miniLM, and stores in Qdrant
- Answers questions by embedding the query, retrieving relevant documents, and generating an answer with GPT-6.2 Sol
- Uses the prompt node to merge retrieved context with the user's question

The file has two source components, so it names the one that starts by default: `"source": "chat_1"`, the query flow. To run the ingestion flow instead, name its source when you start the pipeline: `client.use(filepath='rag-pipeline.pipe', source='webhook_1')` in Python, or `client.use({ filepath: 'rag-pipeline.pipe', source: 'webhook_1' })` in TypeScript. Ingest documents first, or the query flow has nothing to retrieve.

**Required connections:** the file names two connections, `OpenAI` (the LLM node) and `Qdrant` (the two Qdrant nodes), and holds no key, server or token. In Settings > Agent Connections, add an OpenAI connection named `OpenAI` and a Qdrant connection named `Qdrant` that allows the collection the file names (`documents`); a team or workspace admin may add them for a team or the workspace instead. A run finds each name as yours, then your home team's, then the workspace's. The collection is written in, never a `${...}` placeholder.

---

### llm-benchmark.pipe

**Compare three LLM providers side-by-side** using parallel agent fan-out.

```
chat -> agent (OpenAI)    ->
chat -> agent (Anthropic)  -> response (all answers)
chat -> agent (Gemini)     ->
```

- Sends the same question to three agents, each backed by a different LLM provider
- All answers are collected into a single response for comparison
- Uses RocketRide, CrewAI, and LangChain agent frameworks

**Required connections:** the three LLM nodes hold no key and name `OpenAI`, `Anthropic` and `Google API key` (a Google connection in its API key mode): have a connection of each type by that name in Settings > Agent Connections.

---

### document-processor.pipe

**Document processing pipeline** with OCR, named entity recognition, and PII anonymization.

```
webhook -> parse -> OCR (images) -> NER -> anonymize -> response
```

- Accepts documents via webhook and parses all content types
- Runs OCR on extracted images to recover text
- Identifies named entities with NER
- Anonymizes PII (names, addresses, etc.) before returning the cleaned text

**Required connections:** None (uses local models)

---

### agent-workflow.pipe

**Multi-agent pipeline** with hierarchical tool use and a research sub-agent.

```
chat -> orchestrator agent -> response
           |
    +------+------+------+
    |      |      |      |
   LLM  Memory  HTTP  Python
                  |
            research agent (sub-agent as tool)
                  |
           +------+------+
           |      |      |
          LLM  Memory  HTTP
```

- An orchestrator agent coordinates tools and delegates to a research sub-agent
- The research sub-agent uses HTTP requests to gather web information
- Each agent has its own LLM and memory for independent reasoning
- The orchestrator uses GPT-6.2 Sol; the research agent uses Claude

**Required connections:** the two LLM nodes hold no key: the orchestrator's names `OpenAI` and the research agent's names `Anthropic`. Have a connection of each type by that name in Settings > Agent Connections. The HTTP nodes take none (their `authType` is `none`).

### n8n-roundtrip.pipe

**Call an n8n workflow from a RocketRide pipeline** (pairs with `n8n-call-rocketride.workflow.json`).

```text
webhook -> tool_n8n (triggers n8n workflow "rocketride-demo") -> response
```

- Lane input is POSTed to the n8n workflow's webhook; the workflow's response flows downstream
- Import the companion `n8n-call-rocketride.workflow.json` into n8n for the other half of an RR→n8n→RR round-trip
- See the [n8n integration guide](../docs/public/product/connect/n8n.md) for setup, activation, and Docker-reachability notes

**Configure:** the `tool_n8n` node names an n8n connection, `"connection": "n8n"`: add one named `n8n` in Settings > Agent Connections. The connection holds your n8n instance's URL (e.g. `http://localhost:5678`), the public API key (used only for async mode / listing) and the webhook credential, if the workflow's webhook takes one.

The [`n8n/`](n8n/) subfolder has runnable test pipes covering every mode — `n8n-fanout.pipe` (sync + async + sequential), `n8n-agent.pipe` (agent calls n8n as a tool), and `n8n-roundtrip.pipe` + `n8n-roundtrip-target.pipe` (the full RR→n8n→RR loop).

`n8n-agent.pipe` also has an LLM node (`llm_openai`), which names an OpenAI connection, `"connection": "OpenAI"`: have one by that name before you start it. Without one the run stops with `TASK_AUTH_REQUIRED` (`no OpenAI connection called "OpenAI" is available to you`).

---

### agent-llamaindex.pipe

**Single-agent pipeline** using the LlamaIndex agent framework, backed by Claude.

```text
chat -> LlamaIndex agent -> response
              |
        +-----+-----+
        |           |
       LLM        HTTP
     (Claude)    (tool)
```

- A LlamaIndex ReAct agent answers questions, calling the HTTP request tool when it helps
- Backed by Anthropic's Claude (Sonnet 5.5) via the `llm` control channel

**Required connection:** the LLM node holds no key and names `Anthropic`: have an Anthropic connection by that name in Settings > Agent Connections. The HTTP tool takes none.

---

### rocketride-vector-agent.pipe

**Knowledge-base agent** on RocketRide Cloud: an agent answers questions about the documents in the organization's managed vector store (`@org` by default) through the store's read tools.

```text
chat -> RocketRide agent -> response
              |
        +-----+-----+
        |           |
       LLM      rocketride_vector
     (Claude)      (tools)
```

- The store node's "Expose as tools" setting is on, which is what offers its functions to the agent; it is off by default on the managed store
- With tools exposed, `list_documents` and `get` can enumerate and read the whole organization-wide (`@org`) `knowledge_base` collection through the pipeline, so give the pipeline's chat key only to callers who may read every document in it (or set the store node's `scope` to `@team` or `@me` to narrow it); otherwise leave the setting off
- The agent lists the stored documents (`list_documents`, one entry per document with its parent path and chunk count; `objdir` is the older map of parent paths to one object id each), reads one back (`get`, which reports an unknown or trashed object id as a failure), reports the store's statistics (`stats`, with the row count and the number of active documents) and searches by meaning (`search`; the template wires the `embedding_transformer` miniLM profile as the node's Embedding setting so the tool can embed the query)
- `upsert`, `delete`, `soft_delete` and `restore` are offered to the agent only when the store node's "Allow writes through tools" setting is on; it is off in this template, so asked to delete, the agent reports that it has no delete tool
- The store uses the organization's RocketRide cloud database (`@org`, the node's default scope; set `scope` to `@team` or `@me` for a team or personal database), so the template runs on RocketRide Cloud or on a self-hosted engine with a database broker; on a local engine use `store_postgres` with your own PostgreSQL instead
- Seed the store first through a pipeline that writes to the node's `documents` lane using the same embedding model as the queries: the template's `miniLM` profile uses `sentence-transformers/multi-qa-MiniLM-L6-cos-v1`. For an existing store, change the template's embedding profile to match the model that produced its stored vectors, then ask the agent about what is there

**Required connection:** the LLM node holds no key and names `Anthropic`: have an Anthropic connection by that name in Settings > Agent Connections.

---

### rocketride-vector-explorer.pipe

**Store browser with uploads** on one RocketRide vector collection, `explorer`, in your own database: your RocketRide cloud database, or a SQLite file on the server's disk when the server is self-hosted without a database broker.

```text
Browse:  tools   -> rocketride_vector (tools on, writes allowed)
Upload:  dropper -> parse -> preprocessor -> embedding -> the same rocketride_vector
```

- An app calls the store's functions with `client.tool` on node `rrvector_1`: `stats`, `list_documents`, `objdir` and `get` read; `upsert`, `delete`, `soft_delete` and `restore` write. With "Allow writes through tools" off, the four write functions are not offered and a call to one fails with `No handler found for tool`
- **Where the data lives:** the store node's Database setting (`scope`) is `@me`, so each caller reads and writes the `explorer` table of their own RocketRide database, never another person's. On a team or organization deployment run with no caller there is no person, so `@me` is refused. The node's own default is `@org`, one database shared by the whole organization
- **Who can read and change it:** `list_documents` and `get` together return every document in the collection, and writes are allowed, so whoever can call this pipeline as you can read, change and delete all of it
- **Sharing and isolation:** any other pipeline or app you run that names the same collection in the same database shares it; give a pipeline its own collection name to keep its documents apart. To share the documents with others, set `scope` to `@org`, or to one team by name (`@Development`) or ID (`=team/<team id>`): the pipelines of its other members can then read and change the same table. `@team` is each caller's own default team, so it shares the documents only between people whose default team is the same. Changing the scope does not move documents
- For the number of documents, read `document_count` from `stats`; `count` is table rows, one of them the store's own
- Upload with `client.sendFiles` (TypeScript) or `client.send_files` (Python) to the `dropper_1` source. A document is known by the name sent, and a file sent again under the same name replaces the document, unless no text is found in it (an empty file, for example): nothing is written then and the old content stays
- To keep folders, put them in the name. In TypeScript, name the `File` `docs/sub/notes.txt`. Python sends only the last part of a path, so two `notes.txt` from different folders replace each other; name it yourself: `('docs/sub/notes.txt', {'name': 'docs/sub/notes.txt'})`
- `search` is in the tool list but does not work here: it needs an embedding provider on the store node, and this template has none
- `"source": "tools_1"` starts the browse flow by default; name `dropper_1` to start the upload flow
- Asking questions about the documents is not part of this template

**Required connections:** None (uses a local embedding model)

---

### slack-agent.pipe

**Slack-connected agent** that can post messages, list channels, and read channel history.

```text
chat -> agent (RocketRide Wave) -> response
                 |
          +------+------+
          |      |      |
         LLM  Memory  Slack (tool)
```

- The agent acts on your Slack workspace via the `slack.*` tools: `message_post` (channel or thread), `channels_list`, `channel_history`, and `check_connection`
- Ask it to announce a result in a channel, or to summarize recent discussion before answering
- The bot must be invited to any channel it should post to or read (`/invite @your-bot`); see the [tool_slack README](../nodes/src/nodes/tool_slack/README.md) for the app setup and required scopes
- The Slack node names a **Slack bot connection**, `"connection": "Slack bot"`: add one by that name in Settings > Agent Connections with the app's bot token (`xoxb-...`, scopes `chat:write`, `channels:read`, `channels:history`); the pipe holds no token
- For zero-scope, post-only setups, the connection may hold a Slack incoming-webhook URL (`https://hooks.slack.com/services/...`) instead of a bot token: the URL is itself a secret, so it is a field of the connection, never of the node

**Required connections:** an Anthropic connection named `Anthropic` for the LLM node, and a Slack bot connection named `Slack bot` for the Slack node (Settings > Agent Connections)

### guild-agent.pipe

**Run a governed [Guild.ai](https://www.guild.ai/) agent as a pipeline step.**

```text
chat -> Guild.ai -> response
```

- Sends the chat input to the agent configured on the node, waits for the Guild session to finish, and emits its answer
- Deterministic: the step runs the agent exactly once, no prompt tuning
- Each run starts a billed Guild session. On timeout the step raises but does **not** cancel the session on Guild's side (it keeps running and billing), so re-running the pipeline starts a new one — raise the node's session timeout rather than re-running a slow session
- See the [tool_guild README](../nodes/src/nodes/tool_guild/README.md) for creating a Guild trigger API key

**Configure:** replace the written `agent` value (`your-agent`) with your Guild agent. The node holds no key and no workspace: it names a Guild connection, `"connection": "Guild"`; add one by that name, holding your Guild workspace owner, workspace and trigger API key, in Settings > Agent Connections.

### guild-delegate-agent.pipe

**A RocketRide agent that delegates actions to a governed Guild.ai agent.**

```text
chat -> agent (RocketRide Wave) -> response
                 |
          +------+------+
          |      |      |
         LLM  Memory  Guild.ai (tool)
```

- The agent answers directly, but delegates actions on governed systems to Guild by calling `tool_guild_1.run_agent`
- Guild's runtime injects credentials, so the delegated agent acts without the pipeline ever holding the raw keys
- Each `run_agent` call starts a billed, non-idempotent Guild session; the instructions tell the agent to call it once and not retry blindly

**Configure:** replace the Guild node's written `agent` value with your own. The LLM node names `Anthropic` and the Guild node names `Guild`: in Settings > Agent Connections, have an Anthropic connection and a Guild connection (holding your Guild workspace owner, workspace and trigger API key) by those names.

### tool-pipe-nested.pipe and tool-pipe-diamond.pipe

**Agents that call other pipelines as tools**: nested (an inner agent pipeline behind a tool), and diamond-shaped (a tool pipeline whose input splits into two prompt branches that join into one LLM call).

The LLM nodes are `llm_openai_api` on a local Ollama server, and hold no key or URL. Before running either file:

- add an **OpenAI-compatible server** connection named `OpenAI-compatible server` in Settings > Agent Connections, with Ollama's OpenAI API base as its URL (`http://localhost:11434/v1`) and any placeholder text as its key (Ollama takes none, but the connection asks for one);
- the files' LLM nodes name it (`"connection": "OpenAI-compatible server"`), and it must allow the model they write (a new connection allows every model). A run whose name finds no connection is refused (`TASK_AUTH_REQUIRED`);
- run them where the RocketRide server allows private addresses, since `localhost` is one.

**Model:** the LLM nodes write `llama3.1` as their model; to run another model your Ollama server has pulled, change it in each LLM node's settings.

### agent-templates/

**Six runnable agent templates** (support-triage, review-loop, research-assistant, nightly-report, booking, lead-qualification) and a shared `run.py` that runs any of them.

- Run a template with `python run.py <template>.pipe "<message>"` from the `agent-templates/` folder
- See the [agent templates guide](https://docs.rocketride.ai/examples/agent-templates/) for what each template does

The `llm_anthropic` nodes hold no key: each names `"connection": "Anthropic"`. Add an **Anthropic** connection named `Anthropic` in Settings > Agent Connections (VS Code extension or web app) once, then run `rocketride validate <template>.pipe`: it exits 0 when the name finds the connection, and prints `connection: llm_1: no Anthropic connection called "Anthropic" is available to you` when it does not. Every template that names `Anthropic` uses the same connection.

## Getting Started

1. Copy a template to your project directory
2. Add the connections the template names (each node's `"connection"`) in Settings > Agent Connections, under those names, and replace any written value it tells you to (your `.env` holds only the client's own `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY`; no pipeline reads a variable)
3. Open the `.pipe` file in VS Code with the RocketRide extension, or run it with the SDK:

**Python:**
```python
from rocketride import RocketRideClient

client = RocketRideClient()
await client.connect()
result = await client.use(filepath='rag-pipeline.pipe')
```

**TypeScript:**
```typescript
import { RocketRideClient } from 'rocketride';

const client = new RocketRideClient();
await client.connect();
const result = await client.use({ filepath: 'rag-pipeline.pipe' });
```

See the [Pipelines guide](../docs/agents/context/ROCKETRIDE_PIPELINES.md) and [Component Reference](../docs/agents/context/ROCKETRIDE_COMPONENT_REFERENCE.md) for detailed documentation.

## Guides

- [Semantic pipeline diff](pipe-diff-example.md) — a raw `git diff` next to `rocketride diff` on the same edit to `rag-pipeline.pipe`, plus the PR-comment recipe.
