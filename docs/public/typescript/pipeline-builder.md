---
title: Pipeline Builder
sidebar_position: 16
---

# Pipeline Builder

Write a pipeline in code instead of on the canvas or by hand. `PipelineBuilder`
assembles the same `.pipe` the canvas saves, and it is derived from your
workspace's own catalog: every component, setting, lane and slot it accepts is
one that catalog declares, so it cannot offer a node your server does not run or
a setting a node does not have. Anything it refuses, it refuses with a sentence
that names what the catalog does declare.

## Import

```typescript
import { PipelineBuilder, BuilderError } from 'rocketride/pipeline-builder';
```

The builder ships on its own subpath, `rocketride/pipeline-builder`, not on the
main `rocketride` entry. It reads the catalog from disk, so it runs in Node only,
and the main entry is bundled for browsers, where there is no file system. Keeping
it on a subpath keeps `fs` out of every browser bundle that imports the client.

## Before you start: a synced catalog

The builder reads two things from the workspace's `.rocketride/` folder:

- `services-catalog.json`: the components the server offers, with their lanes and
  control slots.
- `schema/<provider>.json`: each component's definition, with the settings it
  takes and the ones a run may set as parameters.

`rocketride init` and `rocketride login` write both from the server you connect
to. The builder never talks to the server itself: it is synchronous and works
offline once the catalog is there. It reads the workspace in the current
directory unless you pass `{ workspace: '/path/to/workspace' }`.

A workspace with no catalog, or one whose schema files were written by an older
CLI and carry no settings, is refused with a `BuilderError` that says to run
`rocketride login` again; the builder never accepts a setting it cannot check.

## Build a pipeline

An agent that answers a question with Claude and mails the answer when the run
ends. Every name here is a component and setting the shipped nodes declare:

```typescript
import * as fs from 'fs';
import { PipelineBuilder } from 'rocketride/pipeline-builder';

const build = new PipelineBuilder('brief', { name: 'Research brief' });

const source = build.add('agent_source');
const agent = build.add('agent_rocketride', { max_waves: 8 }).reads('questions', source);
build.add('llm_anthropic', { model: 'claude-opus-5-5' }).serves('llm', agent);
build.add('memory_internal').serves('memory', agent);
build.add('response_answers').reads('answers', agent);
const mail = build.add('tool_gmail', { access: 'send' }).serves('onComplete', source);

build.expose('maxWaves', agent, 'max_waves');
build.expose('notifyEmail', mail, 'defaultTo', true);
build.startAt(source);

fs.writeFileSync('brief.pipe', build.toJSON());
```

Check the file with `rocketride validate brief.pipe`, or run the pipeline without
writing a file with `client.use({ pipeline: build.build() })` (see
[Running Pipelines](/clients/typescript/pipelines)). The LLM and Gmail nodes run
on [connections](/clients/typescript/credentials), not on keys in the pipeline.

What each call does:

- `add(provider, settings?, id?)` adds a component the catalog lists, with
  settings it declares, and returns it. Its id is numbered after the provider
  (`agent_rocketride_1`) unless you pass one. A refused `add` changes nothing, so
  you can correct the setting and add the same id again.
- `component.reads(lane, producer)` reads one output lane of another component
  (an `input` link). The producer must declare that lane, or declare `*`.
- `component.serves(slot, controller)` fills one of another component's control
  slots (a `control` link): an LLM serves an agent's `llm` slot, and the node that
  delivers a run's result serves the Agent source's `onComplete` slot. A node
  serves a delivery slot only if it declares the slot among its classes and
  implements the call of that name (Gmail declares `onComplete` and `onError`);
  the engine refuses a link to one that does not.
- `component.set(settings)` adds settings later.
- `expose(name, component, key, required?)` makes one setting a per-call
  parameter under a public name. `required` says a run must be given a value.
- `startAt(component)` names the source a run starts at; a pipeline with one
  source finds it by itself.
- `build()` returns the pipeline as an object; `toJSON()` returns the text of a
  `.pipe` file.
- `choices(classType?)` lists the components the workspace offers, for example
  `choices('llm')`.

Every component you pass to `reads`, `serves`, `expose` or `startAt` must come
from the same builder's `add()`; a component another builder made is refused.

## Settings

A setting is named the way a `.pipe` stores it: the last part of its schema path.
A selector, such as an LLM's `model`, keeps the settings of each choice in a block
named by that choice, and the builder takes the block the same way, nested:

```typescript
build.add('llm_openai', { model: 'custom', custom: { customModel: 'my-model' }, temperature: 0.2 });
```

## Parameters

A public name is letters, digits and `_` only. The setting is named by its full
schema path (`custom.customModel`), or by its last part when only one parameter of
the component ends that way. When several do, the builder refuses and names the
paths to choose from; it never picks one for you.

## Refusals

Every refusal is a `BuilderError` whose message names what the catalog declares
instead: an unknown component names the nearest listed ones, an unknown setting
names what the component takes, a wrong lane or slot names what the component
offers. The builder judges only what the catalog can; `rocketride validate`
remains the full check. The Python SDK's `PipelineBuilder` is the same surface,
with the same refusals ([Python guide](/clients/python/pipeline-builder)).
