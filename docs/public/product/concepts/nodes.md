---
title: Nodes
sidebar_position: 3
description: A pipeline is a graph and nodes are its vertices. Each node does one job, such as calling a model, embedding text, or querying a vector store.
---

# Nodes

A [pipeline](/concepts/pipelines) is a graph, and **nodes** are its vertices.
Every node is one component that does one job: call a model, embed text, query a
vector store, parse a document, run a tool. You assemble nodes into a pipeline;
the [engine](/concepts/runtime-engine) runs them.

## Anatomy of a node

Each node in a `.pipe` file is an object with a stable identity and a behaviour:

- **`id`**: a unique name for this node within the pipeline (e.g. `llm_1`).
- **`provider`**: what the node _is_, by its full name: the publisher's
  namespace, a dot, and the node's name (e.g. `rocketride.llm_openai`,
  `rocketride.qdrant`, `rocketride.webhook`; `rocketride` is the namespace of
  every node RocketRide ships).
  The provider determines the node's behaviour and which lanes it supports.
- **`config`**: provider-specific settings: API keys, models,
  collection names, instructions. Swapping a provider or model is a config edit,
  not a code change.
- **`input`**: the data lanes this node consumes and the nodes they come from.

```json
{ "id": "llm_1", "provider": "rocketride.llm_openai", "config": { "model": "gpt-5.2" }, "input": [{ "lane": "questions", "from": "qdrant_1" }] }
```

## Class types

Every provider belongs to a **class type** that describes the kind of work it
does. The class type also governs how the node is wired: data nodes connect
through lanes, while `agent`, `tool`, `llm`, and `memory` nodes participate in
control connections (see [Agents & tools](/concepts/agents-tools-skills)).

> source · data · text · image · audio · video · embedding · llm · store ·
> database · graph · tool · agent · memory · guard · rerank · search ·
> infrastructure · target · preprocessor

The list is not exhaustive — new class types are added as the catalog grows.

## Connectors

**Connectors** are the nodes at the edges of the graph, the ones that read from
or write to the world outside the pipeline:

- **Sources** bring data in: a `webhook` that receives a request, a `chat`
  source that streams a conversation, a file or database reader.
- **Targets** send results out: a `response` node that returns data to the
  caller, or a node that writes to a store or external system.

Everything between a source and a target (embedding, retrieval, LLM calls,
preprocessing) transforms data as it flows through.

## Swap providers, keep the pipeline

Because behaviour lives in `provider` + `config`, you can often change _which_
LLM or vector store a pipeline uses without touching its shape — as long as the
new provider has a compatible contract (same class type, supported lanes, and
control connections). Point an `llm` node at a different provider, or repoint a
`store` node at a different collection, and the surrounding graph is unchanged;
swapping to a provider with a different contract can change required config,
lanes, or control connections. Always [validate](/reference/pipeline-reference) the
pipeline after changing a provider.

## The catalog

Every available provider (LLM providers, vector
databases, OCR, NER, PII anonymization, transcription, and web tools) is
documented with its config, inputs, and outputs in
**[Nodes](/nodes)**.

## Removed in 4.0

These providers and engine modes from 3.x were removed in 4.0. Nothing rewrites
or renames them automatically — validate, publish, and start refuse any pipeline
that still names them as an unknown provider:

- **`remote` and `remote_server` nodes**: removed. They forwarded a pipeline's
  work to a remote host. Call a published pipeline by its address instead with
  `submit(name=...)` (or over the HTTP/WebSocket doors).
- **`autopipe` and `vectorizer`** (and the non-pipeline task stacks `INDEX`,
  `SOURCE_INDEX`, `INSTANCE`, and `TRANSFORM`): removed. Everything runs as a
  pipeline; rewrite any caller or pipeline that used those providers or modes as
  a standard pipeline.

## Next steps

- [Nodes](/nodes): every provider and its schema.
- [Agents & tools](/concepts/agents-tools-skills): the control-plane nodes.
- [Execution model](/concepts/execution-model): how lanes carry data between
  nodes.
- [Pipeline JSON reference](/reference/pipeline-reference): every field of a node.
