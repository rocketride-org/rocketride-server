---
title: Run RocketRide with curl
sidebar_label: curl (HTTP)
description: Start a RocketRide pipeline, send it data and read the answer, check its status and stop it with curl and an rr_ API key over the engine's HTTP API.
---

# Run RocketRide with curl

You can run a pipeline with plain HTTP requests, without an SDK: start it with `POST /task`, send it data with `POST /task/data/<address>` and get the pipeline's output back in the same response, check it with `GET /task`, and stop it with `DELETE /task`. Every request authenticates with an API key in the `Authorization` header.

## What you need

- **An engine address.** The examples use a self-hosted engine on `http://localhost:5565`. Set `RR` to the address of the engine you use.
- **An API key.** Send it as `Authorization: Bearer <key>`. On RocketRide Cloud this is an `rr_` key from the web app. On a self-hosted engine it is the value the engine was started with in `RR_APIKEY`; an engine started on `127.0.0.1` without `RR_APIKEY` accepts any non-empty key (see [Security](/operate/security)). The header is the only place a key is accepted: a key in the query string (`?auth=`) is refused.

```bash
export RR=http://localhost:5565
export ROCKETRIDE_APIKEY=rr_your_key
```

## A pipeline to run

Save this as `echo.pipe`. It needs no model key: a webhook source passes the text it receives to a response node, which returns it. Like every pipeline on engine 4.0, it carries `"schema": 2` at its root.

```json
{
  "schema": 2,
  "project_id": "echo",
  "source": "webhook_1",
  "components": [
    {
      "id": "webhook_1",
      "provider": "rocketride.webhook",
      "config": { "hideForm": true, "mode": "Source", "type": "rocketride.webhook" }
    },
    {
      "id": "response_text_1",
      "provider": "rocketride.response_text",
      "config": { "laneName": "text" },
      "input": [{ "lane": "text", "from": "webhook_1" }]
    }
  ]
}
```

## 1. Start the pipeline

Send the pipeline JSON as the request body:

```bash
curl -s -X POST "$RR/task" \
  -H "Authorization: Bearer $ROCKETRIDE_APIKEY" \
  -H "Content-Type: application/json" \
  --data-binary @echo.pipe
```

```json
{"status":"OK","data":{"token":"=control/829a81dba12845739d77e3eb699d621d"}}
```

The `token` is the run's control id. It is opaque and valid only while the run lives, so use it for this run and never store it. Optional query parameters:

| Parameter | Meaning |
| --- | --- |
| `token` | Replaces the pipeline-id part of the run's address (the pipeline's `project_id`). Letters, digits, `_` and `-`. It is not a credential. |
| `threads` | Accepted (1 to 64) but not applied: a run started here shares an engine that runs on standard settings. |
| `trace` | Accepted but not applied, for the same reason. To trace a run, start it from an SDK with `pipelineTraceLevel`. |

Starting the same pipeline again, with the same key, the same `project_id` and the same configuration, reuses the run that is already live and returns its control id instead of starting a second run.

## 2. Send data and read the answer

`POST /task/data/<address>` sends the request body into the pipeline and returns the pipeline's output in the same response, so there is nothing to poll. Use the control id from step 1 as the address:

```bash
TOKEN='=control/<32 hex digits>'   # the token from step 1

curl -s -X POST "$RR/task/data/$TOKEN" \
  -H "Authorization: Bearer $ROCKETRIDE_APIKEY" \
  -H "Content-Type: text/plain" \
  --data-binary "Hello from curl"
```

```json
{
  "status": "OK",
  "data": {
    "objectsRequested": 1,
    "objectsCompleted": 1,
    "resultTypes": { "text": "text" },
    "objects": {
      "body": {
        "name": "stream-9a490b46-282f-44e8-b196-cf02d1e94d8f",
        "path": "",
        "text": ["Hello from curl\n\n"],
        "objectId": "411b6378-c553-532a-b4d4-18308b0ca48e",
        "traceId": "1.1.1",
        "status": "OK"
      }
    }
  }
}
```

`objects` has one entry per item you sent. A raw body is `body`. Each entry holds what the pipeline's response nodes returned, keyed by their lane name (`text` here), and `resultTypes` says what type each key holds. `response_text` returns the text with two newlines added. Set `Content-Type` to what you send: curl's `-d` and `--data-binary` default to `application/x-www-form-urlencoded`, and with that type this pipeline returns an entry with no `text`.

To send files and fields together, use a multipart form. Each field becomes its own entry in `objects`, under the field's name:

```bash
curl -s -X POST "$RR/task/data/$TOKEN" \
  -H "Authorization: Bearer $ROCKETRIDE_APIKEY" \
  -F "file=@notes.txt" \
  -F "question=What is this about?"
```

The response has one entry for `file` (named `notes.txt`) and one for `question`, each with its own `text`.

Other query parameters are passed to the pipeline as per-call parameters. The pipeline must declare each one. A name it does not declare fails the item, not the request: the response is still HTTP 200, and the entry has `"status": "Error"`, the message `params rejected on '<address>' (<which copy>): <name>`, where `<which copy>` is `your sent pipeline on @me` or the publication's rung and version (for example `@team team-1, version 3`), and the code `TASK_PARAM_REJECTED`.

### Address forms

The address in the path can be any of these:

