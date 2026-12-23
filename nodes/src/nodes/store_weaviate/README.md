# store_weaviate

A RocketRide vector-store node that stores embedded document chunks in Weaviate and retrieves them by semantic or keyword search. Use it when a pipeline or agent needs a Weaviate-backed document store.

## About Weaviate

Weaviate is a vector database for storing data with embeddings and structured
properties. It supports vector search and filtered retrieval over collections.
Use it when a team has selected Weaviate for its retrieval data and wants a
RocketRide pipeline or agent to use the same collection.

## What it does

The node accepts embedded documents on its `documents` lane and can retrieve matching documents for incoming questions. It also exposes the store to an agent as tools. A collection is created when documents are first added, and incoming chunks without embeddings are rejected. Pick it over the sibling vector stores when Weaviate is the database the workload already operates, including when the node should use Weaviate's local REST and gRPC connection or its cloud connection.

The driver creates the collection without a vectorizer and gives it an HNSW vector index. It stores document content and metadata as collection properties, allowing semantic or keyword retrieval with the same metadata filters.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `documents` | — | Store embedded document chunks. |
| `questions` | `documents` | Return matching documents. |
| `questions` | `answers` | Return matching documents as answers. |
| `questions` | `questions` | Enrich questions with matching documents. |

## As a tool

The configured tool-server name defaults to `weaviate`.

| Function | Description |
| --- | --- |
| `search` | Searches the store for a non-empty `query`; accepts optional `top_k` and metadata `filter`, and returns matching content, metadata, and scores. |
| `objdir` | Lists the distinct parent paths of active documents in the collection as a map of parent path to one object ID each; accepts optional `parent` (matched by its words, see below), `offset`, and `limit` (default and cap 1000). `offset` and `limit` count documents, not paths: documents that share a parent path appear as one entry, so a page can hold fewer than `limit` entries while more follow. |
| `get` | Returns up to `limit` chunks (default and cap 100) of one document by `object_id`, ordered by chunk ID, with `total`, `has_more`, and `truncated`; an object ID the store does not hold, or one in the trash, returns a failure object. |
| `stats` | Returns the collection's count as this store reports it, `document_count` (null on this store, which does not list documents), the embedding model name, and the vector size. |
| `upsert` | Adds or updates a non-empty `documents` array. Each document requires content and an object ID; it can provide an embedding and embedding model or use the bound embedding provider. |
| `delete` | Deletes documents for a non-empty `object_ids` array and returns the deleted count. |
| `soft_delete` | Moves the documents of a non-empty `object_ids` array to the trash, keeping their chunks; the reply echoes the distinct IDs, and `matched_chunks` is null on this store. |
| `restore` | Takes the documents of a non-empty `object_ids` array out of the trash. A document removed with `delete` cannot be restored. |

**Known problem, not fixed: IDs and paths are matched by their words, not as whole strings.** This node's collections index `objectId`, `parent` and `nodeId` as word-tokenized text, so a value also matches every stored value that contains all of its words, whatever their case, order or separators. If the collection holds `report-2024` or `Report final`, then for the ID `report`:

- `get` returns their chunks too, mixed with the document's own or, when no `report` is stored, in its place. Rendering an object's text mixes them the same way.
- `search` with `objectId` in its `filter` returns matches from them.
- `delete`, `soft_delete` and `restore` act on them as well.
- writing `report` with its chunk 0, through `upsert` or the `documents` lane, first deletes their stored chunks.

The `parent` of `objdir` and the `parent` and `nodeId` of a `search` filter match the same way: `/docs` also matches `/docs/2024` and `/old/docs`. Do not use them, or an object ID, to keep one user's documents from another.

Collections whose object IDs share words are exposed: file names, titles, numbered names. UUIDs and hashes are in practice safe, since no other ID holds all of their parts. Until this is fixed, which needs a new property or a new collection, use such IDs, and check the `objectId` in the metadata of each chunk that `get` or `search` returns.

The collection has a fixed list of properties and the node adds none to one that exists, so this store does not record when a chunk was written: `stats` says `records_ingestion_time: false`, and a time a document brings along from another store is left out.

Two functions other stores have are not offered here. `purge` would remove the trash of those other documents too. `list_documents`: Weaviate can count chunks per object ID, but only as the largest groups first, without an offset or the parent path, so it cannot answer an ordered page.

`search` requires a bound embedding provider for semantic similarity search. The functions return a failure object when their required input or an embedding cannot be obtained; `get` answers an unknown object ID the same way.

`search` accepts an optional `filter` object honoring only `objectId`, `nodeId` and `parent`; any other key is rejected. `upsert` accepts an optional `metadata` object storing `nodeId`, `parent` and `chunkId`; `nodeId` defaults to `"vectordb_tool"`, `parent` to `"/"`, and `chunkId` to the document's position among the chunks sent for its object ID in the call (0 for the first), and an explicit `chunkId` may not repeat within the call.

