---
title: Pipelines
sidebar_position: 1
description: "A pipeline is the unit of work in RocketRide: a directed graph of components that move and transform data, authored as .pipe files (JSON) and run by the engine."
---

# Pipelines

A **pipeline** is the unit of work in RocketRide: a directed graph of components
that move and transform data. Pipelines are authored as `.pipe` files (JSON) and
executed by the engine.

## Components and providers

Each node in the graph is a **component** with a unique `id` and a `provider`
that determines its behaviour (for example `webhook`, `response`, or an LLM
provider). Provider-specific settings live in the component's `config`.

See the [Nodes](/nodes) catalog for every available provider.

## Data lanes vs. invoke connections

Components are wired together two ways:

- **Data lanes**: a typed channel (e.g. `questions` → `answers`) carrying data
  from one component to the next. Declared as input connections.
- **Invoke (control) connections**: a component calls another by class type
  (e.g. an agent invoking an `llm`), rather than streaming data through a lane.

## The `.pipe` JSON shape

A `.pipe` file is JSON conforming to the pipeline schema. Workspace discovery
recognizes only `.pipe` files (`.rrpipe` and `*.pipe.json` are ignored; rename
`*.pipe.json` files to `.pipe` for discovery; direct SDK `filepath` loading
reads whatever path you pass), and a pipeline's store listing lives in its root
`store` block. The
full field-by-field reference is generated from the schema source and published
at [Pipeline JSON reference](/reference/pipeline-reference).

## Minimal example

```json
{
  "schema": 2,
  "project_id": "minimal-example",
  "components": [
    { "id": "in", "provider": "rocketride.webhook", "config": { "mode": "Source" } },
    {
      "id": "out",
      "provider": "rocketride.response_questions",
      "config": { "laneName": "questions" },
      "input": [{ "lane": "questions", "from": "in" }]
    }
  ],
  "source": "in"
}
```

## Next steps

- [Quickstart](/quickstart): run your first pipeline.
- [Pipeline JSON reference](/reference/pipeline-reference): every field.
- [Nodes](/nodes): the component catalog.