| Form | Example | What it names |
| --- | --- | --- |
| Control id | `=control/<32 hex digits>` | The run you started, while it lives. |
| Address | `developerId.pipelineId.source` | Your live run with that address first, then publications in this order: yours (`@me`), each of your teams in your team order, your organization's, then public ones. On a self-hosted engine the developer id is `rocketride`, so `echo.pipe` runs at `rocketride.echo.webhook_1`. |
| Address with a root | `@Production/developerId.pipelineId.source` | Only that team's publication (`@<team>/`, `=team/<id>/`, `@me/`, `@org/` or `@public/`), with no fallback. |
| Version | `developerId.pipelineId.source:3` | A pinned registry version of a published pipeline. |

`POST /webhook/<address>` is the same endpoint under another name. A bare `POST /webhook` with no address works only with a key that is scoped to exactly one endpoint.

## 3. Check the status

```bash
curl -s -G "$RR/task" \
  -H "Authorization: Bearer $ROCKETRIDE_APIKEY" \
  --data-urlencode "token=$TOKEN"
```

The response is `{"status": "OK", "data": {...}}`, where `data` is the run's status. For `echo.pipe` it starts like this (shortened):

```json
{"status":"OK","data":{"name":"rocketride.echo.webhook_1","project_id":"echo","source":"webhook_1","completed":false,"state":3,"status":"Webhook ready - system is ready to accept requests","errors":[],"serviceUp":true,"engineState":"running","controlId":"=control/829a81dba12845739d77e3eb699d621d"}}
```

`name` is the run's address, and the full body also has counters, metrics and an `Endpoint URL` note with the webhook address. `--data-urlencode` encodes the `=` and `/` in the control id.

## 4. Stop the run

```bash
curl -s -G -X DELETE "$RR/task" \
  -H "Authorization: Bearer $ROCKETRIDE_APIKEY" \
  --data-urlencode "token=$TOKEN"
```

```json
{ "status": "OK" }
```

After that, the control id no longer works: `GET /task` with it gets HTTP 400 with `Access denied: not your control, or it no longer exists`. A run you do not stop ends when its idle time-to-live runs out.

## Common errors

A request the key check refuses gets HTTP 401. On `/task`, `/task/data` and `/webhook` the body follows the `Accept` header, or the `Content-Type` when `Accept` is missing or `*/*` (curl's default): plain text `Access denied` for `text/plain`, an HTML page for `text/html`, and otherwise `{"status":"Error","error":{"error":"Access denied"}}`. The step 2 request is sent as `text/plain`, so its 401 body is the plain text; add `-H "Accept: application/json"` to get the JSON body. The body does not say why, so check both causes: no `Authorization` header (or an empty key), or a key that does not match the engine's `RR_APIKEY` on a self-hosted engine. A key sent only as `?auth=` gets this 401 too.

A query value FastAPI rejects before the handler runs (for example `threads=65` on `POST /task`, whose range is 1 to 64) gets HTTP 422 with FastAPI's `{"detail": [...]}` list. Other errors get HTTP 400 with `{"status": "Error", "error": {"message": "..."}}`; `error` also names the source `file` and `lineno` where the server raised it, and has a `code` when the server gives one. A body sent in chunks or with gzip that grows past 250 MiB, as sent or once unpacked, gets HTTP 413 and nothing runs. These are the ones you are most likely to see:

| The message includes | Cause and fix |
| --- | --- |
| `is not a parameter on this door` | A key (`auth`), `token`, `teamId` or `runKind` in the query string of `/task/data` or `/webhook`; the message names it, for example `'token' is not a parameter on this door`. Put the key in the header and the address in the path. |
| `names its node "<x>" without its namespace` | A provider, or a source's `type`, written without its namespace. Write `rocketride.<x>` as the provider and as a source's `type`. |
| `This pipeline was saved without its format marker` | The pipeline has no `"schema": 2` at its root. Add it. |
| `A task address is required` | `POST /webhook` with no address and a key that is not scoped to one endpoint. Add the address to the path. |
| `=user/<uid> is not a task root` | You cannot address another user's run. Use `@me/<address>`. |
| `Your pipeline is not running` | The address names no live run or publication you can reach (`TASK_NOT_REGISTERED`). A call refused before any node sees it answers 400 with the code in `error.code` (others include `TASK_PERMISSION_DENIED`, `SUBSCRIPTION_REQUIRED`, `OUT_OF_CREDITS`, `TASK_ENGINE_UNAVAILABLE` and `TASK_ENGINE_START_FAILED`); the refused items are also under `data.objects`, and nothing ran. |

A failure inside the pipeline while it handles your data does not fail the whole request: the response is still HTTP 200 with `"status": "OK"`, and the failing item in `objects` has an `error` with a `message`, and a machine-readable `code` when the server gives one. The item's own `status` can be `"OK"` or `"Error"`, so check for `error`, not `status`. A pipeline whose node names a connection that none of your levels has is refused at `POST /task` with HTTP 400 and a message that names the node, for example `The pipeline needs a credential for "llm_1" (anthropic: no Anthropic connection called "Anthropic" is available to you)`. The SDKs see the same refusal with the code `TASK_AUTH_REQUIRED`. Add a connection by that name in Settings > Agent Connections.

## Related

- [CLI](/connect/cli): the same steps with `rocketride start`, `list` and `stop`.
- [n8n](/connect/n8n): call a pipeline from an n8n workflow.
- [Webhook Pipeline](/examples/webhook-pipeline): a webhook-sourced example.
- [Security](/operate/security): keys, ports and TLS.
- [Upgrade from 3.6](/operate/self-hosting/upgrade-from-3-6): the address and key changes in engine 4.0.
