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

Source node that serves a web-based chat interface. Users open the chat URL in a browser, type questions, and each submission flows through the pipeline as a questions lane. Results are returned in the chat window.

After the pipeline starts, the Project Log displays the chat URL and public authorization key.

**Lanes:**

| Lane in | Lane out    | Description                                               |
| ------- | ----------- | --------------------------------------------------------- |
| -       | questions   | Each message submitted via the chat UI becomes a question |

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

## Usage

1. Add a Chat source node to your pipeline.
2. Connect its questions output to a downstream node (e.g. an LLM or embedding node).
3. Press the play button on the Chat node to start it.
4. Click Chat now to open the chat interface, or use the URL shown in the Project Log.

## Troubleshooting

| Symptom | Cause | Fix |
| ------- | ----- | --- |
| Request URL is missing an http or https protocol | The Chat node started before the pipeline server was fully ready, or the node has no downstream connection. | Ensure at least one node is connected to the Chat questions output, then restart the pipeline. |
| Chat opens but responses are empty | The downstream LLM node is missing an API key or is misconfigured. | Open the LLM node settings and verify the API key and model selection. |
| Chat window does not open | Browser popup blocker prevented the window. | Copy the chat URL from the Project Log and open it manually. |

## Combining with other sources

A pipeline can have both a Chat and a Webhook source. Use Webhook for document ingestion and Chat for interactive Q&A. Both feed into the same downstream nodes and the pipeline routes data by lane type automatically.
