# store_pinecone

A RocketRide vector-store node that stores embedded document chunks in a Pinecone index and retrieves them by semantic or keyword search. Use it when a pipeline or agent needs a Pinecone-backed document store.

## About Pinecone

Pinecone is a managed vector database for applications that search embedding
data. It organizes vectors into indexes and supports vector queries with
metadata filters. Use it when Pinecone is the service your application uses for
retrieval and you want RocketRide to store and query the same index.

## What it does

The node accepts embedded documents on its `documents` lane and can retrieve matching documents for incoming questions. It also exposes the store to an agent as tools. It creates a Pinecone index when documents are first added, and rejects incoming chunks without embeddings. Pick it over a self-managed store when the retrieval corpus belongs in a Pinecone index and its selected deployment mode is already part of the intended Pinecone setup.

The driver treats its Collection setting as the Pinecone index name. When it has to create that index, the supplied embeddings determine its dimension and the metric is always `cosine`.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `documents` | — | Store embedded document chunks. |
| `questions` | `documents` | Return matching documents. |
| `questions` | `answers` | Return matching documents as answers. |
| `questions` | `questions` | Enrich questions with matching documents. |

## As a tool

The configured tool-server name defaults to `pinecone`.

| Function | Description |
| --- | --- |
| `search` | Searches the store for a non-empty `query`; accepts optional `top_k` and metadata `filter`, and returns matching content, metadata, and scores. |
| `objdir` | Lists the distinct parent paths of active documents in the collection as a map of parent path to one object ID each; accepts optional `parent` (exact match), `offset`, and `limit` (default and cap 1000). `offset` and `limit` count documents, not paths: documents that share a parent path appear as one entry, so a page can hold fewer than `limit` entries while more follow. |
| `get` | Returns up to `limit` chunks (default and cap 100) of one document by `object_id`, ordered by chunk ID, with `total`, `has_more`, and `truncated`; an object ID the store does not hold, or one in the trash, returns a failure object. |
| `stats` | Returns the collection's count as this store reports it, `document_count` (null on this store, which does not list documents), the embedding model name, and the vector size. |
| `upsert` | Adds or updates a non-empty `documents` array. Each document requires content and an object ID; it can provide an embedding and embedding model or use the bound embedding provider. |
| `delete` | Deletes documents for a non-empty `object_ids` array and returns the deleted count. |
| `soft_delete` | Moves the documents of a non-empty `object_ids` array to the trash, keeping their chunks; the reply echoes the distinct IDs, and `matched_chunks` is null on this store. |
| `restore` | Takes the documents of a non-empty `object_ids` array out of the trash. A document removed with `delete` cannot be restored. |

Each new chunk is stored with the time it was written: `ingestedAt`, in UTC, taken from the server that runs the node, once for all chunks of one write, in place of any the document brings along. `get` returns it with each chunk, and `stats` says `records_ingestion_time: true`. Chunks written before the node recorded it have none and show none; the time of a chunk that is written again is the new one, and `soft_delete` and `restore` keep it. Nothing sorts or filters on it. It adds about 40 bytes to the metadata, so a chunk just under the store's size cap for metadata can now be refused. It is one more metadata value on each vector, which a Pinecone index takes without a change.

Two functions other stores have are not offered here. `list_documents`: Pinecone cannot group vectors by object ID, so each page would read every vector's metadata. `purge`: Pinecone is eventually consistent, so a read can miss a restore or a write made just before it, and the node could not say which documents a purge kept; Pinecone also does not document whether a filtered delete spares a vector rewritten while it runs. Use `delete`, which removes documents whether or not they are trashed.

`search` requires a bound embedding provider for semantic similarity search. The functions return a failure object when their required input or an embedding cannot be obtained; `get` answers an unknown object ID the same way.

`search` accepts an optional `filter` object honoring only `objectId`, `nodeId` and `parent`; any other key is rejected. `upsert` accepts an optional `metadata` object storing `nodeId`, `parent` and `chunkId`; `nodeId` defaults to `"vectordb_tool"`, `parent` to `"/"`, and `chunkId` to the document's position among the chunks sent for its object ID in the call (0 for the first), and an explicit `chunkId` may not repeat within the call.

