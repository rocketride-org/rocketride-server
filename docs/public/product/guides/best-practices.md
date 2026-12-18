---
title: Best Practices
sidebar_position: 10
---

# Best Practices

Practical guidance for building reliable, maintainable RocketRide pipelines.

## Credential management

**Keep API keys out of `.pipe` files.**

A `.pipe` file is plain JSON, and anything written in it ends up in version
control. Most nodes that call a service (the LLM, embedding and vector store
nodes, among others) take their key from a connection: add each key once in
Settings > Agent Connections, where it is stored encrypted, and choose that
connection for the node. The pipeline itself names no key:

```json
{
  "provider": "rocketride.llm_openai",
  "config": {
    "model": "gpt-4o"
  }
}
```

A pipeline saved with an `apikey` in the config of a node that now takes its key
from a connection (such as `llm_openai` or `llm_anthropic`) is refused when it is
validated, started or published, naming `apikey` as a setting the node does not
declare: remove it from the file and choose a connection for the node.

A few nodes can sign in either with their own key field or with a connection
(for example `tool_n8n`'s `apiKey` and `telegram`'s `botToken`, chosen by the
node's `authMode`). In a pipeline you share, set `authMode` to `"connection"`,
leave the node's own key empty and choose an n8n or Telegram connection for the
node, never the key itself.

Nothing fills a `${ROCKETRIDE_...}` placeholder. A `${...}` in a pipeline is
ordinary text: nothing fills it, and its setting takes it as it takes any other
text (a setting that must be a number refuses it). Write every other value (model name, URL, collection,
prompt) in the node's settings. A value that should vary per request is a pipeline parameter,
passed with each call, and only for a field the node marks as one; never a
secret. Stored organization, team and user environment variables have been
removed: nothing reads them.

Connections resolve **per node**: a node gets only its connection (the one of your own you chose for it,
else your default for its type, else your home team's, else the workspace's), and nodes do not share
credential state.

## Choosing a preprocessor

The preprocessor splits documents into chunks before embedding. The right choice
depends on your content and latency budget:

| Preprocessor | Best for | Notes |
| --- | --- | --- |
| [`preprocessor_langchain`](/nodes/preprocessor_langchain) | Most text content | Fast, deterministic chunking by character or token count. Good default. |
| [`preprocessor_llm`](/nodes/preprocessor_llm) | Semantic coherence matters | Uses an LLM to split at meaningful boundaries. Slower and costs tokens; best for long-form prose where chunk boundaries affect retrieval quality. |
| [`preprocessor_code`](/nodes/preprocessor_code) | Source code | Splits at function and class boundaries. Do not use for prose. |

Start with `preprocessor_langchain` and a chunk size of 512–1024 tokens.
Only switch to `preprocessor_llm` if retrieval quality is measurably poor.

Chunk size affects both retrieval precision and embedding cost. Smaller chunks
retrieve more precisely but increase the number of embeddings to store and query.

## Selecting a memory node

`agent_rocketride` requires one memory node; use `memory_internal`. It holds
tool results while the agent answers one question and has no external
dependencies. It does not carry a conversation between messages: send the
earlier messages as history with each question. The options are compared in
[Advanced Agents](/guides/advanced-agents#memory-strategies).

## Agents vs. direct LLM calls

Use a **direct LLM node** (`llm_openai`, `llm_anthropic`, etc.) when:

- The task is a single-step transformation: summarise this text, classify this
  input, translate this sentence.
- The output schema is predictable.
- Latency is a concern — agents add at least one extra LLM round-trip.

Use an **agent node** (`agent_rocketride`, `agent_langchain`, etc.) when:

- The task requires deciding *which* tool to call based on the input.
- The task involves multiple steps that depend on intermediate results.
- You want the model to search, retrieve, compute, or call external APIs as part
  of answering a question.

A common mistake is wrapping a simple Q&A task in an agent "for flexibility."
Start with a direct LLM node; promote to an agent only when the task genuinely
requires tool use.

## Lane typing

Data in RocketRide flows through typed lanes. Wiring the wrong lane type is the
most common configuration error — the canonical lane table (what each lane
carries and which nodes accept it) lives on the
[Execution Model](/concepts/execution-model#lane-types) page.

**Common mistake:** wiring `text` to a node that expects `questions`. Text
arrives but the node waits for a question signal and never processes it. Check
the node's reference page (the **Lanes** table) when a node appears to receive
data but produces no output.

The VS Code extension highlights lane type mismatches in the canvas before you
run the pipeline.

## Related

- [Concepts: Execution Model](/concepts/execution-model): how lanes carry data.
- [Concepts: Agents & Tools](/concepts/agents-tools-skills): when agents are the right abstraction.
- [Concepts: Error Handling](/guides/error-handling): what happens when things go wrong.
- [Test your pipelines](/guides/testing-pipelines): structure, diff and behavior tests.
