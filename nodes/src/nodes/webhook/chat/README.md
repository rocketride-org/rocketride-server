---
title: Chat
description: "Chat source node: serves a browser chat page where each message becomes a question in the pipeline and the results come back in the chat window."
date: 2026-04-09
sidebar_position: 1
---

<head>
  <title>Chat - RocketRide Documentation</title>
</head>

## What it does

Source node that serves a web-based chat interface. Users open the chat URL in a browser, type questions, and each submission flows through the pipeline as a `questions` lane. Results are returned in the chat window.

After the pipeline starts, the Project Log displays the chat URL and public authorization key.

**Lanes:**

| Lane in | Lane out    | Description                                               |
| ------- | ----------- | --------------------------------------------------------- |
| -       | `questions` | Each message submitted via the chat UI becomes a question |

## Example

A chat page backed by an LLM. Each message becomes a `questions` record, the LLM
answers it, and `response_answers` sends the answer back to the chat window.

```json
{
  "project_id": "chat-example",
  "source": "source_1",
  "components": [
    { "id": "source_1", "provider": "chat", "config": {} },
    {
      "id": "llm_1",
      "provider": "llm_openai",
      "config": { "profile": "openai-4o-mini" },
      "input": [{ "lane": "questions", "from": "source_1" }]
    },
    {
      "id": "target_1",
      "provider": "response_answers",
      "config": {},
      "input": [{ "lane": "answers", "from": "llm_1" }]
    }
  ]
}
```

The OpenAI key is a connection, not part of the pipeline: choose an OpenAI
connection for `llm_1` in Settings > Agent Connections. Start the pipeline,
then open the chat URL that the Project Log shows. Treat that
URL and its authorization key as credentials. The
[Webhook Pipeline](/examples/webhook-pipeline) example covers which key to use.

## Related

- [Webhook](/nodes/webhook/webhook) takes the same questions from another program over HTTP instead of a browser page.
- [Webhook Pipeline](/examples/webhook-pipeline) shows the question-to-answer pipeline in full.

## Configuration

None. The chat URL and authorization key are generated automatically when the pipeline starts.
