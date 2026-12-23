# Vector-store tools

Every vector-store node that sits on the shared store base offers the same
tool functions to agents and apps: `rocketride_vector`, `store_astra`,
`store_atlas`, `store_chroma`, `store_milvus`, `store_pinecone`,
`store_postgres`, `store_qdrant` and `store_weaviate`. The functions live in
`VectorStoreToolMixin` (`packages/ai/src/ai/common/store/document_store.py`),
which `StoreInstanceBase` carries; the driver (`DocumentStoreBase`
implementation) owns storage, the mixin owns argument handling, the switches
and the reply shapes. This page is the contract a driver author needs; the
node READMEs describe the functions for the people who call them.

## The tool surface

| Function | Kind | Offered when |
| --- | --- | --- |
| `search`, `objdir`, `get`, `stats` | read | `expose_tools` is on |
| `list_documents` | read | `expose_tools` is on and the driver sets `supports_document_listing` |
| `sample`, `project` | read | `expose_tools` is on and the driver sets `supports_vector_map` |
| `upsert`, `delete`, `soft_delete`, `restore` | write | `expose_tools` and `allow_write` are on |
| `purge` | write | `expose_tools` and `allow_write` are on and the driver sets `supports_purge` and `exact_object_match` |

`StoreGlobalBase.beginGlobal` resolves `expose_tools` and `allow_write` from
the merged node config, with class defaults of `True` (a managed store such as
`rocketride_vector` sets both `False` and exposes them as settings). A tool
that is not offered is left out of `_collect_tool_methods`, which the engine
uses for both `tool.query` and `tool.invoke`: an agent never sees it and an
app's `client.tool` call fails with "No handler found for tool". A direct call
on the instance is refused with `{"success": false, "error": "..."}` naming the
switch. Both switches are node-wide policy; the node applies no per-user
authorization.

Every function returns `{"success": false, "error": "..."}` for a missing or
invalid input, a refused write, a missing embedding provider, or (for `get`) an
object ID the store does not hold. That `get` answer also carries `code`:
`NOT_FOUND` for an unknown object ID, `IN_TRASH` for one in the trash. Pagination values go through
`ai.common.utils.optional_int`: integers or integer strings, bounds checked,
booleans and floats rejected, caps applied silently (100 chunks for `get`, 1000
documents for `list_documents`, 1000 paths for `objdir`).

## The reserved object ID

`DocumentStoreBase.createCollection` writes one control row per collection
under the object ID `schema` (its `isDeleted` is true; it carries the model
name and vector size, read on every collection check). `upsert`, `delete`,
`soft_delete`, `restore`, `purge` and `get` refuse that ID before any driver call.

## Optional capability: listing documents

`getPaths` lists active documents only, filtering out soft-deleted chunks
before applying the page. It keys its result by parent path, so documents
that share a path collapse into one entry and no chunk count is available.
On most drivers `offset` and `limit` count chunk-0 records, so a page can
hold fewer than `limit` paths while more follow; the two Postgres stores and
Astra group by path first and count paths. `parent` is an exact match except
on Atlas (a case-insensitive pattern), Qdrant (a text match) and Weaviate (a
match by words).
A driver that can do better opts in:

```python
class Store(DocumentStoreBase):
    supports_document_listing = True

    def listDocuments(self, parent=None, offset=0, limit=100, deleted=False) -> List[Dict[str, Any]]: ...
    def countDocuments(self, parent=None, deleted=False) -> int: ...
```

The contract:

