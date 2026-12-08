---
title: Chat
description: "Chat source node: serves a web chat page where each message becomes a question in the pipeline, and the answers come back in the chat window."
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

A chat backed by an LLM. Each message becomes a `questions` record, the LLM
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
      "config": {
        "profile": "openai-4o-mini",
        "apikey": "${ROCKETRIDE_OPENAI_API_KEY}"
      },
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

Set `ROCKETRIDE_OPENAI_API_KEY` in your environment (or put the key in the
node's `apikey` field), start the pipeline, then open the chat URL from the
Project Log and type a question.

## Related

- [Webhook](/nodes/webhook/webhook) takes the same questions from another program over HTTP instead of a browser page.
- [Webhook Pipeline](/examples/webhook-pipeline) shows the question-to-answer pipeline in full.

## Configuration

None. The chat URL and authorization key are generated automatically when the pipeline starts.
