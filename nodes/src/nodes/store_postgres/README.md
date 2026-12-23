# store_postgres

A RocketRide vector-store node that stores embedded document chunks in PostgreSQL with pgvector and retrieves them by semantic or keyword search. Use it when a pipeline or agent needs vector retrieval in a PostgreSQL database.

## About PostgreSQL

PostgreSQL is a relational database that stores structured data and supports SQL
queries. The pgvector extension adds a vector data type and vector-distance
operators to PostgreSQL. This combination is useful when vector retrieval should
live beside the relational data and operational practices a team already uses.

## What it does

The node accepts embedded documents on its `documents` lane and can retrieve matching documents for incoming questions. It also exposes the store to an agent as tools. The target table is created when documents are first added, and semantic retrieval requires question embeddings. Pick it over a dedicated vector database when the corpus should remain in a PostgreSQL database and the operator can provide pgvector there.

The created table contains content, document metadata, the embedding, its model name, and its vector size. That makes one table the store for both vector retrieval and keyword lookup, while the configured database retains PostgreSQL's normal connection and access controls.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `documents` | — | Store embedded document chunks. |
| `questions` | `documents` | Return matching documents. |
| `questions` | `answers` | Return matching documents as answers. |
| `questions` | `questions` | Enrich questions with matching documents. |

## As a tool

The configured tool-server name defaults to `postgres`.

| Function | Description |
| --- | --- |
| `search` | Searches the store for a non-empty `query`; accepts optional `top_k` and metadata `filter`, and returns matching content, metadata, and scores. |
| `objdir` | Lists the distinct parent paths in the table as a map of parent path to one object ID each; accepts optional `parent`, `offset`, and `limit` (default and cap 1000), and pages count paths. Neither listing has an index to use, so every `objdir` and `list_documents` page scans the whole table (`list_documents` a second time for `total`); ask for large pages. |
| `list_documents` | Lists the documents one by one, ordered by object ID, each with `object_id`, `parent`, and `chunk_count`; accepts optional `parent` (exact match), `deleted` (true lists the trash), `offset`, and `limit` (default 100, cap 1000). The reply carries `total`, `offset`, and `has_more`. |
| `get` | Returns up to `limit` chunks (default and cap 100) of one document by `object_id`, ordered by chunk ID, with `total`, `has_more`, and `truncated`. Each call reads at most 10,000 chunks; `total` counts fetched chunks and `has_more` refers only to that fetched set. When `truncated=true`, completeness is not guaranteed, even if `has_more=false`. An object ID the table does not hold, or one in the trash, returns a failure object whose `code` is `NOT_FOUND` or `IN_TRASH`. |
| `stats` | Returns the row (chunk) count of the table including its internal schema row and soft-deleted chunks, the number of active documents (`document_count`), the embedding model name, and the vector size. |
| `sample` | Draws a random sample of the active chunks, each with `object_id`, `chunk_id`, and `parent` and nothing more; accepts optional `parent` (exact match), `limit` (default 500, cap 5000), and `seed` (default 0). The same seed draws the same sample while the chunks stay the same, and `total` counts the chunks it was drawn from. Every call scans the table. |
| `project` | Places the chunks that `sample` draws for the same arguments on a 2-D map, where chunks with similar vectors lie close together: `x` and `y` for each, computed in the node by principal component analysis. The reply holds no vector and no text. With `chunks`, an array of at most 1,000 `object_id` and `chunk_id` pairs, it places those on the map instead; one the table does not hold is left out. `explained` is the share (0 to 1) of the variation between the vectors that the two axes show; when it is low, distances on the map say little. A map reads at most 16 million vector values, so above 3,200 dimensions it samples fewer than 5,000 chunks (`sampled`); a chunk without a usable vector is left out and counted in `skipped`. Fewer than 3 chunks, or chunks whose vectors are all the same, return a failure object that says so. |
| `upsert` | Adds or replaces a non-empty `documents` array. Each document requires content and an object ID; it can provide an embedding and embedding model or use the bound embedding provider. The chunks sent for one object ID are numbered in the order given unless each carries its own `chunkId`, which may not repeat within the call. A document in the trash comes back: its new chunks are active and the reply lists it in `was_trashed`; a call without its chunk 0 leaves its other chunks in the trash. |
| `delete` | Deletes the chunks of a non-empty `object_ids` array for good; the reply echoes the distinct IDs and `deleted_count`, their number (not the documents found). |
| `soft_delete` | Moves the documents of a non-empty `object_ids` array to the trash, keeping their chunks; the reply echoes the distinct IDs and `matched_chunks`, the chunk rows the table held for them. |
| `restore` | Takes the documents of a non-empty `object_ids` array out of the trash, with the same reply as `soft_delete`. A document removed with `delete` cannot be restored. |
| `purge` | Deletes for good the documents of a non-empty `object_ids` array that are still in the trash, in one statement; a document restored in the meantime stays. An ID must match exactly, spaces included; an empty or non-string ID refuses the call. A document written again without its chunk 0 can be both live and in the trash: its remaining trashed chunks are then removed for good, its live chunks stay, and it is listed in `kept`. The reply echoes the distinct IDs and lists in `kept` those still stored afterwards. `delete` removes documents whether or not they are trashed. |