## Profiles

Default: **Your own Weaviate server** (`local`).

The node's **Type of Weaviate host** says how the client connects; where Weaviate answers, and the key, are the node's Weaviate connection's (see Authentication).

| Profile | How the node connects | What it reads from the connection |
| --- | --- | --- |
| Your own Weaviate server **(default)** | REST on the URL's host and port, gRPC on the connection's gRPC port | `url` (a URL with no port is reached on `8080`), `grpcPort` (default `50051`), `apikey` when it holds one |
| Weaviate cloud server | Weaviate Cloud's own connection to the cluster | `url` (the cluster URL), `apikey` (required) |

## Configuration

Choose the host type, then the collection and, if needed, the retrieval score. The node holds no host, port or key: they are the fields of its Weaviate connection. The host type changes the connection method, so decide which service you are connecting to before adjusting search settings.

### Host type, connection, and first use

The runtime takes the connection's URL, trims whitespace, strips a leading
`http://` or `https://`, and removes trailing slashes. Cloud mode opens Weaviate
Cloud's connection to what is left with the connection's API key; a connection
with no key is refused before any client opens: "Weaviate: Weaviate Cloud needs
an API key: check the connection chosen for this node in Agent Connections".
Local mode reads the host and the REST port from the URL (`8080` when it names
none) and the gRPC port from the connection (`50051` when it names none), and
sends the connection's API key when it holds one: an own server that takes a key
works (before the connection, this host type had no key field, so it did not),
and one that takes none is reached with no key. A URL that starts with
`https://` is reached over TLS for both REST and gRPC; `http://` or no scheme
is plain HTTP and an insecure gRPC channel, key included, as a local server
usually answers. Use the local host type
for a service that exposes both endpoints. Saving the node never contacts
Weaviate: the client is opened once when the pipeline starts, shared by every
collection the pipeline's calls use and closed when the pipeline ends; it takes
no proxy or trust roots from the server's environment. A failure to open it is
named in one sentence: "Weaviate: could not reach Weaviate (unreachable): check
the URL of the connection chosen for this node in Agent Connections" ("... check
the gRPC port of the connection chosen for this node in Agent Connections" when
an own server's gRPC check fails, and `timed out` or `TLS refused` in place of
`unreachable`), or "Weaviate: Weaviate refused the key: check the API key of the
connection chosen for this node in Agent Connections". Either can also mean the
node's Type of Weaviate host does not match the service. A 403, which Weaviate
sends for a key it knows whose roles do not permit the call, is not a refused
key: it reads "Weaviate: Weaviate answered with an error (HTTP 403): " followed
by Weaviate's own explanation, with any address or key in it removed (any other
HTTP error status reads the same way). The client's own error is written to the
engine log at debug level, its type and its text with any address or key
removed.

### Collection

The collection is the destination for stored chunks and is created with no vectorizer and an HNSW vector index when first needed. The save-time check requires a name that begins with an uppercase letter and then contains only letters, digits, or underscores; it is a local check and does not ask Weaviate whether the collection exists. Change it to isolate a corpus or embedding space; it directs the node to a different collection rather than creating a logical partition. A save warns about a name that begins lowercase or contains punctuation.

### Similarity and retrieval score

The runtime accepts `cosine`, `dot`, `l2-squared`, `hamming`, or `manhattan` as the similarity setting, defaulting to `cosine`; another value stops initialization. It passes the selected value to the HNSW index when it creates a collection, so make the choice match the embedding space before the first ingest. Changing the setting does not recreate an existing collection's index.

The retrieval score defaults to `0.7`, while the conversion code also drops results below a hard `0.20` before returning them. Raise the configured threshold if weak documents crowd the context; lower it when expected material is omitted, remembering that nothing below `0.20` can be returned. Cosine scores are converted from Weaviate's cosine distance as `1 - distance / 2`, so an identical vector scores `1.0`, an unrelated one `0.5` and an opposite one `0.0`; the other supported metrics use a sigmoid conversion, so threshold values are not directly comparable after a metric change.

### Connection timeouts

The client uses separate initialization, query, and insert timeouts of 30, 60,
and 120 seconds. They are fixed by this node's implementation, so a slow
connection cannot be tuned from this panel. If only large writes time out while
queries work, reduce the ingest workload or investigate the service path; if
all operations time out, start with the node's Type of Weaviate host and its
connection's URL, gRPC port, and API key instead of treating it as a
retrieval-score problem.

### Tool Server Name

The tool-server name defaults to `weaviate` and labels this store in tool-response messages. Pipeline agents address all eight functions listed above by node ID, for example `<node id>.search` or `<node id>.restore`; changing this label does not change those addresses.

