---
title: Best Practices
description: "Practical guidance for reliable RocketRide pipelines: keeping keys out of .pipe files, choosing preprocessors and memory, and lane typing."
sidebar_position: 10
---

# Best Practices

Practical guidance for building reliable, maintainable RocketRide pipelines.

## Credential management

**Keep API keys out of `.pipe` files.**

A `.pipe` file is plain JSON, and anything written in it ends up in version
control. A node that calls a service (the LLM, embedding and vector store nodes,
n8n, Telegram, among others) takes its key from a **connection**: add each key
once in Settings > Agent Connections, where it is stored encrypted, and the node
names that connection in its config. In the pipeline file, the node holds the
connection's name and no key:

```json
{
  "provider": "rocketride.llm_openai",
  "config": {
    "connection": "OpenAI",
    "model": "gpt-6.2-sol"
  }
}
```

The person who runs the pipeline, their home team or their workspace must have a
connection of the node's type by that name. Use the type's standard name
(`OpenAI`, `Anthropic`, `Qdrant`) unless you have a reason not to: it is the name
the connection screen offers, so a pipeline you share finds the connection most
people already have.

A pipeline that still holds a key in a node's settings (such as an `apikey` on
`llm_openai`) is refused when it is validated, started or published, naming the
setting as one the node does not declare: remove it from the file and name a
connection instead.

A node whose other mode needs no secret (a request with no auth, a database with
authentication off) takes a connection only in its connection mode: for example
`tool_http_request` with `"authType": "connection"`. In any other mode it names
none, and a `connection` key there is refused.

Nothing fills a `${ROCKETRIDE_...}` placeholder. A `${...}` in a pipeline is
ordinary text: nothing fills it, and its setting takes it as it takes any other
text (a setting that must be a number refuses it). Write every other value (model name, URL, collection,
prompt) in the node's settings. A value that should vary per request is a pipeline parameter,
passed with each call, and only for a field the node marks as one; never a
secret. No organization, team or user environment variable is read by a run.

Each node gets only the connection it names (found as yours, else your home
team's, else the workspace's), within what that connection allows, and nodes do
not share credential state. Give a connection only what its nodes need: list the
models, collections or databases it may reach rather than allowing all.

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
