---
title: Chat
description: "Chat source node: each message typed in the Playground becomes a question in the pipeline, and the results come back in the Playground."
date: 2026-04-09
sidebar_position: 1
---

<head>
  <title>Chat - RocketRide Documentation</title>
</head>

## What it does

Source node for chat. Users type questions in the Playground, and each submission flows through the pipeline as a `questions` lane. Results are returned in the Playground.

The node shows an **Open in Playground** button that opens the Playground on this source. If the pipeline is stopped, pressing it starts the run.

**Lanes:**

| Lane in | Lane out    | Description                                               |
| ------- | ----------- | --------------------------------------------------------- |
| -       | `questions` | Each message submitted via the chat UI becomes a question |

## Example

A chat backed by an LLM. Each message becomes a `questions` record, the LLM
answers it, and `response_answers` sends the answer back to the Playground.

```json
{
  "schema": 2,
  "project_id": "chat-example",
  "source": "source_1",
  "components": [
    { "id": "source_1", "provider": "rocketride.chat", "config": {} },
    {
      "id": "llm_1",
      "provider": "rocketride.llm_openai",
      "config": { "connection": "OpenAI", "model": "gpt-4o-mini" },
      "input": [{ "lane": "questions", "from": "source_1" }]
    },
    {
      "id": "target_1",
      "provider": "rocketride.response_answers",
      "config": {},
      "input": [{ "lane": "answers", "from": "llm_1" }]
    }
  ]
}
```

The OpenAI key is a connection, not part of the pipeline: `llm_1` names the
connection `OpenAI`, which you add in Settings > Agent Connections. Start the pipeline,
then click **Open in Playground** and type a question.

## Related

- [Webhook](/nodes/webhook/webhook) takes the same questions from another program over HTTP instead of the Playground.
- [Webhook Pipeline](/examples/webhook-pipeline) shows the question-to-answer pipeline in full.

## Configuration

None.