## Profiles

Default: **Pinecone Serverless Dense Index** (`serverless-dense`).

| Profile | Deployment mode | Context |
| --- | --- | --- |
| Pinecone Pod-Based Index | `pod-based` | Creates a pod-based index. |
| Pinecone Serverless Dense Index **(default)** | `serverless-dense` | Creates a serverless index. |

## Configuration

Choose the profile that matches the target index and name the collection; the API key, and the collections it may reach, belong to the connection (see Connection). New indexes use the selected profile; an existing index is checked against it on the store's first call to Pinecone. The profile selection matters at creation time, while the connection's key and the collection select which existing Pinecone resource this node connects to.

### Connection

The node reaches Pinecone through an Agent Connections connection of the `pinecone` type, which the node names in its settings (yours, your team's or the workspace's, added in Settings > Agent Connections; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node's config holds no key; a run whose node names no Pinecone connection is refused at start. The connection holds:

- **API key**: the Pinecone project's API key. Pinecone's client finds each index's host from the key, so the connection names no URL.
- **Collections**: the collections (indexes) the connection may reach. With none listed it reaches none.

The collection is a parameter: a call may name another one, as long as the connection allows it. A call naming a collection the connection does not allow is refused before anything is sent, with "<connection> (<whose>) does not allow <collection>".

A pipeline saved before the key moved to the connection, which still stores `apikey` in the node's config, is refused at validate and at start with `unknown config key "apikey"`. Nothing converts it: remove the `apikey` field from the node's config and choose a Pinecone connection for the node.

### Index profile

`Pinecone Serverless Dense Index` is the default profile and creates an index
with the driver's serverless specification; `Pinecone Pod-Based Index` uses its
pod-based specification. Select the one that matches an index you already have,
or the kind of index you intend the node to create. On the store's first call
to Pinecone, the node compares an existing index's specification with the
selected profile once and warns if they do not agree; the store keeps using the
index as it is. Change the profile rather than assuming the node can change the
existing index's deployment type.

### Collection

The collection is the Pinecone index name and defaults to `rocketride`. Validation requires lowercase letters, numbers, and hyphens only; it rejects leading or trailing hyphens, consecutive hyphens, and names over 45 characters. Choose a name that identifies the one index this node will use. Change it to direct the node to a different Pinecone index, not to split a corpus inside one index; the node's connection must allow that index among its collections. A validation warning flags a name that cannot be used by the configured service.

### Similarity and retrieval score

The metric is not configurable: the driver creates every index with the `cosine` metric. An index created earlier with `euclidean` or `dotproduct` keeps its metric, and the node reads it back from the index (once, on the first semantic search) to convert the scores so that higher always means closer: a `cosine` score is Pinecone's cosine similarity as returned; a `euclidean` index's squared distance `d` becomes `1 / (1 + d)`, so an identical vector scores `1.0`; a `dotproduct` score is the raw dot product, which equals the cosine similarity only for unit-length embeddings. Recreate a legacy index under a new collection name to get cosine scores.

Retrieval Score (`score`, default `0.7`) is the minimum converted score a semantic-search result must reach; matches below it are dropped before they are returned, and the returned score is the converted one. `0.0` returns every match.

### API key

The connection's API key is trimmed before the Pinecone client is created, and a
key of blank spaces stops the node at start with "Pinecone: no API key: check the
connection chosen for this node in Agent Connections". Saving the node never
contacts Pinecone and never opens the connection: a save checks the settings'
shape and the collection name. The key is first used by
the store's first call, which names a refused key as "Pinecone: Pinecone refused
the key: check the connection chosen for this node in Agent Connections" and a
service it cannot reach as "Pinecone: could not reach Pinecone (unreachable):
check this server's network access to Pinecone" (or `timed out` / `TLS refused`
in place of `unreachable`). Every later
call to the index (query, upsert, update, delete) names the same failures in the
same words. Any other answer, a 403 included (Pinecone sends it for a valid key
whose roles, quota or a deletion-protection setting refuse the operation), reads
"Pinecone: Pinecone answered with an error (HTTP 403): " followed by Pinecone's
own explanation, with any address or key in it removed; a failure with no answer
from Pinecone reads "Pinecone: the call to Pinecone failed (" with the error's
kind and its words. The full error stays in the run log.
Rotate or replace the connection's key when authentication fails rather than
changing the collection name. Keep one key per intended service boundary when the
node should not see every index available to a broader application credential,
and list on the connection only the collections the node should reach.

