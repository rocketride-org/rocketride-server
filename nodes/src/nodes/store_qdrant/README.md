# store_qdrant

A RocketRide vector store node backed by Qdrant, for storing embedded documents and retrieving them by semantic or keyword search.

## About Qdrant

Qdrant is an open-source vector database built for similarity search at scale.
It stores high-dimensional embeddings and returns the closest matches to a
query vector, with filtering and payload support, and runs self-hosted or as a
managed service (Qdrant Cloud).

## What it does

Stores pre-embedded document chunks in a Qdrant collection and retrieves them by semantic (vector) similarity or full-text keyword search. Works with both self-hosted Qdrant and Qdrant Cloud. The node is also a tool node (`classType: ["store", "tool"]` with the `invoke` capability), so agents in the same pipeline can use the eight functions documented under As a tool, including document retrieval, statistics, trash and restore, subject to the tool-exposure and write-permission settings.

Uses the official **`qdrant_client`** Python SDK over REST (`prefer_grpc=False`, 60-second timeout). The node holds no address and no key: it reaches Qdrant through a **connection** (see Connection below): the node fetches it when the pipeline starts and sends every request straight to the connection's URL with the connection's API key.

Documents must be run through an embedding node before reaching this node: the store does not compute embeddings on the data lane and raises an error if a chunk arrives without one.

The collection is created automatically on first write, including payload indexes on `meta.nodeId`, `meta.objectId`, `meta.parent`, `meta.permissionId`, `meta.isDeleted`, `meta.isTable`, and a full-text index on `content` (word tokenizer, lowercase, token length 2-15). Writing chunk 0 of an object first deletes all existing points with the same `objectId`, so re-ingesting a document replaces it rather than duplicating it. Upserts are batched: a flush happens every 500 points or when the accumulated payload exceeds the payload limit (32 MiB by default).

## Example pipelines

**End-to-end RAG pipeline**

`webhook → parse → preprocessor_langchain → embedding_transformer → qdrant`

`chat → embedding_transformer → qdrant → prompt → llm_openai → response_answers`

<div align="center">

![The Qdrant node on the canvas storing embedded documents and serving retrieval for a RAG pipeline](example.png)

