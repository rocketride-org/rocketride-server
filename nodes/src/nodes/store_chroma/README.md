# store_chroma

A RocketRide vector store for Chroma that stores embedded document chunks and retrieves matching content in a pipeline or through an agent tool.

## About Chroma

Chroma is a vector database used here through its HTTP client. This node keeps document text, metadata, and vectors in a Chroma collection and queries that server over the network. It does not run an embedded Chroma database inside RocketRide.

## What it does

The node stores pre-embedded chunks in a Chroma collection and retrieves them by vector similarity or keyword containment for incoming questions. It can also be connected as an agent tool. Choose it when a reachable Chroma server is the store for your pipeline and you need both pipeline lanes and agent access; choose a sibling store when the database you operate is not Chroma.

The node uses the lightweight `chromadb-client` HTTP client and creates the collection on its first write. It requires an embedding on every incoming document, so wire an embedding node ahead of its document lane. It reaches Chroma Cloud or your own server through an Agent Connections connection (see Authentication): the node's config holds no server address and no token.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `documents` | — | Store pre-embedded document chunks. |
| `questions` | `documents` | Emit matching documents. |
| `questions` | `answers` | Emit matching documents as answers. |
| `questions` | `questions` | Enrich the question with matching documents. |

## As a tool

Pipeline agents address the functions below as `<node id>.<function>`. The configured tool server name (default `chroma`) labels tool-response messages.

| Function | Description |
| --- | --- |
| `search` | Search the collection for matching documents. |
| `objdir` | Lists the distinct parent paths of active documents in the collection as a map of parent path to one object ID each; accepts optional `parent` (exact match), `offset`, and `limit` (default and cap 1000). `offset` and `limit` count documents, not paths: documents that share a parent path appear as one entry, so a page can hold fewer than `limit` entries while more follow. |
| `get` | Returns up to `limit` chunks (default and cap 100) of one document by `object_id`, ordered by chunk ID, with `total`, `has_more`, and `truncated`; an object ID the store does not hold, or one in the trash, returns a failure object. |
| `stats` | Returns the collection's count as this store reports it, `document_count` (null on this store, which does not list documents), the embedding model name, and the vector size. |
| `upsert` | Add or update documents in the collection. A document in the trash comes back: its new chunks are active and the reply lists it in `was_trashed`; a call without its chunk 0 leaves its other chunks in the trash. |
| `delete` | Remove documents by object ID. |
| `soft_delete` | Moves the documents of a non-empty `object_ids` array to the trash, keeping their chunks; the reply echoes the distinct IDs, and `matched_chunks` is the number of chunks the store matched (0 when none exists). |
| `restore` | Takes the documents of a non-empty `object_ids` array out of the trash; the reply echoes the distinct IDs and the numeric `matched_chunks` count, as for `soft_delete`. A document removed with `delete` cannot be restored. |

Each new chunk is stored with the time it was written: `ingestedAt`, in UTC, taken from the server that runs the node, once for all chunks of one write, in place of any the document brings along. `get` returns it with each chunk, and `stats` says `records_ingestion_time: true`. Chunks written before the node recorded it have none and show none; the time of a chunk that is written again is the new one, and `soft_delete` and `restore` keep it. Nothing sorts or filters on it.

Two functions other stores have are not offered here. `list_documents`: Chroma can neither group nor order records by `objectId`, so each page would read every chunk's metadata. `purge`: the Chroma server runs a filtered delete as a read of the matching record IDs followed by a delete by ID, so a chunk written live under its ID between the two would be removed with the trash. Use `delete`, which removes documents whether or not they are trashed.

`search` and an `upsert` without a supplied embedding use the node's bound embedding provider. These calls are separate from the data lanes, so a pipeline embedding upstream does not by itself provide vectors to a tool call. Agents distinguish multiple Chroma nodes by their pipeline node IDs.

`search` accepts an optional `filter` object honoring only `objectId`, `nodeId` and `parent`; any other key is rejected. `upsert` accepts an optional `metadata` object storing `nodeId`, `parent` and `chunkId`; `nodeId` defaults to `"vectordb_tool"`, `parent` to `"/"`, and `chunkId` to the document's position among the chunks sent for its object ID in the call (0 for the first), and an explicit `chunkId` may not repeat within the call.

## Configuration

Name the tenant and database, the collection, and if needed the retrieval score and Top K. Where the server is, its token and its TLS belong to the node's connection (see Authentication). The distance metric is not a setting: new collections always use cosine.

### Tenant and database

**Tenant** (`tenant`) and **Database** (`database`) say where the collection is. Your own Chroma server has `default_tenant` and `default_database` unless it was given others; on Chroma Cloud they are your tenant's ID and your database's name. They are configuration, not per-call parameters, and the node's connection must allow both: a run whose connection does not allow the node's tenant and database does not start, and the refusal names what is missing. Leave either empty to use the one the connection allows, when it allows exactly one. Write them as literal values: nothing fills a `${...}`, so the connection would have to allow that text.

### Collection and similarity

