---
title: RAG Pipeline
sidebar_position: 1
description: "Retrieval-augmented generation (RAG) in RocketRide: embed documents into a vector store, then answer questions by retrieving chunks and feeding them to an LLM."
---

# RAG Pipeline

Retrieval-augmented generation (RAG) is the most common pattern in RocketRide:
embed documents into a vector store, then answer questions by retrieving the
relevant chunks and feeding them to an LLM. This example walks through a
complete pipeline that accepts questions over HTTP, retrieves context from
Qdrant, and returns answers.

## What you need

- An OpenAI API key
- A running [Qdrant](https://qdrant.tech) instance (local Docker or Qdrant Cloud)
- The RocketRide engine running ([self-hosted](/operate/self-hosting) or [Cloud](/operate/cloud))

## The pipeline

Save this as `rag.pipe`:

```json
{
  "project_id": "rag-example",
  "source": "source_1",
  "components": [
    {
      "id": "source_1",
      "provider": "webhook",
      "config": {}
    },
    {
      "id": "parser_1",
      "provider": "parse",
      "config": {},
      "input": [
        { "lane": "tags", "from": "source_1" }
      ]
    },
    {
      "id": "prep_1",
      "provider": "preprocessor_langchain",
      "config": {
        "profile": "default",
        "default": {
          "mode": "strlen",
          "splitter": "RecursiveCharacterTextSplitter",
          "strlen": 512
        }
      },
      "input": [
        { "lane": "text", "from": "parser_1" }
      ]
    },
    {
      "id": "embed_1",
      "provider": "embedding_openai",
      "config": {
        "profile": "text-embedding-3-small"
      },
      "input": [
        { "lane": "documents", "from": "prep_1" },
        { "lane": "questions", "from": "source_1" }
      ]
    },
    {
      "id": "store_1",
      "provider": "qdrant",
      "config": {
        "collection": "rag-docs"
      },
      "input": [
        { "lane": "documents", "from": "embed_1" },
        { "lane": "questions", "from": "embed_1" }
      ]
    },
    {
      "id": "llm_1",
      "provider": "llm_openai",
      "config": {
        "profile": "openai-4o"
      },
      "input": [
        { "lane": "questions", "from": "store_1" }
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

## What each node does

| Node | Provider | Role |
| --- | --- | --- |
| `source_1` | `webhook` | Exposes an HTTP endpoint. Incoming documents arrive on the `tags` lane; incoming questions arrive on the `questions` lane. |
| `parser_1` | `parse` | Converts each uploaded file (PDF, Word, etc.) into clean text on the `text` lane. |
| `prep_1` | `preprocessor_langchain` | Splits the text into chunks and emits them on the `documents` lane. |
| `embed_1` | `embedding_openai` | Turns document chunks into vectors using `text-embedding-3-small` and emits `documents` (vectors + metadata). Also embeds incoming questions before retrieval. |
| `store_1` | `qdrant` | Upserts vectors from `embed_1` into the `rag-docs` collection. When an embedded question arrives, it retrieves the top matching chunks and re-emits them as `questions` with context injected. |
| `llm_1` | `llm_openai` | Receives the question + retrieved context and generates an answer using GPT-4o. |
| `target_1` | `response_answers` | Returns the answer to the caller. |

The Qdrant server and its API key are not in the pipeline: they belong to a
Qdrant connection. Add one in Settings > Agent Connections with your Qdrant URL
and key, list the `rag-docs` collection in it, and choose it for `store_1`. The
connection grants the collections it lists: this pipeline always uses
`rag-docs`, the collection `store_1` names, so the connection must list it. A
collection the connection does not list is refused.

The OpenAI key is a connection too: add an OpenAI connection in Settings > Agent
Connections and choose it for `embed_1` and `llm_1`. The pipeline names no key.

To answer with Claude, replace `llm_1` with an `llm_anthropic` node and choose
an Anthropic connection for it. Save and validate the edited `rag.pipe` before
you choose: until then, Agent Connections keeps the OpenAI requirement it
recorded for `llm_1` and refuses an Anthropic connection. The embedding node
stays `embedding_openai`, so the OpenAI connection is still needed for the
vectors:

```json
{
  "id": "llm_1",
  "provider": "llm_anthropic",
  "config": {
    "profile": "claude-sonnet-4-6"
  },
  "input": [
    { "lane": "questions", "from": "store_1" }
  ]
}
```

## Start the pipeline

Validate the pipeline first. Validating records which connection each node
needs, so the pipeline then appears in Settings > Agent Connections:

```bash
# The key the CLI sends. Replace rr_local with the key your engine requires (its
# RR_APIKEY). A local engine started without a key accepts any non-empty value.
export ROCKETRIDE_APIKEY=rr_local

rocketride validate ./rag.pipe
```

The first `validate` reports the file as `invalid`, names each node that has no
connection, and exits with status 1. A node shows `no OpenAI connection yet:
create one` when you have no connection of its type, or `no connection chosen`
when you have one but have not chosen it for this node. That is expected: it
still records what the pipeline needs.

Choose the Qdrant and OpenAI connections described above (for the Claude
variant, OpenAI for `embed_1` and Anthropic for `llm_1`), validate again (it
now reports `valid`), then start it:

```bash
rocketride start --pipeline ./rag.pipe
```

`start` prints the run's token and exits; it does not print an address:

```text
Starting pipeline from ./rag.pipe...
Pipeline started.
Token: =control/1234abcd...
Stop it with: rocketride stop --token =control/1234abcd...
```

The webhook is on the engine port, at `/webhook/<address>`. The address is
`developerId.pipelineId.source` in one path segment: this pipeline's
`project_id` (`rag-example`) and source (`source_1`), under your developer id.
On a local engine the developer id is `rocketride`, so this pipeline is reached
at:

```text
http://localhost:5565/webhook/rocketride.rag-example.source_1
```

In the Builder, the source node's Endpoint Info shows the same URL. Requests
authenticate with an API key (`rr_...`) as a bearer token: on a local engine,
the key the engine requires, which is the `ROCKETRIDE_APIKEY` you set for the
CLI. See [Endpoint authentication](/operate/security#endpoint-authentication)
and the [webhook pipeline](/examples/webhook-pipeline) for details.

## Ingest documents

POST a document to the webhook URL. The pipeline embeds and stores it. curl
reads the key from your shell, not from `.env`. It is the `ROCKETRIDE_APIKEY` you
exported before `start`:

```bash
curl -X POST http://localhost:5565/webhook/rocketride.rag-example.source_1 \
  -H "Authorization: Bearer $ROCKETRIDE_APIKEY" \
  -F "file=@./my-document.pdf"
```

## Ask a question

Send the question to the same endpoint as `application/rocketride-question`, so
that it arrives on the `questions` lane (plain text is not treated as a
question):

```bash
curl -X POST http://localhost:5565/webhook/rocketride.rag-example.source_1 \
  -H "Authorization: Bearer $ROCKETRIDE_APIKEY" \
  -H "Content-Type: application/rocketride-question" \
  -d '{"type":"question","questions":[{"text":"What does the document say about refund policy?"}]}'
```

The pipeline retrieves the relevant chunks from Qdrant and asks the model in `llm_1` (GPT-4o, or Claude if you swapped it in). The
answer comes back in the `answers` array of the JSON reply, as shown on the
[webhook pipeline](/examples/webhook-pipeline) page.

## Next steps

- Swap `embedding_openai` for [`embedding_transformer`](/nodes/embedding_transformer) to run embeddings locally without an API key.
- Swap `qdrant` for [`pinecone`](/nodes/store_pinecone) or [`milvus`](/nodes/store_milvus) without changing the rest of the pipeline.
- Add a [`guardrails`](/nodes/guardrails) node between the LLM and response to validate outputs.
- See the [`store_qdrant` node reference](/nodes/store_qdrant) for configuration details.
