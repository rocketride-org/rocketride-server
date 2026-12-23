# store_milvus

A RocketRide vector-store node that stores embedded document chunks in Milvus and retrieves them by semantic or keyword search. Use it when a pipeline or agent needs a Milvus-backed document store.

## About Milvus

Milvus is a vector database for storing embeddings and finding similar vectors.
It is designed for vector-search workloads and supports structured fields alongside
vector data. Use it when your team has chosen Milvus as the place to operate its
retrieval data, whether the service is self-managed or hosted.

## What it does

The node accepts embedded documents on its `documents` lane and can retrieve matching documents for incoming questions. It also exposes the same store to an agent as tools. The collection is created when documents are first added, and incoming chunks without embeddings are rejected. Pick it over the other vector-store nodes when Milvus is the database already available to the workload, or when its collection and index model is the model your operators need to manage.

At creation, the driver makes an `id` scalar index and an `IVF_FLAT` vector index with `nlist` 1024. It stores the document content and metadata with the vector, so metadata filters and keyword retrieval can operate over the same collection.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `documents` | — | Store embedded document chunks. |
| `questions` | `documents` | Return matching documents. |
| `questions` | `answers` | Return matching documents as answers. |
| `questions` | `questions` | Enrich questions with matching documents. |

## As a tool

The configured tool-server name defaults to `milvus`.

| Function | Description |
| --- | --- |
| `search` | Searches the store for a non-empty `query`; accepts optional `top_k` and metadata `filter`, and returns matching content, metadata, and scores. |
| `objdir` | Lists the distinct parent paths of active documents in the collection as a map of parent path to one object ID each; accepts optional `parent` (exact match), `offset`, and `limit` (default and cap 1000). `offset` and `limit` count documents, not paths: documents that share a parent path appear as one entry, so a page can hold fewer than `limit` entries while more follow. |
| `get` | Returns up to `limit` chunks (default and cap 100) of one document by `object_id`, ordered by chunk ID, with `total`, `has_more`, and `truncated`; an object ID the store does not hold, or one in the trash, returns a failure object. |
| `stats` | Returns the collection's count as this store reports it, `document_count` (null on this store, which does not list documents), the embedding model name, and the vector size. |
| `upsert` | Adds or updates a non-empty `documents` array. Each document requires content and an object ID; it can provide an embedding and embedding model or use the bound embedding provider. A document in the trash comes back: its new chunks are active and the reply lists it in `was_trashed`; a call without its chunk 0 leaves its other chunks in the trash. |
| `delete` | Deletes documents for a non-empty `object_ids` array and returns the deleted count. |
| `soft_delete` | Moves the documents of a non-empty `object_ids` array to the trash, keeping their chunks; the reply echoes the distinct IDs, and `matched_chunks` is null on this store. |
| `restore` | Takes the documents of a non-empty `object_ids` array out of the trash. A document removed with `delete` cannot be restored. |

Each new chunk is stored with the time it was written: `ingestedAt`, in UTC, taken from the server that runs the node, once for all chunks of one write, in place of any the document brings along. `get` returns it with each chunk, and `stats` says `records_ingestion_time: true`. Chunks written before the node recorded it have none and show none; the time of a chunk that is written again is the new one, and `soft_delete` and `restore` keep it. Nothing sorts or filters on it. It adds about 40 bytes to the metadata, so a chunk just under the store's size cap for metadata can now be refused. No field is added to the collection: the time is one more key of the JSON `meta` field.

Two functions other stores have are not offered here. `list_documents`: a Milvus query cannot group or order by the object ID in the JSON `meta` field, so each page would read every chunk's metadata. `purge`: Milvus runs a filtered delete as a read of the matching row IDs followed by a delete by ID, so a chunk written live under its ID between the two would be removed with the trash. Use `delete`, which removes documents whether or not they are trashed.

`search` requires a bound embedding provider for semantic similarity search. The functions return a failure object when their required input or an embedding cannot be obtained; `get` answers an unknown object ID the same way.

`search` accepts an optional `filter` object honoring only `objectId`, `nodeId` and `parent`; any other key is rejected. `upsert` accepts an optional `metadata` object storing `nodeId`, `parent` and `chunkId`; `nodeId` defaults to `"vectordb_tool"`, `parent` to `"/"`, and `chunkId` to the document's position among the chunks sent for its object ID in the call (0 for the first), and an explicit `chunkId` may not repeat within the call.

## Configuration

Configure the collection, the retrieval score and the tool-server name; where the server is belongs to the connection.

### Connection

