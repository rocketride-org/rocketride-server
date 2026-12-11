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
  "project_id": "webhook-example",
  "source": "source_1",
  "components": [
    {
      "id": "source_1",
      "provider": "webhook",
      "config": {}
    },
    {
      "id": "llm_1",
      "provider": "llm_openai",
      "config": {
        "profile": "openai-4o-mini",
        "apikey": "${ROCKETRIDE_OPENAI_API_KEY}"
      },
      "input": [
        { "lane": "questions", "from": "source_1" }
      ]
    },
    {
      "id": "target_1",
      "provider": "response_answers",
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

To answer with Claude, use this `llm_1` instead and export
`ROCKETRIDE_ANTHROPIC_KEY` (your Anthropic key) in place of
`ROCKETRIDE_OPENAI_API_KEY` in the next step:

```json
{
  "id": "llm_1",
  "provider": "llm_anthropic",
  "config": {
    "profile": "claude-sonnet-4-6",
    "apikey": "${ROCKETRIDE_ANTHROPIC_KEY}"
  },
  "input": [
    { "lane": "questions", "from": "source_1" }
  ]
}
```

## Start the pipeline

```bash
# The engine's key. Replace rr_local with the key your engine was started with.
# For a local engine started without a key, any non-empty value works.
export ROCKETRIDE_APIKEY=rr_local
export ROCKETRIDE_OPENAI_API_KEY=sk-...

rocketride start --pipeline ./chat.pipe
```

Output:

```text
Starting pipeline from ./chat.pipe...
Pipeline started.
Token: <task-token>
Stop it with: rocketride stop --token <task-token>
```

`start` exits after it prints the token. The pipeline keeps running on the
engine until you stop it with that command. The token is not an address.

## Send a question

A running webhook pipeline is reached on the engine's own port, at
`/webhook/<project_id>/<source>`. Both parts come from the pipeline file: here
`project_id` is `webhook-example` and `source` is `source_1`. The request must
carry the engine's API key (the `ROCKETRIDE_APIKEY` you set for the CLI) as a
bearer token. A request without it is refused with 401.

The LLM in this pipeline listens on the `questions` lane, so send the question
as `application/rocketride-question` with this JSON body. Plain text is not treated
as a question, so it gets no answer from this pipeline.

curl reads the key from your shell, not from `.env`. It is the `ROCKETRIDE_APIKEY`
you exported before `start`:

```bash
curl -X POST "http://localhost:5565/webhook/webhook-example/source_1" \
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

## Use the Chat UI variant

Swap `webhook` for `chat` to get a browser-based chat window instead of a raw
HTTP endpoint, no `curl` required:

```json
{ "id": "source_1", "provider": "chat" }
```

Restart the pipeline. The chat page is on the engine port, at
`http://localhost:5565/chat/webhook-example/source_1?auth=<task token>`. Use the
task token that `rocketride start` prints. `start` does not print the address
itself.

The task token is private, so do not share this link. A link for other people
must use the public key (`pk_...`) that the chat node publishes; the VS Code
extension shows it.

Open that URL in a browser and start typing. The `?auth=` query parameter is a
convenience for supplying the credential to the browser; the Chat UI stores it
in session storage for subsequent page loads. The page opens with any
credential, but sending a question needs the task token. Your engine key
(`ROCKETRIDE_APIKEY`) opens the page, then fails with "Your pipeline is not
running". Webhook requests use the engine key in an
`Authorization: Bearer <ROCKETRIDE_APIKEY>` header.

The URL includes the project and source identifiers, so it is
specific to this pipeline. The legacy `/webhook`, `/task/data`, `/chat`, and
`/dropper` URLs continue to work for existing integrations.

## Add a system prompt

Give the LLM a persona by adding a `prompt` node:

```json
{
  "id": "prompt_1",
  "provider": "prompt",
  "config": {
    "instructions": ["You are a helpful assistant that answers questions concisely."]
  },
  "input": [
    { "lane": "questions", "from": "source_1" }
  ]
}
```

Then wire `llm_1` to receive from `prompt_1` instead of `source_1`.

## Next steps

- Add a [`qdrant`](/nodes/store_qdrant) store between source and LLM to build the full [RAG pipeline](/examples/rag-pipeline).
- Replace `llm_openai` with [`llm_anthropic`](/nodes/llm_anthropic) or [`llm_ollama`](/nodes/llm_ollama) — the rest of the pipeline is unchanged.
- See the [`llm_anthropic` node reference](/nodes/llm_anthropic) for model profile options.
