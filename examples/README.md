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
- Answers questions by embedding the query, retrieving relevant documents, and generating an answer with GPT-4o
- Uses the prompt node to merge retrieved context with the user's question

The file has two source components, so it names the one that starts by default: `"source": "chat_1"`, the query flow. To run the ingestion flow instead, name its source when you start the pipeline: `client.use(filepath='rag-pipeline.pipe', source='webhook_1')` in Python, or `client.use({ filepath: 'rag-pipeline.pipe', source: 'webhook_1' })` in TypeScript. Ingest documents first, or the query flow has nothing to retrieve.

**Required connections:** the LLM node holds no key: choose an OpenAI connection for it in Settings > Agent Connections. The Qdrant server and its key are not in the file either: add a Qdrant connection that lists the collection the file names (`documents`), and choose it for the two Qdrant nodes, in Settings > Agent Connections. The collection is written in, never a `${...}` placeholder: it is the connection's scope, the same for everyone who runs the file.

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

**Required connections:** the three LLM nodes hold no key: choose an OpenAI, an Anthropic and a Gemini connection for them in Settings > Agent Connections.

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
- The orchestrator uses GPT-4o; the research agent uses Claude

**Required connections:** the two LLM nodes hold no key: choose an OpenAI connection for the orchestrator's and an Anthropic connection for the research agent's in Settings > Agent Connections.

### n8n-roundtrip.pipe

**Call an n8n workflow from a RocketRide pipeline** (pairs with `n8n-call-rocketride.workflow.json`).

```text
webhook -> tool_n8n (triggers n8n workflow "rocketride-demo") -> response
```

- Lane input is POSTed to the n8n workflow's webhook; the workflow's response flows downstream
- Import the companion `n8n-call-rocketride.workflow.json` into n8n for the other half of an RR→n8n→RR round-trip
- See the [n8n integration guide](../docs/public/product/connect/n8n.md) for setup, activation, and Docker-reachability notes

**Configure:** the `tool_n8n` node signs in with an n8n connection (`authMode: "connection"`): create or choose one in Settings > Agent Connections and choose it for the node. The connection holds your n8n instance's URL (e.g. `http://localhost:5678`), the public API key (used only for async mode / listing) and the webhook credential, if the workflow's webhook takes one.

The [`n8n/`](n8n/) subfolder has runnable test pipes covering every mode — `n8n-fanout.pipe` (sync + async + sequential), `n8n-agent.pipe` (agent calls n8n as a tool), and `n8n-roundtrip.pipe` + `n8n-roundtrip-target.pipe` (the full RR→n8n→RR loop).

`n8n-agent.pipe` also has an LLM node (`llm_openai`), which takes its key from a connection too: before you start it, create or choose an OpenAI connection in Settings > Agent Connections and choose it for that node. Without one the run stops with `TASK_AUTH_REQUIRED`.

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
- Backed by Anthropic's Claude (Sonnet 4.6) via the `llm` control channel

**Required connection:** the LLM node holds no key: choose an Anthropic connection for it in Settings > Agent Connections.

---

### rocketride-vector-agent.pipe

**Knowledge-base agent** on RocketRide Cloud: an agent answers questions about the documents in the team's managed vector store through the store's read tools.

```text
chat -> RocketRide agent -> response
              |
        +-----+-----+
        |           |
       LLM      rocketride_vector
     (Claude)      (tools)
```

- The store node's "Expose as tools" setting is on, which is what offers its functions to the agent; it is off by default on the managed store
- With tools exposed, `list_documents` and `get` can enumerate and read the whole `knowledge_base` collection through the pipeline, so give the pipeline's chat key only to callers who may read every document in it; otherwise leave the setting off
- The agent lists the stored documents (`list_documents`, one entry per document with its parent path and chunk count; `objdir` is the older map of parent paths to one object id each), reads one back (`get`, which reports an unknown or trashed object id as a failure), reports the store's statistics (`stats`, with the row count and the number of active documents) and searches by meaning (`search`; the template wires the `embedding_transformer` miniLM profile as the node's Embedding setting so the tool can embed the query)
- `upsert`, `delete`, `soft_delete` and `restore` are offered to the agent only when the store node's "Allow writes through tools" setting is on; it is off in this template, so asked to delete, the agent reports that it has no delete tool
- The store is the team's RocketRide cloud database, so the template runs on RocketRide Cloud or on a self-hosted engine with a database broker; on a local engine use `store_postgres` with your own PostgreSQL instead
- Seed the store first through a pipeline that writes to the node's `documents` lane using the same embedding model as the queries: the template's `miniLM` profile uses `sentence-transformers/multi-qa-MiniLM-L6-cos-v1`. For an existing store, change the template's embedding profile to match the model that produced its stored vectors, then ask the agent about what is there

**Required connection:** the LLM node holds no key: choose an Anthropic connection for it in Settings > Agent Connections.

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
- Bot mode (the default, `webhookUrl` empty) runs on a **Slack connection**: add one in Settings > Agent Connections with the app's bot token (`xoxb-...`, scopes `chat:write`, `channels:read`, `channels:history`) and choose it for the Slack node; the pipe holds no token
- For zero-scope, post-only setups, write the Slack incoming-webhook URL (`https://hooks.slack.com/services/...`) in the node's `webhookUrl` instead; webhook mode needs no connection, but the URL is itself a secret, so prefer bot mode for a pipe you share

**Required connections:** an Anthropic connection chosen for the LLM node, and a Slack connection chosen for the Slack node in bot mode (Settings > Agent Connections)

### guild-agent.pipe

