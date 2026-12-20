# store_atlas

A RocketRide vector store for MongoDB Atlas that stores embedded document chunks and retrieves matching content in a pipeline or through an agent tool.

## About MongoDB Atlas

MongoDB Atlas is a managed database service. This node stores documents in an Atlas collection, uses MongoDB text search for keyword queries, and creates an Atlas vector search index for embedding queries. It is the Atlas-specific option in the vector-store family, not a general connector for arbitrary MongoDB deployments.

## What it does

The node ingests embedded chunks into a MongoDB Atlas collection and searches them for incoming questions. Semantic questions use an Atlas `$vectorSearch` aggregation; keyword questions use MongoDB full-text search. It also offers the eight agent tools listed below, including document retrieval, statistics, trash and restore, subject to the tool-exposure and write-permission settings.

Choose it when your RocketRide store belongs in an Atlas collection and you want both retrieval paths from one node. Use a different store node for a collection hosted by a different database engine; this implementation creates Atlas-specific metadata, text, and vector indexes on first ingest.

An embedding node must run before the document lane. Ingesting a chunk without an embedding fails, while semantic questions likewise require an embedding. The first write creates the collection when needed and sizes the vector search index from that embedding's dimension.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `documents` | — | Store pre-embedded document chunks. |
| `questions` | `documents` | Emit matching documents. |
| `questions` | `answers` | Emit matching documents as answers. |
| `questions` | `questions` | Enrich the question with matching documents. |

## As a tool

Pipeline agents address the functions below as `<node id>.<function>`. The configured tool server name (default `atlas`) labels tool-response messages.

| Function | Description |
| --- | --- |
| `search` | Search the collection for matching documents. |
| `objdir` | Lists the distinct parent paths of active documents in the collection as a map of parent path to one object ID each; accepts optional `parent` (a case-insensitive pattern, not an exact path), `offset`, and `limit` (default and cap 1000). `offset` and `limit` count documents, not paths: documents that share a parent path appear as one entry, so a page can hold fewer than `limit` entries while more follow. |
| `get` | Returns up to `limit` chunks (default and cap 100) of one document by `object_id`, ordered by chunk ID, with `total`, `has_more`, and `truncated`; an object ID the store does not hold, or one in the trash, returns a failure object. |
| `stats` | Returns the collection's count as this store reports it, `document_count` (null on this store, which does not list documents), the embedding model name, and the vector size. |
| `upsert` | Add or update documents in the collection. |
| `delete` | Remove documents by object ID. |
| `soft_delete` | Moves the documents of a non-empty `object_ids` array to the trash, keeping their chunks; the reply echoes the distinct IDs, and `matched_chunks` is null on this store. |
| `restore` | Takes the documents of a non-empty `object_ids` array out of the trash. A document removed with `delete` cannot be restored. |

`search` and an `upsert` without a supplied embedding use the node's bound embedding provider. Tool invocations do not flow through the pipeline's embedding lane, so bind that provider when agents should create or search vectors automatically. Agents distinguish multiple Atlas nodes by their pipeline node IDs.

`search` accepts an optional `filter` object honoring only `objectId`, `nodeId` and `parent`; any other key is rejected. `upsert` accepts an optional `metadata` object storing `nodeId`, `parent` and `chunkId`; `nodeId` defaults to `"vectordb_tool"`, `parent` to `"/"`, and `chunkId` to the document's position among the chunks sent for its object ID in the call (0 for the first), and an explicit `chunkId` may not repeat within the call.

## Configuration

Provide the Atlas connection URI, database, collection, and retrieval score. The node creates the collection and its indexes when it first receives documents. Keep those index choices stable for an existing collection; this implementation checks for an index name but does not rebuild a differently shaped vector index for you.

### Connection URI, database, and collection

