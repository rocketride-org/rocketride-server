---
title: Webhook
date: 2026-04-09
sidebar_position: 1
description: "Webhook source node: exposes an HTTP POST endpoint so external tools and services can send files or data for a running pipeline to process."
---

<head>
  <title>Webhook - RocketRide Documentation</title>
</head>

## What it does

Source node that exposes an HTTP POST endpoint. External tools, scripts, or services send files or data to the URL, triggering the pipeline to process the uploaded content.

The Endpoint Info panel shows the webhook URL, `/webhook/{developerId.pipelineId.source}` on the engine. Callers send a key in the header only, `Authorization: Bearer <key>`: an account key or a key scoped to this endpoint, minted from the panel, or on a self-hosted engine the engine's `RR_APIKEY` value. A request without a valid key gets 401. A query string that names `auth`, `token`, `teamId` or `runKind` is refused; other query-string names are per-call parameters.

**Lanes:**

| Lane in | Lane out                                  | Description                         |
| ------- | ----------------------------------------- | ----------------------------------- |
| -       | `tags`, `text`, `json`, `audio`, `video`, `image`, `questions` | Data received from the HTTP request, on the lane that matches its content type (the canvas labels `tags` as Data) |

The content type picks the lane only when a node reads that lane. Otherwise the body falls back to `text` (JSON, NDJSON, XML or YAML, plus any `+json` or `+xml` type, when a node reads `text` and none reads `tags`) or to `tags`. A `Content-Type` of `lane/<name>` (for example `lane/questions`) selects that lane directly, with no reader check and no fallback. If no node reads the lane chosen, the request still answers `200 OK` but nothing processes it, so connect a node to the lane you send.

## Example

A webhook that sends each incoming question to an LLM and returns the answer. The
[Webhook Pipeline](/examples/webhook-pipeline) walkthrough runs this end to end,
including the request you send to the endpoint. The OpenAI key is a connection,
not part of the pipeline: `llm_1` names the connection `OpenAI`, which you add in
Settings > Agent Connections.

```json
{
  "schema": 2,
  "project_id": "webhook-example",
  "source": "source_1",
  "components": [
    { "id": "source_1", "provider": "rocketride.webhook", "config": {} },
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

## Call it

With the pipeline above running, send a question to its address with the API key in the header. Replace `rocketride` with your developer id; the address is `developerId.pipelineId.source`.

```bash
curl -X POST "http://localhost:5565/webhook/rocketride.webhook-example.source_1" \
  -H "Authorization: Bearer $ROCKETRIDE_APIKEY" \
  -H "Content-Type: application/rocketride-question" \
  -d '{"type":"question","questions":[{"text":"What is the capital of France?"}]}'
```

The status codes, the retry rules and the rest of the request are on [Call it over HTTP](/nodes/webhook#call-it-over-http) and in the [Webhook Pipeline](/examples/webhook-pipeline) walkthrough.

## Choosing between the webhook sources

| You want | Use |
| -------- | --- |
| Another program to POST files or data | **Webhook** (this page) |
| People to type questions in a browser | [Chat](/nodes/webhook/chat) |
| People to drop files in a browser | [Drag & Drop](/nodes/webhook/dropper) |
| A client to call tools directly, with no data lanes | [Tools](/nodes/webhook/tools) |

## Configuration

None. The endpoint URL is generated automatically and shown in the Endpoint Info panel. Callers send the key as `Authorization: Bearer <key>`: on RocketRide Cloud an `rr_` account key or endpoint key, on a self-hosted engine the engine's `RR_APIKEY` value.