- One row per document, `{'object_id': str, 'parent': str | None, 'chunk_count': int}`,
  ordered by `object_id`, then the requested `offset` and `limit` applied. A
  driver with `records_ingestion_time` adds `ingested_at` where it has one (see
  [Ingestion time](#ingestion-time-records_ingestion_time)).
- `deleted=False` lists active documents, `deleted=True` the soft-deleted ones;
  `chunk_count` counts the chunks in the listed state. The control row is never
  listed.
- `parent` is an exact filter. When a document's chunks carry different parents,
  pick one deterministically (the Postgres drivers take the lowest).
- `countDocuments` returns the number of documents `listDocuments` would page
  through for the same filter.
- Without a collection both return empty (`[]`, `0`), not an error.
- The order of `object_id` is the store's own: characters on Qdrant and Atlas, the
  database's collation on the Postgres drivers.
- A listing the store cannot serve in reasonable time raises `ValueError` with a
  sentence for the caller, which the tool returns. Qdrant does so above 100,000
  matching documents.

The `list_documents` tool asks the driver for `limit + 1` rows to derive
`has_more` from the same read as the page, and `total` from `countDocuments`.
Both come through `listDocumentsPage`, which a driver overrides when one request
answers both, as Qdrant does. `stats` adds `document_count` (active documents) on
such a driver and reports `null` on the others, and when the count fails: `stats`
itself does not fail over it. Only the literal `True` counts as opting in, so a
stand-in object in a test does not advertise the tool by accident. The two
Postgres drivers implement it with `GROUP BY objectId` and
`COUNT(DISTINCT objectId)`; other drivers keep their tool surface unchanged
until they implement both methods.

## Writes: chunk keys and `exact_object_match`

`addChunks` replaces every stored chunk of an object whose chunk 0 is in the
batch (`objectIdsToReplace`). Any other chunk must replace the stored chunk of
the same object and chunk ID, so a re-sent batch leaves one copy and a
document written in several batches keeps every batch. The base gives each
chunk its key with `chunkKeys(chunks)`: a uuid5 of the JSON array
`[objectId, chunkId, n]`, where `n` counts earlier chunks of the batch with
the same pair, so a batch that repeats a chunk ID keeps both. The driver
writes that key as its point ID, encoded as the store needs (Milvus takes a
63-bit hash of it and refuses a write over an ID that holds another chunk). The Postgres drivers key on their `objectId` and `chunkId` columns
instead and replace inside the write's transaction.

A driver that matches an object ID exactly sets `exact_object_match = True`
(see [What each driver declares](#what-each-driver-declares)). Its `addChunks`
takes `reportTrash` and, when it is true, returns the IDs of the batch's objects
that were in the trash. Only the `upsert` tool passes it, and lists them as
`was_trashed`; the data lanes have no use for the answer, so a write there does
not read the trash on a driver that needs a request for it. This is a report only: every driver writes the new chunks live,
so an object written again from chunk 0 is out of the trash, and one written
without chunk 0 has the new chunks live and its other chunks still trashed. A
trashed chunk whose number is written again is replaced like a live one, so
`restore` cannot bring the old copy back. On every other driver `addChunks`
returns `None` and `upsert` answers `"trash_checked": false`; it answers the same
when an exact-match driver returns `None` because it could not check
(`rocketride_vector` on a server older than the door's `wasTrashed` field, or a
trash read that failed). A driver whose store has no distinct query passes one
bounded read to `trashedObjects(chunks, read)` when `reportTrash` is true, which repeats it without the
objects already found and turns a failed read into `None`; `objectsFound` is
the same loop for any other filter. As
with `supports_document_listing`, only the literal `True` counts.

## Ingestion time: `records_ingestion_time`

A driver whose store takes one more metadata field without a change to an
existing table, collection or index sets `records_ingestion_time = True` and
stores `ingestedAt` with each new chunk. Its `addChunks` calls
`ingestionTime()` once per batch (this server's clock, UTC, as
`2026-01-31T09:05:07.123Z`) and passes each chunk's metadata through
`storedMetadata(metadata, ingestedAt)`, which replaces an `ingestedAt` the
document brings along, from another store or a producer, and leaves the control row
without one. The `Doc` itself is not changed, since another store may be writing
it too. A chunk written again gets the new time; `markDeleted` and `markActive`
keep it.

Chunks written before a driver recorded the time keep none: nothing is
backfilled, and the readers leave the key out. `get` returns it as `ingestedAt`
beside `chunkId`, `list_documents` as `ingested_at`, the time of the
document's chunk 0 in the listed state (writing chunk 0 is what starts a document
over), and `stats` says with `records_ingestion_time` whether the store records it
at all. Nothing sorts or filters on it, because no store has an index for it:
Atlas takes it in the grouping it runs anyway, Qdrant in one more read of at most
a page of first chunks.

A driver that leaves the flag off must not store a time a document brings along.
Postgres and Elasticsearch write a fixed list of fields; Weaviate drops the
key, since its server would otherwise add a property to the collection, and so
does the OpenSearch lane, which writes the whole metadata.

A document written in several batches has several times. `list_documents` shows
the one of the batch that held chunk 0, so appending chunks later does not change
it, and shows none for what is left of a document without its chunk 0.

The time adds about 40 bytes to a chunk's metadata. A store that caps the size of
metadata (Milvus, Pinecone) can refuse a chunk that was just under the cap before.

## Trash: `markDeleted` and `markActive`

`soft_delete` and `restore` call the driver methods every store already has.
Both may return the number of chunk rows the backend matched, or `None` as
before; the tools report it as `matched_chunks` (`null` when the driver gives
no count) and never claim a count the driver did not give. The Postgres
drivers return the statement's row count; Chroma returns the number of
chunks it updated.

Both operations must preserve content and all metadata other than
`isDeleted`, and must update every matching chunk even when a document spans
multiple backend query pages (Milvus still reads all matches in one query, so
a very large document, or many documents in one call, can exceed its message
limit). A successful restore makes its paths visible to `objdir` again. Qdrant
updates only the nested flag; Weaviate drains bounded batches of chunks still
in the opposite state, without offsets into a shrinking result set, recounts
the chunks still pending after each batch, pauses when a batch shows no
progress (a replica may lag), and fails the operation instead of looping when
a third batch in a row shows none. The drain keeps two counters, however many
chunks it touches, and pays one count query per batch.

## Purge: `removeTrashed`

`delete` removes the object IDs it is given whether or not they are in the
trash. `purge` removes only the chunks still in the trash, so a document
restored or written again in the meantime stays. A driver opts in:

```python
class Store(DocumentStoreBase):
    exact_object_match = True
    supports_purge = True

    def removeTrashed(self, objectIds: List[str]) -> List[str]: ...
```

`removeTrashed` deletes, in one store operation, the rows of those objects
whose `isDeleted` is still true, and returns the given IDs that still have
rows afterwards. The tool answers `{"success": true, "object_ids": [...],
"kept": [...]}`, `kept` in request order. `object_ids` echoes every distinct
ID named, so an ID that was never stored is in `object_ids` and not in `kept`,
like a purged one. IDs reach the driver exactly as given: `purge` strips and
converts nothing, and refuses the whole call for an empty or non-string ID. A
document written again without its chunk 0 can be both live and in the trash;
`purge` then removes its remaining trashed chunks and names it in `kept`. The
tool is offered only when both flags are the literal
`True`: a driver that cannot match one object exactly could remove another
object's rows. `store_postgres` runs `DELETE ... WHERE objectId = ANY(%s) AND
isDeleted` and reads the survivors in the same transaction;
`rocketride_vector` calls the vector door's `purge` operation, which does the
same on the server. On a server older than that operation the driver raises
`NotImplementedError`, whose text the tool returns as its failure; a driver
raises it only when nothing was removed.

A filtered delete is not enough by itself: the store must also test the filter
and remove the row in one step. One that first reads the matching IDs and then
deletes by ID also removes a chunk that was written live under the same ID in
between, so such a driver leaves `supports_purge` off.

## Map: `sampleChunks` and `projectChunks`

`sample` names a random sample of the active chunks; `project` places that sample
on a 2-D map. Both are reads, offered on a driver
that sets `supports_vector_map = True` and implements both methods. Neither answer
carries a vector or a chunk's text: `sample` gives `object_id`, `chunk_id` and
`parent`, `project` adds `x` and `y`. Like every tool, they are visible to agents
as well as apps wherever `expose_tools` is on.

The sample is ordered by a hash of the object ID and chunk ID under the caller's
`seed`, so the same call returns the same chunks in the same order while the
collection stays the same, a smaller sample is the start of a larger one, and
new chunks replace a few of its members, not all. The order differs between a
Postgres and a SQLite database.

The projection is a principal component analysis of the stored vectors, not
normalized first, in `ai.common.store.vector_map`; `rocketride_vector` runs it
on the server, `store_postgres` in the node. Its limits:

| Limit | Value |
| --- | --- |
| Chunks in one sample | 5,000 (default 500); a larger `limit` is cut to it |
| Vector values one map reads | 16 million, so 1,000 chunks at 16,000 dimensions |
| Chunks the axes are fitted to | the first 2,000 of the sample and at most 8 million values; the rest is placed on those axes |
| Maps at once on `rocketride_vector` | 2 in the server process, for all callers together; one more is refused with a request to try again |
| Database time | 30 seconds a statement |
| Reply of `rocketride_vector` | 1 MiB; 5,000 chunks fit while an object ID and its path come to about 130 characters, and past that the call is refused with a request for a smaller limit |
| Chunks a SQLite database samples from | 200,000 |

The positions tell how the vectors lie to each other. For three chunks they give
the ratios of the distances between the vectors exactly; for more, `explained`
says how much of the variation they show. Whoever may call `project` learns that
much about the embeddings, which `get` and `search` do not return.

A map at the limits holds about 350 MB and one of the server's 16 door workers for
about a second, which is why the server computes only two at a time. In
`store_postgres` the node's own process does the work, one map at a time per store.

Positions are divided by the largest one among the fitted chunks, so those lie
between -1 and 1; in a sample of more than 2,000 one of the others may lie a
little beyond. `explained` is
the share of the variation the two axes show. A driver answers what cannot be a
map with a `ValueError`, whose text the tool returns: no collection, fewer than 3
chunks with a vector, or vectors that are all the same, judged on the chunks the
axes are fitted to. A row without a finite
vector of the collection's width is left out and counted in `skipped`.

A driver qualifies when it draws a repeatable sample without passing the
collection through the node, and reads vectors back. The random samples of Qdrant
and of MongoDB (`$sample`) take no seed; the others in the table below have none.

## What each driver declares

| Driver | `supports_document_listing` | `exact_object_match` | `supports_purge` | `records_ingestion_time` | `supports_vector_map` |
| --- | --- | --- | --- | --- | --- |
| `store_postgres`, `rocketride_vector` | yes | yes | yes | no: the table has no column for it | yes |
| `store_milvus` | no: a query cannot group or order by a JSON field | yes | no: a filtered delete reads the IDs, then deletes by ID | yes | no: it has no random sample |
| `store_chroma` | no: a `get` cannot group or order by metadata | yes | no: a filtered delete reads the IDs, then deletes by ID | yes | no: it has no random sample |
| `store_qdrant` | yes, by a facet on `meta.objectId`; a collection that cannot facet in full says no, and more than 100,000 matching documents are refused | yes | yes | yes | no: its random sample takes no seed |
| `store_atlas` | yes | yes, for these capabilities; `delete`, `soft_delete`, `restore` and `get` follow the collection's own collation | yes | yes | no: its random sample takes no seed |
| `store_astra` | no: the Data API has no grouping | yes | yes | yes | no: it has no random sample |
| `store_pinecone` | no: no grouping by metadata | no: a read can miss a write made just before it | no: the same, so it could not report what it kept | yes | no: it has no random sample |
| `store_weaviate` | no: groups come by size, with no offset and no parent | no: `objectId` is word-tokenized, so `x` matches `x y` | no: it needs an exact match | no: the collection has no property for it | no: it has no random sample |

A driver not in the table declares none of them.

What `store_atlas` declares takes effect on a collection the node created only
once #3033 is in: until then the node cannot read back its own setup record, so
`soft_delete`, `upsert` and `stats` fail after the first write. `store_astra` has
a similar fault, which #4395 fixes: `upsert` fails after the first write, while
`soft_delete` and `purge` work.

On `store_weaviate` the word match is not limited to these capabilities, and it
is a known problem that is not fixed. Every filter the driver sends on
`objectId`, `parent` or `nodeId` also matches stored values that contain all the
words of the one given. So `get`, `render` and a `search` filtered by object ID
can return chunks of `report-2024` for `report`; `delete`, `soft_delete`,
`restore` and a write holding chunk 0 reach that document too; and a `parent` or
`nodeId` filter is as loose. Collections whose IDs share words are exposed; UUIDs
and hashes are in practice safe. A fix needs a new property or a new collection.

## Verification

- `packages/ai/tests/ai/common/store/`: the mixin on a mock store, one file per
  behaviour (switches, trash tools, listing, `get` not-found, `upsert` chunk
  numbering, `stats`, the base contract), plus the engine's real
  `IInstanceBase` collector where available.
- `nodes/test/test_vector_store_writes_live.py` and
  `nodes/test/test_vector_store_listing_live.py`: both Postgres drivers on a
  real pgvector database (`RR_TEST_PG_DSN`, `RR_REQUIRE_DB_TESTS=1` to fail
  instead of skip), driver methods and tools alike.
- `nodes/test/test_vector_store_map.py`: `sample` and `project` on the vector
  door's SQLite and Postgres backends and on `store_postgres` (the last two with
  `RR_TEST_PG_DSN`).
- `nodes/test/store_milvus/test_store_milvus_live.py` (`RR_TEST_MILVUS_URI`)
  and `nodes/test/store_chroma/test_store_chroma_live.py`
  (`RR_TEST_CHROMA_URL`): the driver on a real server; CI starts neither, so
  they skip there.
- `nodes/test/test_rocketride_vector_tools_live.py`: the managed node's
  switches and shipped profile on the real store.

Run them with the built engine (`dist/engine -m pytest <path> -q -p
no:cacheprovider -c /dev/null`, `--noconftest` for files directly under
`nodes/test/`), as `nodes:test` does.
