---
title: Agent
description: "Agent source node: a caller or a schedule sends it a prompt, the pipeline answers, and a node on onComplete or onError delivers the result."
date: 2026-12-10
sidebar_position: 5
---

<head>
  <title>Agent - RocketRide Documentation</title>
</head>

## What it does

The entry point of an agent. Whoever starts a run sends the prompt with it, the
pipeline answers, and the answer goes back to the caller — or to wherever the
node on `onComplete` delivers it.

The prompt **rides the start, never this node's configuration**. That is the
whole point: a published agent is one shared artifact, and every team that runs
it asks its own question. A caller sends the prompt as the run's payload, and a
schedule stores its own; both arrive on the lanes below exactly as a webhook's
body does. The node has no prompt field, so there is nothing for one team's
question to sit in.

What the pipeline's `parameters` map is for is everything BESIDE the question —
the address an answer is delivered to, the model, a topic filter — targeting
the nodes that read them:

```json
"parameters": { "notifyEmail": { "target": "mail_1.defaultTo", "required": true } }
```

Those names and values appear in the schedule screen, in the Playground's
parameter form and on the command line, and the delivery envelope carries them
by public name.

**Two ways in, one pipeline.** `sourceKind` is `dispatched`: the start carries
the work. A caller dispatches one (the CLI, the Playground, an SDK call) and a
schedule fires its own, each with its own parameter values. So "research the AI
industry every weekday at 07:00 and mail me the brief" and "research IBM's Q4
right now" are the same deployed pipeline, run twice with different
parameters. A `request` source takes no schedule, and a `scan` source takes no
caller's payload; this kind takes both.

**Engines are still shared by shape.** A dispatched source is caller-driven, so
every control of one shape shares one engine and a repeated firing pays no
process start. Configuration stays per control: it rides the control's first
open.

**Delivery is wired on the canvas, not held by the agent.** Connect a node that
declares `onComplete` or `onError` to that slot and this source invokes the
node's call of the same name itself, after the run, over the same pipe. The
call is not a tool, so no model sees it or can decide to send mail in the
middle of a run.

**Lanes:**

| Lane in | Lane out    | Description                                              |
| ------- | ----------- | -------------------------------------------------------- |
| -       | `questions` | The start's payload as a question, for an agent or LLM   |
| -       | `text`      | The start's payload as text                              |

## Connections

| Connection   | Required | Description                                                                              |
| ------------ | -------- | ---------------------------------------------------------------------------------------- |
| `onComplete` | no       | One node's `onComplete` call, invoked with `{params, results}` once the run has produced its output |
| `onError`    | no       | One node's `onError` call, invoked with `{params, error}` instead, when the object failed or a node threw |

A node that can be wired to a slot declares it among its classes (Gmail:
`"classType": ["tool", "onComplete", "onError"]`) and implements the call of
that name, `onComplete(envelope)` or `onError(envelope)`; a node may declare
both slots or only one. The engine refuses a pipeline that wires a node to a
slot it does not declare. The call is reached only through the slot's
connection, not a tool: no model sees it in a tool listing or can call it. The
envelope carries the run's resolved parameters **by public name**, so the node
reads the address it needs out of one argument and this source needs to know
nothing about any node's argument shape:

```jsonc
// onComplete
{ "params": { "notifyEmail": "me@example.com" }, "results": { ... } }
// onError
{ "params": { "notifyEmail": "me@example.com" }, "error": { "code": 1, "message": "..." } }
```

`params` holds only the values the run was given for the pipeline's public
parameters. The prompt is the start's payload, not a parameter, so it is not in
the envelope.

The declared class and the call of the same name are the whole contract, and
it is not configurable: a node becomes connectable to a slot by declaring it
and implementing its call. Whatever else a delivery needs — a subject
line, a channel, the recipient — is that node's own configuration, or a
parameter of the pipeline, which the envelope's `params` carries.

The slot is invoked between the pipe's flush pass and its close pass: every
node has finished producing output and none has released what it holds yet. An
`onError` delivery therefore reports a failure that a node raised during the
run, not merely one of its own.

## Example

A research agent, run on demand and on a schedule. The question is the start's
payload and the recipient is a parameter, so one deployment serves every caller.

```json
{
  "components": [
    {
      "id": "source_1",
      "provider": "agent_source",
      "config": { "hideForm": true, "mode": "Source", "type": "agent_source" }
    },
    {
      "id": "agent_1",
      "provider": "agent_rocketride",
      "config": { "max_waves": 8 },
      "input": [{ "lane": "questions", "from": "source_1" }]
    },
    {
      "id": "llm_1",
      "provider": "llm_anthropic",
      "config": { "model": "claude-opus-5-5" },
      "control": [{ "classType": "llm", "from": "agent_1" }]
    },
    {
      "id": "memory_1",
      "provider": "memory_internal",
      "config": {},
      "control": [{ "classType": "memory", "from": "agent_1" }]
    },
    {
      "id": "mail_1",
      "provider": "tool_gmail",
      "config": { "authType": "user", "access": "send" },
      "control": [
        { "classType": "onComplete", "from": "source_1" },
        { "classType": "onError", "from": "source_1" }
      ]
    },
    {
      "id": "target_1",
      "provider": "response_answers",
      "config": {},
      "input": [{ "lane": "answers", "from": "agent_1" }]
    }
  ],
  "parameters": {
    "notifyEmail": { "target": "mail_1.defaultTo", "required": true }
  },
  "source": "source_1",
  "project_id": "researchBrief",
  "viewport": { "x": 0, "y": 0, "zoom": 1 },
  "schema": 2,
  "version": 1
}
```

A control link is declared by the node being CONTROLLED, naming its
controller: `mail_1` declares that `source_1` invokes it on `onComplete` and on
`onError`, and `llm_1` declares that `agent_1` drives it. The same pipeline
ships as `examples/research-brief.pipe`.

Run it now with your own question and recipient
(`rocketride agent ask <address> "..." --param notifyEmail=me@example.com`), or
give the deployment a weekday-morning schedule with its own stored question and
parameter values; `mail_1` delivers once the answer exists, either way.

## Related

- [Chat](/nodes/webhook/chat) takes questions typed in the Playground, one at a time, and takes no schedule.
- [Webhook](/nodes/webhook/webhook) takes the same questions from another program over HTTP.

## Configuration

None. The prompt is the start's and the delivery contract is the `onComplete` /
`onError` call of the node on each slot, so there is nothing left for this node
to hold.