[![Download example.pipe](https://img.shields.io/badge/example.pipe-Download-41b6e6?style=for-the-badge)](example.pipe)

</div>

Documents are parsed, chunked, embedded, and stored in Qdrant. Chat questions
use the same embedding and Qdrant retrieval path before the prompt and LLM
produce an answer.

**Question answering over stored documents**

`webhook → embedding_transformer → store_qdrant → llm_anthropic → response`

The question is embedded, this node enriches it with the most relevant stored
documents (`questions` → `questions` lane), and the LLM answers from that
retrieved context.

**Agent with searchable memory**

An agent with this node connected as a tool: it calls `search` for context
when it decides it needs it, and `upsert`s new facts as it works — a knowledge
base the agent reads and writes on demand instead of retrieval running on
every question.

## Lanes

| Lane in     | Lane out    | Description                                                      |
| ----------- | ----------- | ---------------------------------------------------------------- |
| `documents` | —           | Ingest pre-embedded documents into the collection                |
| `questions` | `documents` | Return matching documents                                        |
| `questions` | `answers`   | Return matching documents as an answer                           |
| `questions` | `questions` | Enrich the question with matching documents for downstream nodes |

## As a tool

Pipeline agents address the functions as `<node id>.<function>`. The configured `serverName` (default `qdrant`) labels tool-response messages. The available functions are `search`, `objdir`, `list_documents`, `get`, `stats`, `upsert`, `delete`, `soft_delete`, `restore`, and `purge`. This node has no setting that turns them off (it has neither the `expose_tools` nor the `allow_write` field of RocketRide Vector): an agent it is wired to as a tool gets every function, including the ones that change or permanently delete documents. To limit that, give this node a connection whose API key may only read.

Each new chunk is stored with the time it was written: `ingestedAt`, in UTC, taken from the server that runs the node, once for all chunks of one write, in place of any the document brings along. `get` returns it with each chunk, and `list_documents` returns the time of the document's chunk 0 as `ingested_at`: a document written in batches shows the time of the batch that held chunk 0, appending without chunk 0 leaves that time, and what is left of a document without its chunk 0 shows none. Also, `stats` says `records_ingestion_time: true`. Chunks written before the node recorded it have none and show none; the time of a chunk that is written again is the new one, and `soft_delete` and `restore` keep it. Nothing sorts or filters on it. No index is added; a page of `list_documents` sends one more request to read the times.

### `search`

Semantic similarity search over the collection.

| Argument | Type    | Description                                                               |
| -------- | ------- | ------------------------------------------------------------------------- |
| `query`  | string  | Required. The search query text.                                          |
| `top_k`  | integer | Maximum results to return (default 10, capped at 100).                    |
| `filter` | object  | Optional metadata filter; supports `objectId`, `nodeId`, and `parent` keys. |

Requires an embedding provider bound to the node (the embedding sub-block in the configuration). If semantic search fails, the tool falls back to keyword search. Returns `{"results": [{content, score, metadata}], "total": n}` on success or `{"success": false, "error": "..."}` on failure.

### `objdir`

List the distinct parent paths of active documents in the collection as a map of parent path to one object ID each. Takes optional `parent` (a text match on the stored parent, not an exact path), `offset` and `limit` (default and cap 1000). `offset` and `limit` count documents, not paths: documents that share a parent path appear as one entry, so a page can hold fewer than `limit` entries while more follow. Qdrant's scroll offset is a point-ID cursor, so each page reads `offset + limit` points from the start of the collection, in requests of at most 1,000 points, and skips the first `offset`.

### `list_documents`

List the documents one by one, ordered by object ID (by the IDs' characters, so `B` comes before `a`; the Postgres stores use their database's collation), each with its `parent` and `chunk_count`. Takes optional `parent` (an exact path, unlike `objdir`), `deleted` (true lists the trash; default false), `offset` and `limit` (default 100, cap 1000), and returns `total` and `has_more` beside the page.

Qdrant counts the chunks per object ID on the server (a facet) but cannot skip or order them by ID, so every page takes one entry per document that matches and is cut in the node: ask for large pages. The count is exact, which makes Qdrant count each document separately, and the time grows faster than the collection. Measured on a laptop (Qdrant 1.21, one chunk per document), one count takes 0.6 s for 50,000 documents, 3 s for 100,000, 15 s for 200,000 and 33 s for 300,000. So with more than 100,000 matching documents the function refuses with a message instead of running into the client's timeout, and `document_count` in `stats` is null; a listing narrowed to an exact `parent` with fewer documents still works. Qdrant's approximate count is fast at any of these sizes, but its counts can be wrong, so the node uses it only to see whether there are too many. The function needs a Qdrant server of 1.12 or newer and the keyword index on `meta.objectId` that this node creates with a collection. It is not offered, and `document_count` in `stats` is null, on a collection without them, or on one whose strict mode caps the size of a request (`max_query_limit`) at or below its number of points; the node changes neither.

### `get`

Return the chunks of one document. Takes a required `object_id` and optional `offset` and `limit` (default and cap 100); chunks come ordered by chunk ID with `total`, `has_more` and `truncated`. An object ID the collection does not hold, or one in the trash, returns `{"success": false, "error": "..."}`.

### `stats`

Return the collection's point count as Qdrant reports it, `document_count` (the active documents; null where `list_documents` is not offered, with more than 100,000 active documents, or when counting them fails or takes longer than 10 seconds), the embedding model name and the vector size.

### `upsert`

Add or update documents in the collection.

Each item in the `documents` array requires `content` and `object_id` (used for deduplication) and may include `metadata` (keys `nodeId`/`parent`/`chunkId` are stored; `nodeId` defaults to `"vectordb_tool"`, `parent` to `"/"`, and `chunkId` to the position among the chunks sent for that object ID in the call, 0 for the first; an explicit `chunkId` may not repeat within the call), plus optional pre-computed `embedding` and `embedding_model` to skip automatic embedding. Without a pre-computed vector the node's bound embedding provider is used; if none is configured the call fails. Returns `{"success": true, "count": n, "skipped": n}`, with `"was_trashed": [...]` when a document was in the trash.

Each chunk is written under a point ID made from its object ID and chunk ID, so a batch without chunk 0 that repeats a stored chunk number replaces that chunk; chunks written before this keying have random IDs, and such a batch adds a second copy beside them until the object is written again from chunk 0. A batch is written in several requests, not in one transaction, so a write that fails part way can leave old and new chunks of an object mixed. A chunk of a soft-deleted object is written live, and `was_trashed` names the object: the `upsert` tool first asks Qdrant which of its objects are in the trash, which a write on the `documents` lane does not. Written from chunk 0 the object comes back whole; without chunk 0 its other chunks stay in the trash. When the read of the trash fails, the write goes on and the reply carries `"trash_checked": false` instead.

### `delete`

Delete documents by ID.

Takes a required `object_ids` string array and removes all points whose `meta.objectId` matches. Returns `{"success": true, "deleted_count": n}`.

### `soft_delete` and `restore`

Move documents to the trash and back by object ID. Both take a required `object_ids` string array; `soft_delete` marks every point whose `meta.objectId` matches as deleted, so it leaves search and the read tools until `restore` clears the mark. Both return `{"success": true, "object_ids": [...], "matched_chunks": null}`, since this store does not count the points it marks. A document removed with `delete` or `purge` cannot be restored. Both need a Qdrant server of 1.8 or newer, since they update only the nested `meta.isDeleted` field.

### `purge`

Remove for good the documents of a required, non-empty `object_ids` string array that are still in the trash. This cannot be undone. An ID must match exactly, spaces included. The node sends one filtered delete, and Qdrant tests each chunk as it deletes, so on a server without replicas a document restored or written again first stays. On a cluster with replicas that is not guaranteed for a restore or write at the same moment: the node uses Qdrant's default (weak) write ordering, under which replicas may apply overlapping writes in different orders. `kept` in the reply lists every ID that still has chunks. Returns `{"success": true, "object_ids": [...], "kept": [...]}`.

## Configuration

Name the collection and, if needed, the retrieval score. Both are per-call parameters: a pipeline's `parameters` map may name the collection (`"collection": "<node id>.collection"`), and a call may then choose another, as long as the node's connection (see Authentication) lists it. The collection is not a tool argument, so an agent cannot pick one.

### Tool Server Name

The name defaults to `qdrant` and labels this store in tool-response messages.
Pipeline agents address all the functions documented above by node ID, for
example `<node id>.search` or `<node id>.restore`; changing this label does not
change those addresses.

## Authentication

The node's configuration names no server and no key. It declares that it needs a **Qdrant connection**: a keyring entry that holds

| Field           | What it is                                                                                   |
| --------------- | -------------------------------------------------------------------------------------------- |
| `url`           | Where the cluster runs, with the port it answers REST on: `https://<cluster-id>.<region>.<provider>.cloud.qdrant.io` (Qdrant Cloud answers on 443 or 6333) or `http://localhost:6333`. A URL without a port goes to 6333, Qdrant's own port, over http or https alike; a server that answers on 443 only takes the port written, `https://qdrant.example.com:443`. A written port is kept as it is |
| `apikey`        | The cluster's API key, if it takes one (secret). Leave it empty for a Qdrant with no authentication |
| `scopes`        | The collections the connection may reach. A new connection allows every collection; an empty list allows none. |
| `caCertificate` | Optional: the PEM certificate of the CA behind your Qdrant's own certificate (a private CA, or a self-signed server). With it, the connection trusts this CA and the server's outbound CA only, not the public roots |

Connections are added under **Settings › Agent Connections**. A connection belongs to one level: a person, a team or the workspace. The node names its connection in its config (`"connection": "<name>"`), and a run finds that name as the person's own connection, else their home team's, else the workspace's. A run whose name finds no connection of this type, or whose connection allows no collection at all, does not start: the refusal names the node and what is missing. The node sends the collection a call names to Qdrant with the connection's key, so the key's own permissions decide which collections it reaches: give the node a key limited to the collections the connection allows. A call naming a collection the connection does not allow is refused before anything is sent to Qdrant.

A connection may point at `localhost` or an address on your own network: the server does not check a connection's address. Which addresses a node can reach is the operator's network policy.

The API key is the connection's, kept encrypted in the server's keyring. The node's client sends it in the `api-key` header of every request (a connection with no key sends none), and checks the server's certificate against the connection's CA certificate when it has one.

The client's own startup version check is turned off (`check_compatibility=False`): the node sends no `GET /` before its own calls, so nothing goes to the server outside them. A server version this client does not support shows in the errors of the calls themselves.

## Notes

### Scoring and relevance

Raw Qdrant scores are rescaled to `[0, 1]` before filtering. For `Cosine` similarity the rescaling is `(score + 1) / 2`; for other metrics a sigmoid is applied. Results below a hard floor of `0.20` are always dropped as noise, and the configured retrieval `score` threshold is applied on top of that in the rescaled space (applied by the base store, not passed to Qdrant as `score_threshold`).

The similarity metric defaults to `Cosine`; `Euclid`, `Dot`, and `Manhattan` are also accepted. Any other value raises a configuration error at startup. Semantic search uses exact search (`SearchParams(exact=True)`) and does not support a non-zero result offset; keyword search and plain filtered gets use Qdrant scroll and do support offsets.

Deletion of source files is handled as a soft delete: chunks are marked `meta.isDeleted: true` and excluded from all searches by default. They are only returned when the filter explicitly asks for deleted documents. A document that reappears is marked active again.

### Save-time validation

When the configuration is saved, the node checks the collection name: it must match `^[A-Za-z0-9._-]{1,255}$` (no `/` or spaces). Nothing is probed: where the server is and its key belong to the connection, which a save does not open. A connection is tested from the Agent Connections screens.

### Language support and rehydration

- Qdrant's full-text tokenizer does not support all languages out of the box. Chinese, Japanese, and Korean are not enabled in the default Qdrant build and require building Qdrant from source with the `--features multiling-chinese,multiling-japanese,multiling-korean` flags. This only affects keyword search over the `content` payload; semantic search uses the embeddings you provide and is unaffected.
- Rendering a full document rehydrates all of its chunks in `chunkId` order, fetching them in batches of up to 32 MiB and joining them, so out-of-order storage is handled transparently.

## Upstream docs

- [Qdrant documentation](https://qdrant.tech/documentation/)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `score` | `number` | **Retrieval Score**<br/>Minumum retrieval score | `0.7` |
| `collection` | `string` | **Collection**<br/>Enter the name of the collection | `"ROCKETRIDE"` |
| `serverName` | `string` | **Tool Server Name**<br/>Label for this store in tool-response messages (for example, a refused write names qdrant.delete). Pipeline agents address the available functions as node-id.function; apps use the function name and node ID. Changing this label does not change those addresses. See the node README for the available functions and their tool-exposure and write-permission settings. | `"qdrant"` |

## Dependencies

- `grpcio`
- `grpcio-tools`
- `portalocker`
- `pydantic`
- `urllib3`
- `httpx`
- `qdrant_client` `==1.17.1`
- `numpy`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/store_qdrant)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