The collection is created on first write with `cosine` in its `hnsw:space` metadata; the metric is not configurable. A collection created earlier with `l2` or `ip` keeps that space, and the node reads it back from the collection to convert its distances, so its scores are not on the cosine scale; recreate it under a new collection name to move it to cosine. Use a separate collection if a new embedding model needs a different vector shape.

Semantic retrieval needs a question embedding and does not support a non-zero offset. Use keyword search when you need paged text matching: it uses Chroma's document-contains filter and supports offset and limit. Semantic scores are converted from Chroma distances (for cosine, `1 - distance / 2`, so an identical vector scores `1.0` and an opposite one `0.0`), and hits below `0.20` are always discarded. Raise the requested score when marginal chunks are harming a prompt; lower it for recall, knowing the hard floor still applies.

### Retrieval score and document filters

The retrieval score controls which semantic hits are emitted after distance conversion. It affects semantic questions only, not keyword containment. Default filters exclude records with `isDeleted` metadata set to true, while records without that key are treated as active. The same filter conversion supports node, parent, object, table, chunk range, and permission constraints, so prefer filters over copying data into many collections merely to narrow a query.

### Top K

**Top K** (`top_k`) sets how many candidate chunks Chroma fetches for a semantic or keyword question before score filtering. It overrides the caller's request limit in both directions rather than only widening it: on the data lane that limit is 25, so `50` doubles the candidate pool while `20` shrinks it. Leave it unset to use the caller's limit as-is. The `chroma.search` tool sets its own `top_k` (default 10, maximum 100), and whole-object fetches are unaffected.

Valid values are `1` to `1000`, written as an integer (`50`) or an integer string (`"50"`). Any non-integer value (a `${...}` included), or an integer outside that range, is rejected when the node starts instead of being silently clamped, so a mistyped value surfaces immediately rather than quietly changing how many documents you retrieve.

To widen the pool for a reranker or for hard, specific questions, pick a value comfortably above the caller's limit, for example `50`, and place a `rerank_cohere` node after this one to reorder the candidates and keep a small, high-relevance set. A complete example is at [`examples/rag-rerank-pipeline.pipe`](../../../../examples/rag-rerank-pipeline.pipe).

### Collection creation

The collection is a per-call parameter: one node can serve calls that name different collections of its database. The first document write calls Chroma's get-or-create collection operation and attaches the `cosine` `hnsw:space` metadata. An existing collection keeps the space it was created with; to move one to cosine, create and migrate to a new collection instead of expecting this node to alter the existing index.

### Document lane and tool embeddings

Every document-lane chunk needs an embedding; the store raises an error when it is absent. A semantic question needs an embedding too, while keyword containment works from the question text. This is intentionally different from an agent `upsert`, which can ask the node's bound embedding provider to create a missing vector.

Use the bound provider for an agent that must add or search information without manually supplying embeddings. If an agent tool fails for a vector-related reason while document-lane storage succeeds, inspect that binding and the tool payload before changing Chroma configuration.

### Tool Server Name

The name defaults to `chroma` and labels this store in tool-response messages. Pipeline agents address all eight functions listed above by node ID, for example `<node id>.search` or `<node id>.restore`; changing this label does not change those addresses.

## Authentication

The node's configuration names no server and no token. It declares that it needs a **Chroma connection**: a keyring entry that holds

| Field           | What it is                                                                                                   |
| --------------- | ------------------------------------------------------------------------------------------------------------ |
| `url`           | Where the server runs, with its port: `https://api.trychroma.com` for Chroma Cloud, or your own server, such as `http://localhost:8000`. `https://` for a server over TLS, `http://` for one over plain HTTP |
| `apikey`        | Optional (secret): a Chroma Cloud API key, or the token your own server's token authentication takes in `X-Chroma-Token`. Leave it empty for a server that takes no token |
| `bearerToken`   | Optional (secret): for a server set to read its token from `Authorization` (`CHROMA_AUTH_TOKEN_TRANSPORT_HEADER=Authorization`), sent as `Authorization: Bearer <token>` |
| `caCertificate` | Optional: the PEM certificate of the CA that issued your server's certificate, for a server behind a private CA |
| `scopes`        | The tenants and databases the connection may reach. The node's tenant and database must both be allowed. A new connection allows every tenant and database; an empty list allows none |

Connections are added under **Settings › Agent Connections**. A connection belongs to one level: a person, a team or the workspace. The node names its connection in its config (`"connection": "<name>"`), and a run finds that name as the person's own connection, else their home team's, else the workspace's. A run whose name finds no connection of this type, or whose connection does not allow the node's tenant and database, does not start: the refusal names the node and what is missing.

On a self-hosted (OSS) server a connection may point at `localhost` or an address on your own network.

The token is the connection's, kept encrypted in the server's keyring. The node fetches its connection when the pipeline starts and opens chromadb's own client on it, which sends every request straight to the connection's URL with the token in `X-Chroma-Token` (or `Authorization: Bearer`). Opening asks Chroma for its identity, the tenant and the database, so a server that cannot be reached, or a token, tenant or database it refuses, fails the pipeline's start. What the node can do in Chroma is what its token can: give the token only the tenants and databases the node should reach.