The table has a fixed list of columns and the node adds none to one that exists, so this store does not record when a chunk was written: `stats` says `records_ingestion_time: false`.

`search` requires a bound embedding provider for semantic similarity search. The functions return a failure object when their required input or an embedding cannot be obtained, and refuse the object ID `schema`, which names the table's control row. The write functions (`upsert`, `delete`, `soft_delete`, `restore`, `purge`) are offered only while the node's `allow_write` config key is on; it is on by default and not a declared setting on this node, so writes to the whole table are offered unless a pipeline sets `allow_write: false` on the node. The `expose_tools` config key, which decides whether the node offers any function at all, is likewise on by default and undeclared; a pipeline sets `expose_tools: false` on the node to offer none.

`search` accepts an optional `filter` object honoring only `objectId`, `nodeId` and `parent`; any other key is rejected. `upsert` accepts an optional `metadata` object storing `nodeId`, `parent` and `chunkId`; `nodeId` defaults to `"vectordb_tool"`, `parent` to `"/"`, and `chunkId` to the document's position among the chunks sent for its object ID in the call (0 for the first), and an explicit `chunkId` may not repeat within the call.

## Configuration

Choose a connection for the node (see Authentication), then the database and the table that will hold the chunks. The database defaults to `postgres` and the table to `rocketride`, the retrieval score defaults to `0.7`, and the similarity metric to `cosine`. The database must be one where the `vector` type is available.

### Connection and database

Where the server is and who logs in belong to the node's connection; the node
names only the database, which the connection must allow. The database is the
node's scope, so it is configuration, never a per-call parameter. Use a
dedicated database or role when you want the retrieval corpus to have separate
ownership from other application tables. An error about the `vector` type
means pgvector is not available in the selected database.

### Table

The Table field names the table used for vectors; its default is `rocketride`. It must be a valid unquoted PostgreSQL identifier: at most 63 characters, starting with a letter or underscore, and thereafter containing only letters, digits, or underscores. It is stored under the `collection` key.

Change the table when a corpus needs its own physical store. The runtime uses the
name in its SQL statements and does not quote it, which is why punctuation,
spaces, and a leading digit are rejected instead of being escaped. A valid new
name produces a new table at first ingest; it does not migrate rows from the
old table.

### Similarity Metric

Choose `cosine`, `l2`, or `inner_product`; the runtime maps them to PostgreSQL's vector-distance operators and rejects any other value. Use the setting that matches how the vectors are meant to be compared, because it determines ranking for semantic searches. `cosine` maps to `<=>`, `l2` to `<->`, and `inner_product` to `<#>`.

The retrieval score defaults to `0.7`, and the driver always removes results
whose converted score is below its hard `0.20` floor. Raise the configured
threshold to give downstream prompts fewer, more selective documents; lower it
when relevant documents are missing. The conversion differs by metric—cosine
uses `1 - distance`, L2 uses `1 / (1 + distance)`, and inner product negates
the returned distance—so do not carry a score threshold across a metric change
without retesting the retrieval quality.

### Retrieval and embedding compatibility

The first write creates the table with a vector column sized for its incoming
embedding. Later semantic searches check the requested embedding model against
the existing collection before executing. Keep documents produced by compatible
embedding configurations in the same table; a model or vector-size mismatch is
a sign to create or select a separate table, rather than to treat the failure
as an ordinary relevance-tuning issue.

### Tool Server Name

The tool-server name defaults to `postgres` and labels this node in the messages the tool functions return. Agents and apps address the functions by the node's pipeline id, which keeps several PostgreSQL stores apart.

## Authentication

