# store_astra

A RocketRide vector store for Astra DB that stores embedded document chunks and retrieves matching content in a pipeline or through an agent tool.

## About Astra DB

Astra DB is a database service with a Data API for application access. This node uses that API to create and query a collection whose vector and lexical search features are enabled. It is a storage and retrieval backend: it does not create embeddings or host a local database.

## What it does

The node writes embedded documents from the `documents` lane to an Astra collection and searches that collection for incoming questions. Semantic questions use the question embedding as the collection's vector sort; keyword questions use Astra's lexical sort. It also offers the eight agent tools listed below, including document retrieval, statistics, trash and restore, subject to the tool-exposure and write-permission settings.

Choose it when the data must live behind an Astra Data API endpoint and you want Astra to provide both vector and lexical retrieval. Pick a sibling store instead when your existing collection lives in that sibling's database; this node creates and manages an Astra collection rather than adapting another store's protocol.

The collection is created only on the first write. Its vector dimension comes from those first incoming embeddings, its configured similarity is applied at creation, and lexical search is enabled with Astra's `standard` analyzer. A question or read against a collection that has not been created simply returns no documents.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `documents` | — | Store pre-embedded document chunks. |
| `questions` | `documents` | Emit matching documents. |
| `questions` | `answers` | Emit matching documents as answers. |
| `questions` | `questions` | Enrich the question with matching documents. |

## As a tool

Pipeline agents address the functions below as `<node id>.<function>`. The configured tool server name (default `astra`) labels tool-response messages.

| Function | Description |
| --- | --- |
| `search` | Search the collection for matching documents. |
| `objdir` | Lists the distinct parent paths of active documents in the collection as a map of parent path to one object ID each; accepts optional `parent`, `offset`, and `limit` (default and cap 1000). Documents that share a parent path appear as one entry. Every page scans all matching document headers, so ask for large pages (see Directory listing and counts). |
| `get` | Returns up to `limit` chunks (default and cap 100) of one document by `object_id`, ordered by chunk ID, with `total`, `has_more`, and `truncated`; an object ID the store does not hold, or one in the trash, returns a failure object. |
| `stats` | Returns the collection's row count (including trashed chunks and the control row; exact up to the count ceiling and approximate above it), `document_count` (null on this store, which does not list documents), the embedding model name, and the vector size. |
| `upsert` | Add or update documents in the collection. A document in the trash comes back: its new chunks are active and the reply lists it in `was_trashed`; a call without its chunk 0 leaves its other chunks in the trash. |
| `delete` | Remove documents by object ID. |
| `soft_delete` | Moves the documents of a non-empty `object_ids` array to the trash, keeping their chunks; the reply echoes the distinct IDs, and `matched_chunks` is null on this store. |
| `restore` | Takes the documents of a non-empty `object_ids` array out of the trash. A document removed with `delete` or `purge` cannot be restored. |
| `purge` | Removes for good the documents of a non-empty `object_ids` array that are still in the trash; this cannot be undone. An ID must match exactly. A document restored or written again in the meantime stays: the reply lists every ID that still has chunks in `kept`. |

`purge` sends one filtered delete per 100 object IDs, for the chunks that have the ID and are in the trash. The Data API removes each chunk only if it has not changed since the filter matched it, so a chunk written live while a purge runs is not lost. A purge that fails part way has removed some of the chunks; call it again for the rest.

Each new chunk is stored with the time it was written: `ingestedAt`, in UTC, taken from the server that runs the node, once for all chunks of one write, in place of any the document brings along. `get` returns it with each chunk, and `stats` says `records_ingestion_time: true`. Chunks written before the node recorded it have none and show none; the time of a chunk that is written again is the new one, and `soft_delete` and `restore` keep it. Nothing sorts or filters on it.

`list_documents`, which some other stores have, is not offered here: the Data API cannot group chunks by document, so each page would read every chunk's metadata.

`search` and an `upsert` without a supplied embedding use the node's bound embedding provider. These calls are on the agent tool channel, not the document lanes. Agents distinguish multiple Astra nodes by their pipeline node IDs.

`search` accepts an optional `filter` object honoring only `objectId`, `nodeId` and `parent`; any other key is rejected. `upsert` accepts an optional `metadata` object storing `nodeId`, `parent` and `chunkId`; `nodeId` defaults to `"vectordb_tool"`, `parent` to `"/"`, and `chunkId` to the document's position among the chunks sent for its object ID in the call (0 for the first), and an explicit `chunkId` may not repeat within the call.

