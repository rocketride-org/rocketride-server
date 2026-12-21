---
title: Webhook Pipeline
sidebar_position: 2
description: "The simplest useful RocketRide pipeline: an HTTP endpoint that accepts a question, sends it to an LLM, and returns the answer. The hello world of RocketRide."
---

# Webhook Pipeline

The simplest useful pipeline: an HTTP endpoint that accepts a question, sends
it to an LLM, and returns the answer. This is the "hello world" of RocketRide —
a good starting point before adding vector stores, preprocessing, or agents.

## The pipeline

Save this as `chat.pipe`:

```json
{
  "schema": 2,
  "project_id": "webhook-example",
  "source": "source_1",
  "components": [
    {
      "id": "source_1",
      "provider": "rocketride.webhook",
      "config": {}
    },
    {
      "id": "llm_1",
      "provider": "rocketride.llm_openai",
      "config": {
        "model": "gpt-4o-mini"
      },
      "input": [
        { "lane": "questions", "from": "source_1" }
      ]
    },
    {
      "id": "target_1",
      "provider": "rocketride.response_answers",
      "config": {},
      "input": [
        { "lane": "answers", "from": "llm_1" }
      ]
    }
  ]
}
```

Three nodes, one connection each. The `webhook` source receives the request, the
`llm_openai` node answers it, and the `response_answers` target returns the result.

To answer with Claude, use this `llm_1` instead and choose an Anthropic
connection for it in place of the OpenAI one. Save and validate the edited
`chat.pipe` before you choose: until then, Agent Connections keeps the OpenAI
requirement it recorded for `llm_1` and refuses an Anthropic connection.

```json
{
  "id": "llm_1",
  "provider": "rocketride.llm_anthropic",
  "config": {
    "model": "claude-sonnet-4-6"
  },
  "input": [
    { "lane": "questions", "from": "source_1" }
  ]
}
```

## Start the pipeline

The OpenAI key is a connection, not part of the pipeline. Validate the pipeline
first. Validating records which connection each node needs, so the pipeline then
appears in Settings > Agent Connections:

```bash
# The key the CLI sends. Replace rr_local with the key your engine requires (its
# RR_APIKEY). A local engine started without a key accepts any non-empty value.
export ROCKETRIDE_APIKEY=rr_local

rocketride validate ./chat.pipe
```

The first `validate` reports the file as `invalid` and exits with status 1. It
names `llm_1` with `no OpenAI connection yet: create one` when you have no
OpenAI connection, or `no connection chosen` when you have one but have not
chosen it for this node. That is expected: it still records what the pipeline needs.

Open Settings > Agent Connections in the RocketRide VS Code extension or the
RocketRide web app (a local engine serves it at its own address, such as
`http://localhost:5565/` — open Settings from the sidebar footer), add an
OpenAI connection if you have none, and choose it for `llm_1` (for the Claude
variant, choose an Anthropic connection for `llm_1` instead). From code, use
`client.credentials.create()` and `client.credentials.choose()` (see
[Python](/clients/python/credentials) or
[TypeScript](/clients/typescript/credentials)). Validate again (it now reports
`valid`), then start it:

```bash
rocketride start --pipeline ./chat.pipe
```

Output:

```text
Starting pipeline from ./chat.pipe...
Pipeline started.
Token: =control/1234abcd...
Stop it with: rocketride stop --token =control/1234abcd...
```

`start` exits after it prints the token. The pipeline keeps running on the
engine until you stop it with that command. The token names this run for `stop`
and `upload`; it is not the pipeline's address and is never sent as a key.

## Send a question

