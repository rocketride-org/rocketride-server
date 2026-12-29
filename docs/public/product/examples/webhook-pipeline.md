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
        "connection": "OpenAI",
        "model": "gpt-6.1-terra"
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

Three nodes, wired in a line. The `webhook` source receives the request, the
`llm_openai` node answers it, and the `response_answers` target returns the result.
The `llm_openai` node names the connection it runs on, `OpenAI`, in its config.

To answer with Claude, use this `llm_1` instead. It names an Anthropic connection
called `Anthropic`. In the pipeline file:

```json
{
  "id": "llm_1",
  "provider": "rocketride.llm_anthropic",
  "config": {
    "connection": "Anthropic",
    "model": "claude-sonnet-5-5"
  },
  "input": [
    { "lane": "questions", "from": "source_1" }
  ]
}
```

## Start the pipeline

The OpenAI key is not part of the pipeline. `llm_1` names a connection called
`OpenAI`, and you, your home team or your workspace must have an OpenAI
connection by that name: add one in Settings > Agent Connections if none is there
(for the Claude variant, an Anthropic connection called `Anthropic`). The run
uses yours if you have one, else your home team's, else the workspace's. Validate
the pipeline first:

```bash
# The key the CLI sends. Replace rr_local with the key your engine requires (its
# RR_APIKEY). A local engine started without a key accepts any non-empty value.
export ROCKETRIDE_APIKEY=rr_local

rocketride validate ./chat.pipe
```

When the name finds no connection you may use, `validate` reports the file as
`invalid`, exits with status 1, and names the node:
`connection: llm_1: no OpenAI connection called "OpenAI" is available to you`.
Add the connection in Settings > Agent Connections (in the RocketRide VS Code
extension or the RocketRide web app; a local engine serves the web app at its
own address, such as `http://localhost:5565/`, with Settings in the sidebar
footer), validate again (it reports `valid`), then start it:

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
as a bearer token, `Authorization: Bearer rr_...`, in the header only (a URL never
carries a credential): on RocketRide Cloud, your `rr_` key; on a local engine, the
key the engine was started with (`RR_APIKEY`), which is also the
`ROCKETRIDE_APIKEY` you set for the CLI. A request without one is refused with 401.
A query string that names `auth`, `token`, `teamId` or `runKind` is refused with
HTTP 400; any other query-string name is passed to the pipeline as a per-call
parameter. See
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
pipeline is reported in the body of that reply, not delivered later: the reply is
`200`, the object gets an `error` key and its `status` can be `"OK"` or
`"Error"`, so check for `error`, not `status`. A failed model call is different:
the LLM node returns it as the answer, a string that starts with `**LLM error**`,
and the object has no `error` key, so also check the answer text. Each
result list under `body` has one entry per result the response node collected.

### When a call is refused

A call the server refuses answers `400` (other fields left out here):

```json
{
  "status": "Error",
  "error": {
    "message": "Your pipeline is not running ('rocketride.webhook-example.source_1'; tried @spec, @me)",
    "code": "TASK_NOT_REGISTERED"
  }
}
```

- `error.code` says why: no such pipeline (`TASK_NOT_REGISTERED`), one you may
  not call (`TASK_PERMISSION_DENIED`), a plan or credits that do not cover it
  (`SUBSCRIPTION_REQUIRED`, `OUT_OF_CREDITS`), an engine that could not serve it
  (`TASK_ENGINE_UNAVAILABLE`, `TASK_ENGINE_START_FAILED`).
- A `400` whose `error` has a `code` means no node received any of the body, so
  sending it again processes nothing twice. It can help after
  `TASK_ENGINE_UNAVAILABLE`, `TASK_ENGINE_START_FAILED`, `TASK_STOPPED` or
  `TASK_COMPLETED`; the other codes need something changed first.
- A form is refused this way only when every part was. Otherwise it answers
  `200`, and each part that failed has its own `error`.
- Two refusals stay `200` with the `error` on the object: a parameter value the
  pipeline does not accept (`TASK_PARAM_REJECTED`), and one without a `code`.
- A form that is broken or over a limit, and an unsupported packing, also answer
  `400`.
- A raw body sent without a length (in chunks or with gzip) that grows past
  250 MiB, as sent or once unpacked, answers `413`; nothing ran.
- A form, with or without a question part, that comes to more than 250 MiB in
  all, its files included (as sent and, with gzip, once unpacked too), answers
  `413` as soon as it passes that; the rest is not read and nothing ran. Send a
  larger file alone as the request's body.
- In a form with files, a question part sent as a file part may be at most
  4 MiB: a larger one answers `413` before any of it is read, and nothing is
  stored or run. One sent as a plain field (no filename) may be at most 1 MiB,
  as any field: a larger one answers `400`. Send the images, audio and video as
  file parts of the form, not inside the question.
- When the endpoint answers before a body sent in chunks has all arrived, the
  answer carries `Connection: close` and the rest is not read. The rest of a
  body with a length is read, so its sender gets the answer.
- The refused objects are also listed under `data.objects`.

### Large, typed and compressed bodies

A JSON or question body, or a form part with a filename, reaches a pipeline that
reads JSON or questions as one value of up to 250 MB, whatever chunks it is sent
in. So send one JSON document per request: several in one body are no valid JSON.

A form part with a filename is sent on under its own type. So is a part without
one when its type is a question, JSON (an object or an array), an image (but not
SVG, which is text), audio, video, PDF or `lane/<name>`. Any other part without a
filename is sent on as plain text, unless its type is not a text type and its
bytes are not text. A part without a filename that names no charset is read in
the one the form's own `Content-Type` names.

A body sent with `Content-Encoding: gzip` is unpacked as it arrives. It is
stopped once more than 1 MiB, and more than 100 times the bytes received so far,
has come out, and a form once it has come to more than 250 MiB (`413`). A form sent with
gzip is also stopped once the parts it holds in memory (parts without a filename,
and files of up to 1 MiB) come to more than 16 MiB, and any gzip body once its
zero padding and empty members come to more than 64 KiB. A raw body sent
with gzip or without a length (in chunks) reaches the pipeline once all of it has
arrived, with its real size. Such a body may be at most 250 MiB, as sent and once
unpacked: a larger one answers `413` and nothing runs. It is also read whole before a missing pipeline,
a lack of access to it or of credits is found, since the open that checks them
needs its size; a key limited to other endpoints is refused before. Send a large
body unpacked, with its `Content-Length`: it goes on as it arrives, and a refusal
is answered as soon as the open is refused. A gzip body that is
damaged, cut short or stopped is never taken for a whole one, and nothing runs
on it: a raw body answers `200` with the `error` on the object; a form answers
`400`.

Another known packing (`br`, `zstd`, `deflate`, `zip` and the like) is refused
with `400`, also when the header is there by mistake and the body is plain. To
store a `.gz` file as it is, send it without the header.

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

Stop any dev run (`rocketride stop --token <token>`). The published pipeline
finds `llm_1`'s connection by the name it names, `OpenAI`, as the dev run did. A
run with no person behind it, such as a webhook call, starts at the level the
pipeline was published on: published to `@me`, your own `OpenAI` connection
serves it; published to a team, add a team or workspace connection of that name
in **Settings > Agent Connections**.

Once published, call the same webhook URL — the server starts the published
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