The client verifies the server's certificate, against the connection's CA certificate when it has one, and against the usual public roots otherwise. The engine's `CHROMA_SERVER_SSL_VERIFY`, `CHROMA_CLIENT_AUTH_PROVIDER`, `CHROMA_CLIENT_AUTH_CREDENTIALS` and `CHROMA_AUTH_TOKEN_TRANSPORT_HEADER` no longer change the node, and the node does not read them (it used to warn when one was set). No other `CHROMA_*` variable, and no `.env` file, changes the node's client settings: its connection pool takes chromadb's defaults (`CHROMA_HTTP_KEEPALIVE_SECS`, `CHROMA_HTTP_MAX_CONNECTIONS` and the like are not read), and Chroma's anonymous telemetry is off.

The node no longer reads `ROCKETRIDE_CHROMA_APIKEY`: put that key on the Chroma connection, as its API key or token.

A failed connection names the tenant and database, says to check the node's Chroma connection, and gives the reason: Chroma's message, or what failed.

## Notes

### Server compatibility

When the server reports a version, this node requires Chroma 0.6 or later. An unparseable or unavailable version does not block connection, but an identified older server is rejected with an upgrade message. This protects against an older server failing later with a confusing client compatibility error.

### Ingestion, replacement, and rendering

Every ingested chunk needs an embedding. Inserts are batched and flush at 500 chunks or when the accumulated payload exceeds the configured limit. A chunk with `chunkId` 0 causes older chunks with the same `objectId` to be deleted before the new chunks are upserted, so a re-ingest replaces an object rather than adding a second copy. Each chunk is written under an ID made from its object ID and chunk ID, so a batch without chunk 0 that repeats a stored chunk number replaces that chunk; chunks written before this keying have random IDs, and such a batch adds a second copy beside them until the object is written again from chunk 0. A batch is written in several requests, not in one transaction, so a write that fails part way can leave old and new chunks of an object mixed. A chunk of a soft-deleted object is written live, and the `upsert` tool reply lists the object in `was_trashed`: the `upsert` tool first asks Chroma which of its objects are in the trash, which a write on the `documents` lane does not. When that read fails, the write goes on and the reply carries `"trash_checked": false`.

Soft deletion marks the metadata and hides a document from default search; hard deletion removes it. Rendering reconstructs an object in chunk-ID order and reads it in configured windows, tolerating gaps in the sequence. That makes the render path appropriate for a large stored document, not a guarantee that all chunks are contiguous.

The stable identifiers for lifecycle operations are the metadata `objectId` and `chunkId`, from which the Chroma record ID is made. Keep those metadata values consistent across imports to make replacement, filters, and rendering predictable.

### Search result interpretation

Chroma reports distances, which the node converts to the score carried by a returned document, higher for a closer match. The conversion follows the collection's own `hnsw:space`: cosine maps to `[0, 1]`, while a legacy `l2` or `ip` collection takes a different conversion, so a numeric threshold has meaning only within one collection's metric.

When semantic results are unexpectedly empty, verify the query embedding, the collection metric, the `isDeleted` filter, and the `0.20` hard floor in that order. When keyword results are unexpectedly empty, verify the search text and document containment rather than the vector score.

### Agent tool dependency

Agent semantic search and automatic tool upserts require the node's bound embedding provider unless the tool request supplies an embedding itself. If a tool returns an embedding-related error while the pipeline path works, check the tool binding rather than the node's Chroma connection.

## Upstream docs

- [Chroma documentation](https://docs.trychroma.com/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `tenant` | `string` | **Tenant**<br/>The Chroma tenant the collection is in: your Chroma Cloud tenant's ID, or default_tenant on your own server unless it has others. The node's connection must allow it. Leave it empty to use the one tenant the connection allows. |  |
| `database` | `string` | **Database**<br/>The Chroma database the collection is in: your Chroma Cloud database's name, or default_database on your own server unless it has others. The node's connection must allow it. Leave it empty to use the one database the connection allows. |  |
| `score` | `number` | **Retrieval Score**<br/>Minumum retrieval score | `0.5` |
| `collection` | `string` | **Collection**<br/>Enter the name of the collection | `"ROCKETRIDE"` |
| `top_k` | `integer` | **Top K**<br/>Chroma only: overrides the caller's retrieval limit in either direction (raising or lowering it) for semantic and keyword search; an integer from 1 to 1000, and when left unset the caller's own limit applies. |  |
| `serverName` | `string` | **Tool Server Name**<br/>Label for this store in tool-response messages (for example, a refused write names chroma.delete). Pipeline agents address the available functions as node-id.function; apps use the function name and node ID. Changing this label does not change those addresses. See the node README for the available functions and their tool-exposure and write-permission settings. | `"chroma"` |

## Dependencies

- `chromadb-client` `==1.5.9`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/store_chroma)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