A running webhook pipeline is reached on the engine's own port, at
`/webhook/<address>`. The address is `developerId.pipelineId.source` in one path
segment: the pipeline's `project_id` (`webhook-example`) and its source
(`source_1`), under your developer id. On a local engine the developer id is
`rocketride`, so this pipeline is `rocketride.webhook-example.source_1`; on
RocketRide Cloud it is your organization's. The request must carry an API key
as a bearer token, in the header only (a URL never carries a credential): on a
local engine, the key the engine requires, which is the `ROCKETRIDE_APIKEY` you
set for the CLI. A request without one is refused with 401. See
[Endpoint authentication](/operate/security#endpoint-authentication).

The LLM in this pipeline listens on the `questions` lane, so send the question
as `application/rocketride-question` with this JSON body. Plain text is not treated
as a question, so it gets no answer from this pipeline.

curl reads the key from your shell, not from `.env`. It is the `ROCKETRIDE_APIKEY`
you exported before `start`:

```bash
curl -X POST "http://localhost:5565/webhook/rocketride.webhook-example.source_1" \
  -H "Authorization: Bearer $ROCKETRIDE_APIKEY" \
  -H "Content-Type: application/rocketride-question" \
  -d '{"type":"question","questions":[{"text":"What is the capital of France?"}]}'
```

The reply is a JSON envelope. The `response_answers` node puts each answer in an
`answers` array under the object it was sent as (`body`). Shape, with other
fields left out:

```json
{
  "status": "OK",
  "data": {
    "objects": {
      "body": {
        "answers": ["The capital of France is Paris."],
        "status": "OK"
      }
    }
  }
}
```

### What a webhook call does

A webhook call is one HTTP request and one answer: the reply to the `POST`
carries the pipeline's result. A webhook call is not retried or deduplicated by RocketRide:
if your caller retries, the pipeline processes the body again. An error inside the
pipeline is reported in the body of that reply, not delivered later: the object
gets an `error` key and still has `"status": "OK"`, so check for `error`, not
`status`. A failed model call is different: the LLM node returns it as the
answer, a string that starts with `**LLM error**`, and the object has no
`error` key, so also check the answer text. Each
result list under `body` has one entry per result the response node collected.

### Parameters

The query string sets the pipeline's public parameters, the names its
`parameters` map exposes (an SDK caller passes the same names as `params`).
Every object the request sends runs with them. For a pipeline that exposes an
integer `maxEdge` and a list of text `tags`:

```bash
curl -X POST "http://localhost:5565/webhook/rocketride.photos.source_1?maxEdge=1024&tags=red&tags=blue" \
  -H "Authorization: Bearer $ROCKETRIDE_APIKEY" \
  -F "file=@photo.jpg"
```

- Each value is converted to the type its parameter declares. An integer or
  number parameter takes `5` or `0.25`; a boolean takes `true`, `false`, `1`,
  `0`, `yes`, `no`, `on` or `off` in any case; a text parameter keeps the
  value as sent (`?code=007` stays `007`).
- For a list parameter, repeat the key: `?tags=red&tags=blue` is
  `["red", "blue"]` and `?tags=red` is `["red"]`. Each item is converted to
  the list's item type the same way. Any other parameter takes its key once;
  a repeated key is refused.
- An empty value (`?flag=`) on an integer, number or boolean parameter sets
  nothing: the pipeline's configured value applies. On a text parameter it
  is the empty string, which the setting may refuse. Leave the key out to get
  the configured value.
- `teamId`, `runKind`, `auth` and `token` are not parameters. The address
  rides the path and the key the `Authorization` header; a request that
  carries one of these names is refused.

A refusal before the pipeline is reached (a reserved name, a repeated key on
a parameter that takes one value) answers `400` with `"status": "Error"` and
a message naming the parameter. A value the parameter does not accept (text
where it declares a number, a number out of its bounds, a name the pipeline
does not expose) fails the object instead: the object gets an `error` whose
`code` is `TASK_PARAM_REJECTED` and whose message names the parameter.

## Use the Chat UI variant

Swap `webhook` for `chat` to get a browser-based chat window instead of a raw
HTTP endpoint, no `curl` required:

```json
{ "id": "source_1", "provider": "rocketride.chat" }
```

Restart the pipeline. `start` does not print an address. You chat with it in
the Playground, the platform app `rocketride.playground`: press **Open in
Playground** on the chat node in the Builder and it opens beside the canvas,
bound to this pipeline's address. From a browser, open the signed-in deep link
on the engine's own address:

```text
http://localhost:5565/?appid=rocketride.playground&pipe=rocketride.webhook-example.source_1
```

Once the pipeline is published, anyone you share it with reaches the same chat
by signing in and opening
`?appid=rocketride.playground&pipe=<developerId>.webhook-example.source_1`.
No credential rides a URL, so the link is safe to pass on; webhook requests use
an `rr_` key in an `Authorization: Bearer` header.

## Add a system prompt

Give the LLM a persona by adding a `prompt` node:

```json
{
  "id": "prompt_1",
  "provider": "rocketride.prompt",
  "config": {
    "instructions": ["You are a helpful assistant that answers questions concisely."]
  },
  "input": [
    { "lane": "questions", "from": "source_1" }
  ]
}
```

Then wire `llm_1` to receive from `prompt_1` instead of `source_1`.

## Publish and share it

To serve the pipeline by address without keeping a dev `rocketride start` run
alive, deploy a version and publish it to yourself (`@me`) or a team
(`@<team>`):

```bash
rocketride deploy add ./chat.pipe --comment "v1"
rocketride deploy publish webhook-example 1 --team @me
```

Stop any dev run (`rocketride stop --token <token>`), then choose the node's
connection again for the published pipeline. Development runs use the agent
key `dev:webhook-example`, while a published pipeline resolves connections
under `<developerId>.webhook-example` (`rocketride.webhook-example` on a
local engine). Open **Settings > Agent Connections**, select the published
agent, and choose a connection for `llm_1` (to set a team-level choice,
choose a team-owned connection — personal connections cannot be chosen for a
team). From code, use `client.credentials.choose()` with the agent key from
`client.credentials.agents()`.

Once chosen, call the same webhook URL — the server starts the published
pipeline on the first request:

```bash
curl -X POST "http://localhost:5565/webhook/rocketride.webhook-example.source_1" \
  -H "Authorization: Bearer $ROCKETRIDE_APIKEY" \
  -H "Content-Type: application/rocketride-question" \
  -d '{"type":"question","questions":[{"text":"What is RocketRide?"}]}'
```

See [CLI reference: `deploy`](/connect/cli#deploy) for team targets,
versioning, and schedules.

## Next steps

- Add a [`qdrant`](/nodes/store_qdrant) store between source and LLM to build the full [RAG pipeline](/examples/rag-pipeline).
- Replace `llm_openai` with [`llm_anthropic`](/nodes/llm_anthropic) or [`llm_ollama`](/nodes/llm_ollama) — the rest of the pipeline is unchanged.
- See the [`llm_anthropic` node reference](/nodes/llm_anthropic) for its model options.