## Authentication

The node's configuration names no server and no key. It declares that it needs a **Weaviate connection**: a keyring entry that holds

| Field | What it is |
| --- | --- |
| `url` | Where the Weaviate answers: the cluster URL for Weaviate Cloud (`https://<your-instance>.weaviate.cloud`), or your own server's address with its HTTP port (`http://localhost:8080`; a URL with no port is reached on `8080`) |
| `grpcPort` | Your own server's gRPC port (default `50051`); not used for Weaviate Cloud |
| `apikey` | The API key (secret). Weaviate Cloud needs one; leave it empty for your own server that takes none: the node then sends none |
| `scopes` | The collections the connection may reach. A new connection allows every collection; an empty list allows none. |

Connections are added under **Settings › Agent Connections**. An own server that takes no key also needs a connection, since it is where the address lives, as with the Qdrant and Chroma nodes. A connection belongs to one level: a person, a team or the workspace. The node names its connection in its config (`"connection": "<name>"`), and a run finds that name as the person's own connection, else their home team's, else the workspace's. A run whose name finds no connection of this type, or whose connection allows no collection at all, does not start: the refusal names the node and what is missing. A call naming a collection the connection does not allow is refused before anything is sent to Weaviate. The node sends the collection a call names with the connection's key, so the key's own roles decide what it may do there.

A pipeline saved before the node used a connection, which still stores the host, the ports or the key in the node's settings (`cloud.host`, `cloud.apikey`, `local.host`, `local.port`, `local.grpc_port`), is refused at validate and at start with `unknown config key "<key>"`: nothing converts it. Remove those settings from the node and choose a Weaviate connection for it.

The API key is the connection's, kept encrypted in the server's keyring.

## Notes

### Search and document lifecycle

Semantic search requires an embedding and does not accept a non-zero offset. Keyword search matches content with the metadata filters. A batch that holds an object's chunk 0 deletes that object's existing chunks before the new chunks are added, so a re-ingest replaces the object; a batch without chunk 0 adds its chunks to the stored ones, so an object written in several batches keeps them all. Each chunk is written under an ID made from its object ID and chunk ID, so a batch without chunk 0 that repeats a stored chunk number replaces that chunk; chunks written before this keying have IDs hashed from their content and metadata, and such a batch adds a second copy beside them until the object is written again from chunk 0. A batch is written in several requests, not in one transaction, so a write that fails part way can leave old and new chunks of an object mixed. The trash is not checked on write: a chunk of a soft-deleted object is written live, and the `upsert` tool reply carries `"trash_checked": false`. The store can mark chunks deleted or active, and its default filters exclude marked-deleted chunks.

Before semantic search, the driver checks that the collection is compatible with
the query's embedding model. The collection's batch import reports an error if
any objects failed to import, instead of silently treating a partial write as a
successful ingest.

Filters cover node, parent, permissions, object IDs, chunks, table fields, and
the deletion flag. Node, parent and object ID match by words, not exactly (see
[As a tool](#as-a-tool)). Normal queries add `isDeleted = false`, so marked-deleted
content is hidden unless a caller requests it. This lets a shared collection be
scoped at query time without using collection names as routine access filters.

### Rendering

Rendering retrieves an object's chunks in `chunkId` order and sends joined text to the callback in `renderChunkSize` groups. The node's document count is a count of stored vectors (chunks).

When a batch holds an object's chunk 0, the driver deletes that object's existing
chunks before adding the batch through Weaviate's dynamic batch API. A batch with failed
objects raises an error after the batch ends. Keep the original source
available for a retry, since the replacement behavior is not an all-or-nothing
transaction across the prior objects and the new batch.

## Upstream docs

- [Weaviate documentation](https://docs.weaviate.io/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `profile` | `string (selector)` | **Type of Weaviate host**<br/>Connect to...<br/>One of: `local`, `cloud` | `"local"` |
| `score` | `number` | **Retrieval Score**<br/>Minumum retrieval score | `0.7` |
| `collection` | `string` | **Collection**<br/>Enter the name of the collection | `"ROCKETRIDE"` |
| `serverName` | `string` | **Tool Server Name**<br/>Label for this store in tool-response messages (for example, a refused write names weaviate.delete). Pipeline agents address the available functions as node-id.function; apps use the function name and node ID. Changing this label does not change those addresses. See the node README for the available functions and their tool-exposure and write-permission settings. | `"weaviate"` |

## Dependencies

- `authlib`
- `grpcio`
- `grpcio-health-checking`
- `grpcio-tools`
- `httpx`
- `pydantic`
- `requests`
- `validators`
- `weaviate-client` `>=4.20.0`
- `numpy`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/store_weaviate)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