**Run a governed [Guild.ai](https://www.guild.ai/) agent as a pipeline step.**

```text
chat -> Guild.ai -> response
```

- Sends the chat input to the agent configured on the node, waits for the Guild session to finish, and emits its answer
- Deterministic: the step runs the agent exactly once, no prompt tuning
- Each run starts a billed Guild session. On timeout the step raises but does **not** cancel the session on Guild's side (it keeps running and billing), so re-running the pipeline starts a new one — raise the node's session timeout rather than re-running a slow session
- See the [tool_guild README](../nodes/src/nodes/tool_guild/README.md) for creating a Guild trigger API key

**Configure:** replace the written `owner`, `workspace` and `agent` values (`your-guild-owner`, `your-workspace`, `your-agent`) with your Guild owner, workspace and agent. The node's key id and secret stay empty: add a Guild connection holding the trigger API key in Settings > Agent Connections and choose it for the node.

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

**Configure:** replace the Guild node's written `owner`, `workspace` and `agent` values with your own, and leave its key id and secret empty. In Settings > Agent Connections, choose an Anthropic connection for the LLM node and a Guild connection holding the trigger API key for the Guild node.

### tool-pipe-nested.pipe and tool-pipe-diamond.pipe

**Agents that call other pipelines as tools**: nested (an inner agent pipeline behind a tool), and diamond-shaped (a tool pipeline whose input splits into two prompt branches that join into one LLM call).

The LLM nodes are `llm_openai_api` on a local Ollama server, and hold no key or URL. Before running either file:

- add an **OpenAI-compatible** connection in Settings > Agent Connections, with Ollama's OpenAI API base as its URL (`http://localhost:11434/v1`) and any placeholder text as its key (Ollama takes none, but the connection needs one for now);
- choose it for the files' LLM nodes. A run whose node has no connection chosen is refused (`TASK_AUTH_REQUIRED`);
- run them where the RocketRide server allows private addresses, since `localhost` is one.

**Model:** the LLM nodes write `llama3.1` as their model; to run another model your Ollama server has pulled, change it in each LLM node's settings.

### research-brief.pipe

**An agent that answers now and every morning** — one deployment, two doors.

```
agent (source) -> agent_rocketride -> response (answers)
                      |  llm (Claude), memory, Exa search
                  onComplete / onError -> Gmail (onComplete / onError calls)
```

- The **Agent** source (`sourceKind: dispatched`) takes the question with the
  start: a question sent with `client.submit(name='<address>', ...)` (below) or
  `rocketride agent ask <address> "..."` asks it now, and a schedule's fire asks
  the one the deployment stores. Nothing on the canvas differs between the two.
  The agent reads the `questions` lane, so the call sends a `Question` as
  `application/rocketride-question`: a plain string goes as `text/plain`, which
  no node here reads.
- **Gmail is on the delivery slots, not in the toolbox.** It is wired to
  `onComplete` and `onError`, which it declares among its classes, so the
  source invokes its `onComplete` or `onError` call itself after the run, over
  the same pipe. Neither call is a tool: each is reached only through its
  slot's connection, so the model never sees it and cannot decide to send mail
  mid-run.
- **`notifyEmail` is a required parameter** targeting `tool_gmail_1.defaultTo`:
  one published pipeline, one stored address per subscriber. The model, the
  tool list and the wave limit stay the publisher's.
- `require_tool_call` makes the run search before it answers; the brief is
  told to cite a link per claim.

**Required connections:** a Google connection with the `send` tier for
`tool_gmail_1`, an Anthropic connection for `llm_anthropic_1` and an Exa
connection for `tool_exa_search_1`, chosen in Settings > Agent Connections.

**Ask it now** (Python). The call carries its own `notifyEmail`: the values the
deployment stores are written by a schedule's fire and `deploy.run`, not by a
`submit`.

```python
from rocketride.schema import Question

question = Question()
question.addQuestion('Research IBM Q4 and cite sources.')
answer = await client.submit(
    name='acme.researchBrief',
    data=question.model_dump_json(),
    mimetype='application/rocketride-question',
    params={'notifyEmail': 'briefs@example.com'},
)
```

**Ask it every weekday at 07:00**, with the question and the address stored on
the deployment:

```python
await client.deploy.set_source_config(
    'researchBrief',
    'agent_1',
    '=team/team-1',
    payload='Research current trends in the AI industry and write a one-page brief with sources.',
    params={'notifyEmail': 'briefs@example.com'},
)
await client.deploy.set_schedule('researchBrief', 'agent_1', '0 7 * * 1-5', '=team/team-1')
```

**Try the stored brief off-schedule**, or ask one question once without storing
it:

```python
await client.deploy.run('researchBrief', 'agent_1', '=team/team-1')
await client.deploy.run('researchBrief', 'agent_1', '=team/team-1', payload="Research IBM's Q4.")
```

`deploy.run` answers when the run STARTED: the brief arrives by mail, and the
run's events carry its progress.

---

### agent-templates/

**Six runnable agent templates** (support-triage, review-loop, research-assistant, nightly-report, booking, lead-qualification) and a shared `run.py` that runs any of them.

- Run a template with `python run.py <template>.pipe "<message>"` from the `agent-templates/` folder
- See the [agent templates guide](https://docs.rocketride.ai/examples/agent-templates/) for what each template does

The `llm_anthropic` nodes hold no key. Run `rocketride validate <template>.pipe` first: it reports that `llm_1` needs a connection and exits 1, which is expected, and lists the template in Settings > Agent Connections (VS Code extension or web app). Add an **Anthropic** connection there, choose it for `llm_1` and validate again. Do this for each template you run: the choice is kept per template.

## Getting Started

1. Copy a template to your project directory
2. Add the connections the template names in Settings > Agent Connections, choose them for its nodes, and replace any written value it tells you to (your `.env` holds only the client's own `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY`; no pipeline reads a variable)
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