The node reaches Milvus through an Agent Connections connection of the `milvus` type, which the node names in its settings (yours, your team's or the workspace's, added in Settings > Agent Connections; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node's config holds no server and no key; a run whose node names no Milvus connection is refused at start.

The connection holds:

- **URL**: the cluster's address with the port it answers gRPC on, for example `https://<cluster>.zillizcloud.com` (port 443 unless the URL names another) or `http://<host>:19530` for your own Milvus.
- **API key or token**: a Zilliz Cloud API key, or `user:password` for a Milvus with authentication on. Leave it empty for a Milvus that takes no key; the calls then carry no `authorization` at all.
- **CA certificate**: optional, the PEM certificate of the CA that issued the cluster's certificate, for a cluster behind a private CA. The cluster's certificate is checked against it; without one, against the usual public roots.

The node fetches its connection when the pipeline starts and builds pymilvus's own client from it, which calls the cluster over gRPC with the key in each call's metadata. Milvus checks each call against the key's privileges: the node reaches every collection, and can do everything, the key can, so give the node a key limited to its collections.

### Collection

The collection is the destination for stored chunks. The save-time probe accepts names from 1 to 255 characters that begin with a letter or underscore and then use only letters, digits, or underscores. A collection is created when the first documents are added, using their vector size. Change it to isolate a corpus or embedding space; changing it points this node at a different store, rather than partitioning data within the old one. A save warning about the name means the collection will not start successfully until it follows the identifier rule.

### Similarity and retrieval score

The metric is not configurable: the driver builds every vector index with `COSINE`, and the score conversion assumes it. A collection whose index was built earlier with another metric keeps it; recreate it under a new collection name to get scores on the cosine scale.

The retrieval score (`score`, default `0.7`) filters converted result scores. The driver converts the returned cosine value to `(distance + 1) / 2`. Raise the score when retrieved context is noisy or unrelated; lower it when the expected source material is absent. The tradeoff is recall versus the amount of weak context passed downstream.

### Write batch size and timeout

The driver uses a fixed 60-second connection timeout and writes chunks in batches of 50. Neither is a node setting. The timeout bounds connecting (and reconnecting after the channel fails), and a document removal; other calls carry no deadline of their own. A timeout at startup points at a connection whose URL, port or key does not match the server, or a remote service too slow to answer within that window.

### Tool Server Name

The tool-server name defaults to `milvus` and labels this store in tool-response messages. Pipeline agents address all eight functions listed above by node ID, for example `<node id>.search` or `<node id>.restore`; changing this label does not change those addresses.

## Authentication

The key is the connection's (see Connection): the node reads none from its config, the environment or a file.

## Notes

### Search and document lifecycle

Semantic search requires an embedding and does not accept a non-zero offset. Keyword search uses the same metadata filters as retrieval. A batch that holds an object's chunk 0 deletes that object's existing chunks before the new chunks are inserted, so a re-ingest replaces the object (if Milvus refuses that delete, the node logs it at debug level only and the old chunks stay beside the new ones); a batch without chunk 0 adds its chunks to the stored ones, so an object written in several batches keeps them all. Each chunk is written under a Milvus ID (a 63-bit hash) made from its object ID and chunk ID, so a batch without chunk 0 that repeats a stored chunk number replaces that chunk; chunks written before this keying have random IDs, and such a batch adds a second copy beside them until the object is written again from chunk 0. A batch is written in several requests, not in one transaction, so a write that fails part way can leave old and new chunks of an object mixed. A chunk of a soft-deleted object is written live, and the `upsert` tool reply lists the object in `was_trashed`: the tool first asks Milvus which of its objects are in the trash, which a write on the `documents` lane does not. That read sees this process's own changes at once and another process's within a few seconds; when it fails, the write goes on and the reply carries `"trash_checked": false`. A write whose ID already holds another object's chunk is refused before anything is deleted or written. The store can mark chunks deleted or active, and its default filters exclude marked-deleted chunks.

Milvus inserts chunks in batches of 50. A semantic search against an existing
collection also checks the embedding model before querying, so a model or vector
dimension mismatch is surfaced instead of silently mixing incompatible vectors.

The store maps metadata such as node, parent, object, permission, table, and
deletion state into Milvus filter expressions. Searches exclude soft-deleted
chunks unless a caller explicitly requests deleted content. This is useful when
one collection holds multiple sources: use the normal metadata filters to scope
retrieval instead of creating a collection per source unless you need hard data
separation.

### Rendering

Rendering retrieves an object's chunks in `chunkId` order and sends joined text to the callback in `renderChunkSize` groups. The node's document count is a count of stored vectors (chunks).

## Upstream docs

- [Milvus documentation](https://milvus.io/docs)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `milvus.profile` | `string` | **Type of Milvus host**<br/>Connect to... | `"cloud"` |
| `milvus.provider` | `string` |  | const: `"milvus"` |
| `milvus.serverName` | `string` | **Tool Server Name**<br/>Label for this store in tool-response messages (for example, a refused write names milvus.delete). Pipeline agents address the available functions as node-id.function; apps use the function name and node ID. Changing this label does not change those addresses. See the node README for the available functions and their tool-exposure and write-permission settings. | `"milvus"` |
| `vector.cloud.host` |  | Enter the server IP address e.g. <your-instance-name>.<region>.zillizcloud.com |  |
| `vector.cloud.port` |  |  | `443` |
| `vector.local.host` |  |  | `"localhost"` |
| `vector.local.port` |  |  | `19530` |

## Dependencies

- `environs`
- `marshmallow`
- `grpcio`
- `milvus-lite` `; platform_system != "Windows"`
- `pandas`
- `protobuf`
- `ujson`
- `pymilvus`
- `numpy`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/store_milvus)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