### Tool Server Name

The tool-server name defaults to `pinecone` and labels this store in tool-response messages. Pipeline agents address all eight functions listed above by node ID, for example `<node id>.search` or `<node id>.restore`; changing this label does not change those addresses.

## Authentication

The API key is the connection's (see Connection), kept encrypted in the server's keyring: the node reads none from its config, the environment or a file. When a caller's control starts, the node is served that caller's connection and builds one Pinecone client from its key, shared by every store that caller opens and closed when the control ends; the store's first call uses it to find the index and, once, to compare an existing index's deployment mode with the profile. Saving the node does not use the key. A connection edited while a control is running is served to that caller's next control.

## Notes

### Search and document lifecycle

Semantic search requires an embedding and does not accept a non-zero offset. Keyword search adds a content filter to the metadata filters. A batch that holds an object's chunk 0 deletes that object's existing chunks before the new chunks are upserted, so a re-ingest replaces the object; a batch without chunk 0 adds its chunks to the stored ones, so an object written in several batches keeps them all. Each chunk is written under a vector ID made from its object ID and chunk ID, so a batch without chunk 0 that repeats a stored chunk number replaces that chunk; chunks written before this keying have random IDs, and such a batch adds a second copy beside them until the object is written again from chunk 0. A batch is written in several requests, not in one transaction, so a write that fails part way can leave old and new chunks of an object mixed. The trash is not checked on write, because a read can miss an object trashed just before it: a chunk of a soft-deleted object is written live, and the `upsert` tool reply carries `"trash_checked": false`. The store can mark chunks deleted or active, and its default filters exclude marked-deleted chunks.

The node retrieves semantic results with the requested limit (or 25 when no
limit is supplied). It runs the collection-existence and embedding-model checks
before searching, which makes a missing index or incompatible model fail before
results are returned.

Index creation is intentionally opinionated: the serverless branch supplies an
AWS `us-east-1` specification, while the pod branch supplies one `p1.x1` pod in
`us-east1-gcp`. Those are creation-time defaults in this node, not settings
that alter an existing index. Choose an already compatible index when those
defaults are not appropriate for the intended deployment.

### Rendering and paths

Rendering retrieves an object's chunks in `chunkId` order and sends joined text to the callback in `renderChunkSize` groups. For path listing, the driver requests enough records for the requested offset and limit, then slices the results locally.

Metadata filters include document identity, parent path, permissions, table
information, and deletion state. The driver defaults `isDeleted` to false in
its Pinecone filter, so a soft-deleted source does not appear in normal
retrieval. That makes reactivating or explicitly including deleted material a
separate caller choice rather than an accidental result of broad searching.

## Upstream docs

- [Pinecone documentation](https://docs.pinecone.io/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `profile` | `string (selector)` | **Type of Pinecone index**<br/>Connect to...<br/>One of: `serverless-dense`, `pod-based` | `"serverless-dense"` |
| `score` | `number` | **Retrieval Score**<br/>Minumum retrieval score | `0.7` |
| `collection` | `string` | **Collection**<br/>Enter the name of the collection. Accepted are: Lower case, alphanumeric characters, hyphens | `"rocketride"` |
| `serverName` | `string` | **Tool Server Name**<br/>Label for this store in tool-response messages (for example, a refused write names pinecone.delete). Pipeline agents address the available functions as node-id.function; apps use the function name and node ID. Changing this label does not change those addresses. See the node README for the available functions and their tool-exposure and write-permission settings. | `"pinecone"` |

## Dependencies

- `pinecone`
- `pinecone-plugin-assistant`
- `pinecone-plugin-interface`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/store_pinecone)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
