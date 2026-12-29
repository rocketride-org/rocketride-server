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
- **`config`**: provider-specific settings: models, collection names,
  instructions, and, for a node that reaches an outside service, the name of the
  connection it runs on. Swapping a provider or model is a config edit, not a
  code change. A config never holds an API key, token or password.
- **`input`**: the data lanes this node consumes and the nodes they come from.

In a pipeline file:

```json
{ "id": "llm_1", "provider": "rocketride.llm_openai", "config": { "connection": "OpenAI", "model": "gpt-5.5" }, "input": [{ "lane": "questions", "from": "qdrant_1" }] }
```

## Connections

A node that reaches an outside service (a model provider, a vector store, a
database) runs on a **connection**: a named set of fields, the secret ones
sealed in the server's keyring, owned by a person, a team or the workspace. The
node names it with `"connection": "<name>"`, by convention the first key of its
config, as `llm_1` does above.

- The person who runs the pipeline, or their home team, or their workspace, must
  have a connection of the node's type by that name. A run looks the name up in
  that order and uses the first it finds. A connection it finds that is disabled,
  needs signing in again, or does not allow what the node asks for refuses the
  run; the next level is not tried.
- Each type has a **standard name**, its label made a name: `OpenAI`,
  `Anthropic`, `Qdrant`. The connection screen offers it when a connection is
  added, and the builder writes it into a newly dropped node when a connection of
  that name is available.
- The name is never a parameter: no caller can choose it per request.
- A node that needs a connection and names none is refused at run time, and
  publishing it is refused.
- A connection may narrow some of the node's settings: which models, which
  collections, which databases. The node screen offers only what the connection
  allows, and the node refuses anything else.

See [Agent Connections](/concepts/how-agents-run#agent-connections) for adding and
sharing connections, and the SDK pages
([Python](/clients/python/credentials), [TypeScript](/clients/typescript/credentials))
for the calls.

## For node authors

A node that takes a connection declares its type in its `services.json`, in a
`credentials` block. In the node's `services.json`:

```jsonc
"credentials": {
    "type": "anthropic",
    "label": "Anthropic",
    "description": "The Anthropic API, with an API key.",
    "properties": ["llm_anthropic.apikey"],
    "scopes": [{ "field": "model" }]
}
```

- `properties` are the connection's fields. `scopes` names which of the node's
  own root settings a connection may narrow (here `model`); it holds no allowed
  values. The connection holds those, in the keyring, as a map such as
  `{ "model": ["claude-haiku-5-5", "claude-sonnet-5-5"] }`.
- A node whose other mode needs no secret at all (a database with
  authentication off, a request with no auth) keeps a selector with that mode
  and the connection mode, and its block's `when` names the connection mode:
  `"when": { "authType": ["connection"] }`. The node takes a connection only
  while that holds.
- A root setting, group, or selector choice with properties named `connection`
  is refused when the service loads. A secret setting outside the connection is
  refused.
- A stored pipeline that still holds a value in a removed setting is refused,
  naming the setting as an unknown key.

The node reads its connection in code:

```python
creds = self.server.credentials('anthropic')  # in beginGlobal; blocks one round trip
creds.fields['apikey']  # the connection's fields by short name
creds.require('model', model)  # raises CredentialRefused, code 'not_allowed'
creds.allows('model', model)  # True or False
creds.only('database')  # the one value allowed, or None
creds.scopes, creds.name, creds.level  # the map, the connection's name, 'user' | 'team' | 'org'
```

`require` refuses with `<connection name> (<whose>) does not allow <value>`, where
`<whose>` is `yours`, `your team's` or `the organization's`. A list value is
allowed when every member is. The model nodes check in their shared base class
(`ai.common.chat.ChatBase`); the one comparison is `ai.common.scopes.allows`. Unit
tests start a node on a stand-in server:
`rocketlib.testing.credentials.StandInServer(grants, scopes=None, names=None)`.

### Deprecated settings and choices

In a node's `services.json`, `"deprecated": true` may sit on a field
(`{ "name": "legacyMode", "type": "boolean", "deprecated": true }`, or on an
override `{ "base": ..., "deprecated": true }`), a group, a selector branch
(`"claude-opus-4-1": { "title": "Claude Opus 4.1", "deprecated": true, "properties": [...] }`)
or a list choice, as a third member (`["echo", "Echo", { "deprecated": true }]`).

It keeps working where it is already used and is not offered:

- a form hides a deprecated field unless a value is stored for it, and then marks
  it "(deprecated)";
- a dropdown or checkbox list does not offer a deprecated choice;
- it is never a default: a deprecated declared default gives way to the first
  choice that is not deprecated (the engine orders a selector's branches
  alphabetically);
- a deprecated field is never required;
- validation gives a warning, never an error: `<Title> is deprecated`, or
  `<Title>: "<choice title>" is deprecated`. Save, Play, a run and a request
  accept it.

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
lanes, or control connections. A provider of another connection type names a
connection of that type: swapping `llm_openai` for `llm_anthropic` changes
`"connection": "OpenAI"` to `"connection": "Anthropic"`. Always
[validate](/reference/pipeline-reference) the pipeline after changing a provider.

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