The node has no host, port, user or password field. Its service declares a `postgres` credential, so the password lives in an **Agent Connections** connection of the PostgreSQL type, kept encrypted in the server's keyring: add one in Settings → Agent Connections with the server's host, port, user and password and the databases it may open, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node fetches its connection when the pipeline starts, and each store, when it opens, logs in to PostgreSQL directly with the connection's host, port, user and password and its TLS settings (a root certificate, a client certificate and key are written to files only the engine's user can read, and removed when the pipeline ends). The password may be left empty for a server that lets its user in without one (trust authentication), as libpq allows; a server that asks for a password then refuses the login. A refused login is reported with the driver's own error. The connection must allow the node's database, which is checked when the pipeline starts; leave the database empty to use the one the connection allows. The node creates its table and writes chunks, so its connection needs **May write** on: without it the node logs in as the connection's read-only user and refuses every write before anything is sent.

A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one"), and so is one whose connection does not allow the node's database.

A save checks the table's name and probes nothing: the connection is the keyring's, which a save does not open, and it is tested from the Agent Connections screens.

## Notes

### Search and document lifecycle

Semantic search requires an embedding. Keyword search performs a `LIKE` match on content with the metadata filters. A batch that holds an object's chunk 0 replaces that object's existing rows with the new chunks in one transaction, so a re-ingest replaces the object; a batch without chunk 0 adds its chunks to the stored ones, so an object written in several batches keeps them all. A batch without chunk 0 replaces rows in the same transaction, so a re-sent batch leaves one copy. A chunk number written again replaces every stored row of that object and chunk number, whether live or in the trash. So `restore` cannot bring back an old trashed copy, and if earlier versions stored several rows with one number (even with different content), one re-send removes them all. A chunk of an object in the trash is written active, so a re-ingest from chunk 0 undoes a soft delete. The store can mark chunks deleted or active, and its default filters exclude marked-deleted chunks.

Semantic search orders by the chosen pgvector distance operator and checks that
the stored embedding model is compatible before searching. Unlike the other
paths, it cannot take a non-zero result offset. This matters for callers that
try to paginate semantic results: use a limit or a separate retrieval strategy
instead of expecting SQL-style offset pagination.

This node does not create a vector index. If an administrator adds HNSW, it
uses the same `PgVectorStoreBase` search as `rocketride_vector`: on pgvector
0.8+, a transaction-local iterative scan continues past deleted or excluded
neighbours, within the server's scan and memory budgets. If no matches meet
the score threshold and 0.20 minimum floor, an exact retry checks for hidden
active documents. Nonempty results remain approximate and do not trigger a
retry merely because they fall short of the requested limit. On older pgvector
versions, underfilled results also retry. Unindexed tables avoid that redundant
retry, and an unbounded request uses exact search directly. Exact retries can
be expensive on large tables, including queries that genuinely have no matches.

The shared base serializes access to each connection. Chunk replacements and
iterative searches use explicit transactions; other statements autocommit, so
completed reads do not hold open transactions between calls.

The metadata filters are translated to SQL predicates for node, parent,
permissions, object IDs, chunk IDs, table data, and deletion state. Normal
searches exclude marked-deleted rows. Use those filters to narrow one shared
table to an eligible corpus; changing the table name is for an independently
managed store, not the routine way to restrict a query.

### Rendering

Rendering retrieves an object's chunks in `chunkId` order and sends joined text to the callback in `renderChunkSize` groups. The node's document count is a count of rows in the table.

When a batch holds an object's chunk 0, the runtime removes that object's
existing rows and inserts the batch in one transaction; any other chunk replaces
the rows of its object ID and chunk ID in that transaction. If the write fails,
the transaction rolls back and the previous rows remain in place. The table has
no index on `objectId` and no unique key: a write scans the table to
replace the chunks it holds, and the `upsert` tool scans it once more to find its
objects in the trash, so a write takes longer as the table grows. Two writers of
the same chunk at the same moment can still leave two rows.

## Upstream docs

- [PostgreSQL documentation](https://www.postgresql.org/docs/)
- [pgvector documentation](https://github.com/pgvector/pgvector)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `database` | `string` | **Database**<br/>Name of the database. The node's connection must allow it. Leave it empty to use the one database the connection allows. |  |
| `collection` | `string` | **Table**<br/>Name of the table to store vectors. | `"rocketride"` |
| `score` | `number` | **Retrieval Score**<br/>Minumum retrieval score | `0.7` |
| `similarity` | `string` | **Similarity Metric**<br/>The similarity metric to use for vector search | `"cosine"` |
| `serverName` | `string` | **Tool Server Name**<br/>Label for this store in tool-response messages (for example, a refused write names postgres.delete). Pipeline agents address the available functions as node-id.function; apps use the function name and node ID. Changing this label does not change those addresses. See the node README for the available functions and their tool-exposure and write-permission settings. | `"postgres"` |

## Dependencies

- `psycopg2-binary`
- `pgvector`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/store_postgres)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
