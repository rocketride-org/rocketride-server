---
title: Hello Engine
sidebar_position: 0
description: "The smallest RocketRide pipeline: a webhook that returns the text you send. Runs on a local engine with no model, no provider key and no external service."
---

# Hello Engine

The smallest pipeline that runs on a fresh local engine: a webhook receives text
and a response node returns it. It calls no model and no external service, so it
needs no provider key and no Agent Connections. Run it first to check that your
engine, your client and your request all work before you add a model.

## The pipeline

Save this as `hello-engine.pipe` (the same file is `examples/hello-engine.pipe`
in the repository):

```json
{
  "schema": 2,
  "project_id": "hello-engine",
  "source": "source_1",
  "components": [
    { "id": "source_1", "provider": "rocketride.webhook", "config": {} },
    {
      "id": "response_1",
      "provider": "rocketride.response_text",
      "config": {},
      "input": [{ "lane": "text", "from": "source_1" }]
    }
  ]
}
```

Two nodes. The [`webhook`](/nodes/webhook/webhook) source puts a text body on
the `text` lane, and the [`response_text`](/nodes/response) node returns what it
reads there under the `text` key.

## Start a local engine

Start the engine with Docker as shown in
[Self-host with Docker](/operate/self-hosting/docker). That command sets
`RR_APIKEY=rr_local`: the key the engine requires from every client. It is the
engine's own key, not a model or service key, and this pipeline needs no other.

## Start the pipeline

Use the `rocketride` CLI (see the [CLI quickstart](/quickstart/cli) to install
it). Pass the engine key with `--apikey`, so no environment variable is needed:

```bash
rocketride start --pipeline ./hello-engine.pipe --uri ws://localhost:5565 --apikey rr_local
```

`start` prints a token and exits; the pipeline keeps running on the engine
until you stop it with `rocketride stop --token <token> --apikey rr_local`. The
token names this run for `stop`; it is not the pipeline's address and is never
sent as a key.

## Send text

A running webhook pipeline is reached at `/webhook/<address>` on the engine's
port. The address is `developerId.pipelineId.source`: on a local engine the
developer id is `rocketride`, the pipeline id is the file's `project_id`, and
the source is `source_1`. The engine key goes in the `Authorization` header as a
bearer token:

```bash
curl -X POST "http://localhost:5565/webhook/rocketride.hello-engine.source_1" \
  -H "Authorization: Bearer rr_local" \
  -H "Content-Type: text/plain" \
  -d 'hello engine'
```

The reply is a JSON envelope. The `response_text` node puts what it read in a
`text` list under the object it was sent as (`body`). Shape, with other fields
left out:

```json
{
  "status": "OK",
  "data": {
    "objects": {
      "body": {
        "text": ["hello engine\n\n"],
        "status": "OK"
      }
    }
  }
}
```

A request without the `Authorization` header is refused with `401`. An engine
started without `RR_APIKEY` (for example one built from source and started on
its own) accepts any non-empty key, so `rr_local` works there too.

## Next steps

- [Webhook Pipeline](/examples/webhook-pipeline) adds an LLM between the same
  two kinds of node, which needs a model connection.
- [Webhook node](/nodes/webhook/webhook) lists the content types and the lane
  each one selects.
- [Self-host with Docker](/operate/self-hosting/docker) covers the engine key,
  data volume and upgrades.