The host is a MongoDB SRV URI in the form `mongodb+srv://user:password@cluster.example.mongodb.net`, optionally followed by a path and query options such as `/?retryWrites=true`. The URI carries the credentials; the node has no separate API key. Left empty, the node uses a MongoDB Atlas connection instead (see [Agent Connections](#agent-connections)). The runtime client is constructed from the URI, including its credentials. Use this node only with an Atlas endpoint that supports the indexes it creates; a connection string for some other MongoDB deployment is not an equivalent replacement.

**CA certificate** (optional) is the PEM certificate of the CA behind the server's own certificate, for a server behind a private CA or with a self-signed certificate. It is trusted beside the machine's usual roots and the server's outbound CA, never instead of them, and giving one turns TLS on for a URI that does not already. A URI that turns TLS off (`tls=false` or `ssl=false`) cannot take one: remove that option, or set `tls=true`, before adding the CA. The server's outbound CA never turns TLS on for such a URI. It takes the place of a `tlsCAFile` in the URI, which the node refuses.

Database names cannot contain `/`, `\\`, spaces, quotes, `$`, `*`, `<`, `>`, `:`, `|`, or `?`, and are at most 64 characters. Collection names cannot start with `system.`, cannot contain `$`, and are at most 120 characters. Correct invalid names before saving: the validation is intended to catch a doomed deployment rather than let the first ingest fail later.

### Vector indexes and similarity

On first ingestion the node creates ordinary metadata indexes, a text index on `content`, and a vector search index named `vector_index`. That vector index takes its dimension from the incoming embeddings. The similarity metric is pinned to `cosine` by the driver and is not configurable. Keep the embedding dimension aligned with the vectors you will query; changing either after collection creation calls for a new compatible index or collection.

The implementation logs and continues if Atlas rejects vector-index creation, with a message that it may need to be created in Atlas. If semantic retrieval then fails while keyword retrieval works, inspect the Atlas vector index rather than changing the question text. The node also builds metadata indexes and a text index, so first ingest is doing setup work as well as writing data.

### Retrieval score and result windows

Semantic search requests ten candidates for every requested result and returns the requested limit (25 when none is supplied). It does not support a non-zero offset. Use keyword search when you need offset/limit paging; it uses text score, supports both, and defaults its limit to 25.

The configured score should be tuned for relevance, but it is not the only safeguard: returned semantic scores are normalized and anything below `0.20` is dropped. Raise the score when unrelated chunks reach a prompt; lower it when useful context is missing, but do not expect a setting below the hard floor to return weaker hits. Cosine results are normalized differently from the other supported metrics, another reason not to change the metric casually on an established collection.

### First ingest and index readiness

The first ingest both stores documents and attempts the Atlas setup: ordinary metadata indexes, a `content` text index, and the vector search index. For an established collection, make sure the configured vector-index name and metric describe the index you already operate. The node checks whether that named search index exists; it does not assume that a different existing index is usable.

Atlas may reject creation of the vector index while leaving the collection available. The implementation logs that condition and continues, which can make keyword search appear healthy while semantic search is unavailable. Treat that split result as an index-readiness issue, and create or repair the Atlas vector index before tuning retrieval settings.

### Object replacement and batch sizing

An incoming `chunkId` 0 identifies the start of an object replacement. The node deletes stored chunks for each such `objectId` before inserting the batch, then stores every new chunk with generated `_id`, embedding, text, and metadata. Send complete replacement batches together; sending only a new top-level chunk removes the older object chunks by design.

The implementation flushes an insert batch at 500 documents or when its accumulated object size exceeds the payload limit. That makes large imports incremental without changing retrieval semantics. When diagnosing a partial import, check the source batch and the first chunk's metadata rather than assuming every call is one atomic object write.

### Tool Server Name

The name defaults to `atlas` and labels this store in tool-response messages. Pipeline agents address all eight functions listed above by node ID, for example `<node id>.search` or `<node id>.restore`; changing this label does not change those addresses.

### Expose as tools

On by default. When off, the node offers no tool functions: an agent does not see them, and an app's call fails with the engine's "No handler found for tool" error. The documents and questions lanes are unaffected. It is the node's setting, not a per-call parameter: a call cannot change it.

### Allow writes through tools

On by default, and read only while Expose as tools is on. When off, `upsert`, `delete`, `soft_delete`, and `restore` are not offered, in the same way. `search`, `objdir`, `get`, and `stats` keep working, and the documents lane still writes. Turn it off when the pipeline's agents and apps should only read the store. Like Expose as tools, it is the node's setting and a call cannot change it.

## Authentication

Supply the MongoDB SRV URI, including its credentials, as the host value; it is the only credential the node takes, and the runtime client is constructed from it. The node has no separate local or unauthenticated profile.

### Agent Connections

With **Connection string** empty, the node holds no credential of its own: it uses the connection string a **MongoDB Atlas** connection holds (Settings > Agent Connections > Add connection > MongoDB Atlas, then choose it for the node, for yourself, your team or the workspace). The connection holds the connection string only; the database, the collection and every other setting stay the node's. The node fetches the connection when the pipeline starts and keeps its client until the pipeline ends; the user name and password go only to the cluster the string names. The connection's string is checked as the node's own is (below). A pipeline whose node has neither a connection string nor a connection fails to start with a sentence naming what to do. The node's **CA certificate** setting is used for the connection's cluster as for its own string. Every pipeline saved with a connection string runs exactly as before and asks for no connection.

The node signs in only with what the URI itself holds: a user name and password (SCRAM, the default, or PLAIN), or for `authMechanism=MONGODB-AWS` an AWS key and secret as the user name and password. A URI whose `authMechanism` would sign in with what the engine holds (`MONGODB-OIDC`, `GSSAPI`, `MONGODB-X509`, or `MONGODB-AWS` without a key and secret in the URI), or whose `authMechanismProperties` names `ENVIRONMENT` or a token file, is named in a warning when it is saved and refused when the node starts. The same holds for a TLS option pymongo reads from the engine's disk (`tlsCertificateKeyFile`, `tlsCAFile`, `tlsCRLFile`; the refusal of `tlsCAFile` names the **CA certificate** setting in its place), for one that turns off the check of the cluster's certificate or name (`tlsInsecure`, `tlsAllowInvalidCertificates`, `tlsAllowInvalidHostnames`, unless set to `false`), and for an option part holding a second `?`. The warning and the refusal name the option and never the URI.

## Notes

### Filters, lifecycle, and rendering

Both search modes apply filters for node, parent, permissions, object, table, and chunk information. Default filters also require `meta.isDeleted` to be false, so soft-deleted chunks remain stored but do not appear in ordinary searches. `markDeleted` and `markActive` toggle that flag, while `remove` permanently deletes the selected objects.

When a batch includes `chunkId` 0 for an object, the node removes all older chunks for that object before inserting the new batch. This is replacement behavior for a full re-ingest, not an append-only import. Inserts flush at 500 documents or when their accumulated Python object size passes the configured payload limit. Rendering an object rebuilds its text by chunk ID in windows, so it can handle large multi-chunk documents.

Rendering does not query an application-level full-text document. Instead, it fetches matching chunks by object and chunk range, places them into their chunk-ID positions, and joins the available content. Gaps therefore remain gaps rather than shifting later chunks into earlier positions.

### Search-mode selection

Semantic search is appropriate when matching meaning across different wording, but it requires a compatible question embedding and cannot page with a non-zero offset. Keyword search uses the collection's text index and is the better choice for literal terms or page-by-page inspection. Both modes honor the document filters, so a missing result can be caused by metadata selection or soft deletion as well as ranking.

### Agent tool behavior

The agent `search` function performs semantic retrieval and the agent `upsert` function can use a supplied vector or a bound embedding provider. `delete` permanently removes by object ID. Pipeline node IDs distinguish the functions when several Atlas stores are attached to one agent.

## Upstream docs

- [MongoDB Atlas documentation](https://www.mongodb.com/docs/atlas/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `host` | `string` | **Connection string**<br/>Enter the MongoDB SRV connection string e.g. mongodb+srv://<user>:<password>@<cluster>.<id>.mongodb.net/?retryWrites=true. Leave it empty to use a MongoDB Atlas connection (Settings > Agent Connections) instead. |  |
| `caCertificate` | `string` | **CA certificate (optional)**<br/>The PEM certificate of the CA that issued your MongoDB server's own certificate, for a server behind a private CA or with a self-signed certificate. It is trusted beside the usual trusted roots and the server's outbound CA, never instead of them. Giving one turns TLS on for a connection string that does not already; remove a tls=false (or ssl=false) from the string, or set tls=true, before adding one. At most 64 KB. |  |
| `score` | `number` | **Retrieval Score**<br/>Minumum retrieval score | `0.7` |
| `database` | `string` | **Database**<br/>Enter the name of the database | `"rocketride_db"` |
| `collection` | `string` | **Collection**<br/>Enter the name of the collection | `"ROCKETRIDE"` |
| `serverName` | `string` | **Tool Server Name**<br/>Label for this store in tool-response messages (for example, a refused write names atlas.delete). Pipeline agents address the available functions as node-id.function; apps use the function name and node ID. Changing this label does not change those addresses. See the node README for the available functions and their tool-exposure and write-permission settings. | `"atlas"` |
| `expose_tools` | `boolean` | **Expose as tools**<br/>Offer this store to agents and apps as tool functions: search, objdir, get and stats, and list_documents on a store that can list its documents, plus upsert, delete, soft_delete and restore while writes through tools are allowed. Turn it off to offer none. The documents and questions lanes are unaffected. | `true` |
| `allow_write` | `boolean` | **Allow writes through tools**<br/>Permit the upsert, delete, soft_delete and restore tool functions to change this store. Applies only while Expose as tools is on. Turn it off to leave agents and apps the read functions only; the documents lane still writes. | `true` |

## Dependencies

- `pymongo`
- `dnspython`
- `pydantic`
- `urllib3`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/store_atlas)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