## Configuration

Configure the collection, the retrieval score and the tool-server name; where the database is and its token belong to the connection. Feed an embedding node before this store: an arriving document without an embedding raises an error instead of being stored.

### Connection

The node reaches Astra DB through an Agent Connections connection of the `astra` type, which the node names in its settings (yours, your team's or the workspace's, added in Settings > Agent Connections; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node's config holds no endpoint and no token; a run whose node names no Astra DB connection is refused at start. The connection holds:

- **URL**: the Data API endpoint, for example `https://<database-id>-<region>.apps.astra.datastax.com`, a custom domain, or your own Data API server such as `http://localhost:8080`. The node sends to the address the connection holds, whatever it is; nothing in RocketRide decides which addresses a connection may name, so which hosts the engine can reach is the operator's network policy.
- **Application token**: the database's application token (`AstraCS:...`), or the token your own Data API server expects.
- **Collections**: the collections the connection may reach, in the database's `default_keyspace`. With none listed it reaches none.

A bad endpoint or token surfaces when the node first calls the Data API; this node does not make a save-time connection probe.

### Collection

The collection is a parameter: a call may name another one. The node sends it to the Data API with the connection's token, so the token's own permissions decide which collections it reaches: list the node's collections on the connection, and give the token only those. It must start with a letter or number, and the remaining characters may only be letters, numbers, or underscores; startup rejects any other name. This matters before the first write because that write creates the collection—correct the name rather than expecting a later query to create it.

### Similarity and embedding dimension

The first successful ingest fixes the collection's vector dimension from the incoming embedding, and uses the selected similarity metric. `cosine` is the default; `euclidean` and `dot_product` are the only alternatives accepted by the implementation. Leave the default for ordinary normalized embedding vectors; change it only when the embedding model and the collection's intended metric agree. Reusing a collection with a different embedding length or an incompatible metric is a reason to create a separate collection rather than mix vectors.

### Retrieval score

The generated configuration supplies the requested retrieval score, while the store also has a hard floor: semantic hits below `0.20` are discarded before they reach any output lane. Raise the configured score when loosely related context is polluting answers; lower it when relevant content is absent, while remembering that values below the hard floor cannot restore those results. Keyword search does not carry this vector-similarity filter.

### First write

The first write has two responsibilities: it creates the collection and supplies the vector dimension used for it. Send a small, representative embedded document after configuration rather than letting the first production batch establish an accidental dimension. Reads, deletes, and renders before that first creation are safe but return no stored content.

### Collection lifecycle controls

This store treats `chunkId` 0 as the beginning of a full object. If an ingest batch contains that chunk, the store schedules the object's existing chunks for deletion before inserting the new batch. Use a stable `objectId` across re-ingests to get replacement behavior; changing it creates another independently stored object.

Soft deletion is a separate lifecycle action. It leaves the chunks in Astra and changes `meta.isDeleted`, while a hard removal deletes the matching records. Choose soft deletion when a caller may need to inspect or restore the object; choose hard deletion when its data must no longer be stored.

### Tool Server Name

The name defaults to `astra` and labels this store in tool-response messages. Pipeline agents address all eight functions listed above by node ID, for example `<node id>.search` or `<node id>.restore`; changing this label does not change those addresses.

## Authentication

The application token is the connection's (see Connection), kept encrypted in the server's keyring: the node reads none from its config, the environment or a file. When a caller's control starts, the node is served that caller's connection and builds one Data API client from it, which sends the token in the `Token` header of every request, straight to the connection's endpoint.

The client is the caller's, and its handles' HTTP clients are closed when the control ends. The collection is a parameter: a call naming a collection the node's connection does not allow is refused before anything is sent, and the token's own permissions decide the rest. A connection edited while a control is running is served to that caller's next control.

## Notes

### Search behavior and filters

Keyword search uses Astra's native lexical sort and supports the requested offset and limit. Semantic search uses the question embedding, includes a similarity score, and uses the requested result limit. Both paths apply the standard document filters for node, parent, permissions, object, table, and chunk selection. By default they also require `meta.isDeleted` to be false, so marked-deleted content stays hidden unless a caller explicitly requests it.

The two search modes are selected by the incoming question rather than by a second connection setting. Use a semantic question when the vocabulary may differ from the stored text, and use keyword search when exact words, paging, or the lexical index are more important. A semantic query with no collection returns an empty set; a document with no embedding is rejected at ingestion rather than being converted to keyword-only content.

### Directory listing and counts

`objdir` reads active chunks with `chunkId` 0, groups them by non-empty parent path, and returns paths in alphabetical order. When documents share a path, the lowest object ID represents that path. `parent` is an exact filter; `offset` and `limit` apply after grouping, so they count paths. Documents without a chunk numbered 0 do not appear.

Astra has no collection aggregation method in the supported SDK, and a server-side sort or limit could truncate the input before paths are grouped. Each `objdir` request therefore follows the SDK cursor through every active chunk-zero header that matches `parent`, fetching only parent and object-ID metadata, then groups and pages locally. The cost of a page does not shrink with `limit`: walking N paths with a page size of L scans those headers about N / L times. On a large collection, ask for the largest page you can use (`limit=1000`, the cap) rather than many small ones, and pass `parent` where you can to narrow the scan. Cursor scans are not snapshots: concurrent writes can change directory pages between requests.

`stats.count` uses the bounded count API, which is exact up to the counting ceiling: 10,000 rows from this node, or the limit the server imposes (1,000 on Astra DB, the Data API default). Past the ceiling the node reports the server's estimated document count instead of scanning the collection. That estimate can lag recent writes, so above the ceiling `count` is approximate; the node never reports less than the ceiling it passed (the server names its limit when it refuses a count), since the count is known to exceed it.

### Ingestion, replacement, and deletion

The node stores each chunk with an `_id`, the content, metadata, and its vector. It collects up to 500 chunks before inserting. If a chunk with `chunkId` 0 arrives, all existing chunks with the same `objectId` are deleted first, so a complete re-ingest replaces that object instead of duplicating it. Near-zero vectors are omitted from the insert batch; the special zero-vector schema control document is adjusted to a tiny non-zero vector. Each chunk is written under an ID made from its object ID and chunk ID, so a batch without chunk 0 that repeats a stored chunk number replaces that chunk; chunks written before this keying have random IDs, and such a batch adds a second copy beside them until the object is written again from chunk 0. A chunk already stored is replaced in place, one request per such chunk, so a failed write never leaves it missing. A batch is written in several requests, not in one transaction, so a write that fails part way can leave old and new chunks of an object mixed. A chunk of a soft-deleted object is written live, and the `upsert` tool reply lists the object in `was_trashed`: the `upsert` tool first asks Astra which of its objects are in the trash, which a write on the `documents` lane does not. When that read fails, the write goes on and the reply carries `"trash_checked": false`.

**Known problem:** a collection this node creates takes only its first write. The node drops the setup record it writes with it, so every later write, through `upsert` or the `documents` lane, fails with "Collection setup record is missing or invalid" (issue #4175, fixed by pull request #4395). Until that fix is in, `upsert` cannot report `was_trashed` there. `delete`, `soft_delete`, `restore` and `purge` do not read that record and work.

`markDeleted` and `markActive` update the `meta.isDeleted` flag for all chunks of the supplied object IDs, while `remove` permanently deletes those chunks. Rendering an object fetches its non-deleted chunks, sorts them by `chunkId` in the node, and joins their content because Astra does not guarantee the returned order.

That ordering detail matters when rendering a document whose chunks were written in parallel: do not rely on Astra's natural return order to reproduce the source text. The node makes the ordering decision itself, then calls the render callback with the combined text.

### Tool embedding dependency

Agent `search` needs an embedding for semantic retrieval, and agent `upsert` needs one to write a vector. Supplying an embedding in the tool call avoids that dependency; otherwise bind an embedding provider to the node. Do not assume the pipeline's document lane will supply it to a tool invocation—the two paths are separate.

## Upstream docs

- [Astra DB documentation](https://docs.datastax.com/en/astra-db/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `score` | `number` | **Retrieval Score**<br/>Minumum retrieval score | `0.7` |
| `collection` | `string` | **Collection**<br/>Enter the name of the collection | `"ROCKETRIDE"` |
| `serverName` | `string` | **Tool Server Name**<br/>Label for this store in tool-response messages (for example, a refused write names astra.delete). Pipeline agents address the available functions as node-id.function; apps use the function name and node ID. Changing this label does not change those addresses. See the node README for the available functions and their tool-exposure and write-permission settings. | `"astra"` |

## Dependencies

- `astrapy` `==2.3.2`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/store_astra)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
