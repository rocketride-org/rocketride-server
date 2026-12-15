# store_pinecone

A RocketRide vector-store node that stores embedded document chunks in a Pinecone index and retrieves them by semantic search. Use it when a pipeline or agent needs a Pinecone-backed document store.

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

`search` requires a bound embedding provider for semantic similarity search. The functions return a failure object when their required input or an embedding cannot be obtained; `get` answers an unknown object ID the same way.

`search` accepts an optional `filter` object honoring only `objectId`, `nodeId` and `parent`; any other key is rejected. `upsert` accepts an optional `metadata` object storing `nodeId`, `parent` and `chunkId`; `nodeId` defaults to `"vectordb_tool"`, `parent` to `"/"`, and `chunkId` to the document's position among the chunks sent for its object ID in the call (0 for the first), and an explicit `chunkId` may not repeat within the call.

## Configuration

Name the collection and, if needed, the retrieval score. The API key, the type of index the node creates with where it is created, and the collections the key may reach belong to the connection (see Connection), so one pipeline serves callers whose Pinecone projects differ. New indexes are created as the connection's type of index; an existing index is checked against it on the store's first call to Pinecone. The type matters at creation time, while the connection's key and the collection select which existing Pinecone resource this node connects to.

### Connection

The node reaches Pinecone through an Agent Connections connection of the `pinecone` type, which the node names in its settings (yours, your team's or the workspace's, added in Settings > Agent Connections; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node's config holds no key; a run whose node names no Pinecone connection is refused at start. The connection holds:

- **API key** (`apikey`): the Pinecone project's API key. Pinecone's client finds each index's host from the key, so the connection names no URL.
- **Type of Pinecone index** (`credentialMode`, its credential mode): what the node creates a collection that does not exist yet as, with that type's own fields (stored under `<type>.`, read by the node by their short names):

  | Type | Creates | Fields |
  | --- | --- | --- |
  | Serverless index on AWS (`serverlessAws`, the form's default) | A serverless index on AWS | `region`: the common AWS Region list (default `us-east-1`) |
  | Serverless index on Google Cloud (`serverlessGcp`) | A serverless index on Google Cloud | `region`: `us-central1` (default) or `europe-west4` |
  | Serverless index on Azure (`serverlessAzure`) | A serverless index on Azure | `region`: `eastus2` |
  | Pod-based index (`pod`) | A pod-based index of one pod | `environment` (default `us-east1-gcp`), `podType` (default `p1.x1`) |

  The Google Cloud and Azure regions, the pod environments and the pod types are those Pinecone documents ([index configuration](https://docs.pinecone.io/guides/indexes/index-configuration), [pod-based indexes](https://docs.pinecone.io/guides/legacy/pod-based-indexes/understanding-pod-based-indexes)). Pinecone serves serverless AWS indexes in some Regions only (and on the Starter plan in `us-east-1` only); a Region it does not serve is refused by Pinecone when the index is created, with Pinecone's own words. Pod-based indexes are a legacy kind Pinecone no longer offers new customers.
- **Collections**: the collections (indexes) the connection may reach. With none listed it reaches none.

A connection that states no type of index stops the node at start with "Pinecone: the connection states no type of Pinecone index: check the connection chosen for this node in Agent Connections".

The collection is a parameter: a call may name another one, as long as the connection allows it. A call naming a collection the connection does not allow is refused before anything is sent, with "<connection> (<whose>) does not allow <collection>".

A pipeline saved before the key moved to the connection, which still stores `apikey` in the node's config, is refused at validate and at start with `unknown config key "apikey"`. Nothing converts it: remove the `apikey` field from the node's config and choose a Pinecone connection for the node. So is one that still stores the node's former index type (`profile`, `serverless-dense` or `pod-based`): the type is now the connection's. Remove it and choose a Pinecone connection of the matching type.

### Type of index

A serverless type creates a serverless index on its cloud in the connection's
region; the pod-based type creates one pod of the connection's pod type in its
environment. Choose a connection whose type matches an index you already have,
or the kind of index you intend the node to create. On the store's first call
to Pinecone, the node compares an existing index's specification with the
connection's type once and warns if they do not agree; the store keeps using
the index as it is. Choose a connection of the other type rather than assuming
the node can change the existing index's deployment type. A connection that
lacks its type's region, or its environment or pod type, is refused when the
node would create an index: "Pinecone: the connection names no region for a
new serverless index: check the connection chosen for this node in Agent
Connections" (or "... no environment or pod type for a new pod-based index:
...").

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

The API key is the connection's (see Connection), kept encrypted in the server's keyring: the node reads none from its config, the environment or a file. When a caller's control starts, the node is served that caller's connection and builds one Pinecone client from its key, shared by every store that caller opens and closed when the control ends; the store's first call uses it to find the index and, once, to compare an existing index's deployment mode with the connection's type of index. Saving the node does not use the key. A connection edited while a control is running is served to that caller's next control.

## Notes

### Search and document lifecycle

Semantic search requires an embedding and does not accept a non-zero offset. Keyword search is refused with a message: Pinecone's metadata filters have no text match, and a query returns at most 10,000 matches within 4 MB, so a keyword question cannot be answered completely; ask a semantic question. A batch that holds an object's chunk 0 deletes that object's existing chunks before the new chunks are upserted, so a re-ingest replaces the object; a batch without chunk 0 adds its chunks to the stored ones, so an object written in several batches keeps them all. Rows get generated IDs, so a batch without chunk 0 that repeats a chunk number already stored keeps both copies; to change a chunk, write the object again from chunk 0. The store can mark chunks deleted or active, and its default filters exclude marked-deleted chunks.

The node retrieves semantic results with the requested limit (or 25 when no
limit is supplied). It runs the collection-existence and embedding-model checks
before searching, which makes a missing index or incompatible model fail before
results are returned.

Index creation follows the connection: a serverless index on its type's cloud
in its region, or one pod of its pod type in its environment. These shape a new
index only; they do not alter an existing one.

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
