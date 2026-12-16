# rocketride_vector

A RocketRide vector store node that stores embedded document chunks and retrieves
them by keyword or semantic similarity from a RocketRide cloud database. Pick it
over the SQL and graph nodes for retrieval-augmented document search.

## What it does

The node writes documents from the documents lane into a pgvector-backed table,
reached through the server's vector door,
replacing an object's existing chunks when a batch starts it over with chunk 0. Questions can produce
matching documents, answers, or enriched questions through the three configured
question outputs. Every operation goes through the node's vector door
(`self.vector`): the node names only the scope it is configured with and the
collection, and the server picks the database and runs the operation, so no
connection string reaches the task. Use it when retrieval should flow through a
pipeline. The
same store can be offered to an agent or app as tools once Expose as tools is
on; the write tools also need Allow writes through tools. Both are off by
default because the table lives in a managed database. There is no
raw-SQL execution surface.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| documents | — | Stores document chunks in the configured vector table. |
| questions | documents | Returns matching documents. |
| questions | answers | Returns matching documents as answers. |
| questions | questions | Enriches a question with matching documents. |

## As a tool

An agent node in the same pipeline sees each function as
`<node id>.<function>`, where the node id is this node's id in the pipeline
(for example `rrvector_1.search`). An app calls `client.tool` with the bare
function name and this node's id (`tool='search', node_id='rrvector_1'`); with
no node id the call goes to the first node in the pipeline that owns a tool of
that name. The functions are offered only while Expose as tools is on, which
is off by default because the table lives in a managed database and
`list_documents` and `get` together return all of it. `upsert`, `delete`,
`soft_delete`, and `restore` are offered only while Allow writes through tools
is also on, because they change that table. While a switch is off the affected
functions are left out of the tool list: an agent's call fails with "not found
in tool catalog", an app's `client.tool` call fails with the engine's "No
handler found for tool" error, and a direct call returns a failure object
naming the switch. Both switches are node-wide: every caller who may invoke
tools on the pipeline gets the same functions, and the node applies no
per-user access control of its own. `examples/rocketride-vector-agent.pipe` in
the repository is a chat agent wired to this node's tools.

| Function | Description |
| --- | --- |
| `search` | Searches the store for a non-empty `query`; accepts optional `top_k` and a metadata `filter` (`objectId`, `nodeId`, `parent`) and returns matching content, metadata, and scores. Needs the node's Embedding setting (the embedding sub-block under Parameters) configured; without it the tool returns a failure object naming the node. |
| `objdir` | Lists the distinct parent paths in the table as a map of parent path to one object ID each; accepts optional `parent`, `offset`, and `limit`, and pages count paths. Documents that share a parent path appear as one entry; `list_documents` lists them all. Deleted documents are not listed. Neither listing has an index to use, so every `objdir` and `list_documents` page scans the whole table (`list_documents` a second time for `total`); ask for large pages. |
| `list_documents` | Lists the documents one by one, ordered by object ID, each with `object_id`, `parent`, and `chunk_count`; accepts optional `parent` (exact match), `deleted` (true lists the trash), `offset`, and `limit`. The reply carries `total` (documents matching the filter), `offset`, and `has_more`. |
| `get` | Returns up to `limit` chunks of one document by `object_id`, sorted by chunk ID; use `offset` to retrieve subsequent pages. Each call reads at most 10,000 chunks. The reply carries `total` (the number of chunks fetched), `has_more` (whether another page exists within that fetched set), and `truncated`. When `truncated=true`, the read ceiling was reached: `total` may be incomplete, and even `has_more=false` does not guarantee the whole document was retrieved. The tool pages the document itself, ordering chunks by chunk ID and then content, so `offset` behaves the same on every store. An object ID the table does not hold returns a failure object, and so does a document in the trash: the message says that `restore` makes it readable again while writes through tools are allowed, and that this node does not offer `restore` while they are off. |
| `stats` | Returns the row (chunk) count of the whole table, including the store's one internal schema row and soft-deleted documents, the number of active documents (`document_count`), the embedding model name, and the vector size. |
| `upsert` | Adds or replaces a non-empty `documents` array (content, object ID, optional metadata, optional embedding and model). The chunks sent for one object ID in a call are numbered 0, 1, 2 ... in the order given unless each carries its own `chunkId`, which may not repeat within the call; a later call that carries the object's chunk 0 (as one without explicit chunk IDs does) replaces all of its chunks, and one that does not adds to them, keeping both copies of any chunk number it repeats. Offered only while writes are allowed. |
| `delete` | Deletes the chunks of a non-empty `object_ids` array for good. The reply echoes the distinct IDs and `deleted_count`, their number, not the number of documents found. Offered only while writes are allowed. |
| `soft_delete` | Moves the documents of a non-empty `object_ids` array to the trash: their chunks stay stored but leave `search`, `objdir`, `list_documents`, and `get` until restored. The reply echoes the distinct IDs and `matched_chunks`, the number of chunk rows the table held for them (0 when none exists). Offered only while writes are allowed. |
| `restore` | Takes the documents of a non-empty `object_ids` array out of the trash, with the same reply as `soft_delete`. A document removed with `delete` cannot be restored. Offered only while writes are allowed. |

The functions return `{"success": false, "error": "..."}` for a missing or
invalid input, a missing embedding provider, a refused write, or an object ID
`get` does not find. `upsert` reports database errors the same way. `search`
falls back to a keyword search when the semantic search fails and reports a
failure object only if that fails too; `delete`, `soft_delete`, `restore`,
`objdir`, `list_documents`, `get`, and `stats` raise database errors. `get`,
`objdir`, and `list_documents` require integer pagination values (integer
strings are accepted; booleans and floats are rejected), with `offset` at
least 0 and `limit` at least 1. Invalid values return a failure object without
querying the store. Missing or null values use the defaults: offset 0, limit
100 for `get` and `list_documents`, and limit 1000 for `objdir`. Larger limits
are capped at 100 chunks for `get`, 1000 documents for `list_documents`, and
1000 paths for `objdir`. The object ID `schema` names the store's own control
row and is refused by every function that takes object IDs.

## Configuration

The node provides a table, cosine similarity, a score threshold, and HNSW
index defaults. Score threshold, Similarity Metric, HNSW m and HNSW
ef_construction are per-call parameters: the configured value is the default,
and a call that sets one uses its own. Database, Table, Hybrid search, Expose
as tools and Allow writes through tools are configuration only, so a call or an
agent cannot switch databases, reach another table, change how the table is
made, open the table to tools, or turn writes on. To use several tables, give each its own node. A Table that is not a
valid table name fails the pipeline's start.

The node never connects to a database itself and holds no connection string,
user, or password. It names only whose database it uses (Database, below), and
each operation goes through the server's vector door: the server decides which
database that scope means for the run, checks that the run may reach it, and
runs the operation there. RocketRide provisions a database for each owner the
first time one is used. A self-hosted server without a database broker keeps
each owner's vectors in a local SQLite file and ranks them in the server; set
`RR_DB_BROKER_URL` and `RR_DB_BROKER_TOKEN` to use PostgreSQL with pgvector as
RocketRide Cloud does. Bind an embedding module for semantic search; the
embedding dimension is taken from the first stored document rather than from a
configuration field.

### Table

Table defaults to rocketride and is the PostgreSQL table that holds the chunks
and embeddings. Choose a distinct table when separate corpora need separate
retrieval indexes or retention behavior. The node accepts only an unquoted
PostgreSQL identifier: it must start with a letter or underscore, use only
letters, digits, and underscores, and be at most 63 characters. Invalid names
are rejected during configuration validation and at startup. Table is the
node's setting, not a per-call parameter: the node reads it when the pipeline
starts, and a call cannot name another table in the database.

### Score threshold and similarity metric

Score threshold defaults to 0.5; it is the minimum similarity score a match
must reach on the questions lane.
Raise it when loose matches are polluting downstream context, and lower it when
relevant documents are being excluded. Scores are calculated from the
configured metric: cosine uses 1 - distance, L2 uses 1 / (1 + distance), and
inner product negates the returned distance. Regardless of this setting, the
store drops results below its fixed 0.20 minimum similarity floor.

Similarity Metric defaults to cosine; l2 and inner_product are also accepted.
Select the metric that matches the embeddings and expected notion of closeness
before the table is first written, because it chooses the HNSW operator class
used for the index when the table is created. Each search ranks by the call's
metric; a metric other than the one the table was created with still works,
but its searches cannot use the index. An unsupported value is refused before
anything is sent.

### Hybrid search

Hybrid search is off by default. When it is on, each search on the questions
lane runs two searches and merges them into one list. One finds the chunks
that hold any of the question's words, ranked by PostgreSQL full-text search
(English stemming). The other finds the nearest chunks by embedding. Each
list is ranked, and the two are merged by rank (reciprocal rank fusion), so a
chunk found by both comes first. An exact name the embedding misses is still
found by its words, and a paraphrase is still found by its meaning. The score
threshold cuts the nearest chunks, never below the 0.20 floor, before the
merge. A match's score is then its merged score, a small number that only
orders the list.

The merge is standard reciprocal rank fusion (constant 60, both lists weighed
the same). A pipeline can set `hybrid_ranking` to `catalog` instead, a ranking
tuned for short catalog entries (RocketRide's MCP search): keyword matches are
ranked with their length taken into account, a keyword rank weighs 0.6 of a
meaning rank, and the constant is 5. The setting is not in the config panel.

The table needs a keyword index for this, which the server adds when the table
is first written. Turn Hybrid search on before that first write. A table made
without it is refused, not rebuilt, so use a new table. A filter's `parents`
list keeps only chunks whose parent is in the list, in every search.
Hybrid search needs the PostgreSQL store (RocketRide Cloud, or a self-hosted
server with a database broker).

### HNSW m and ef_construction

The table's HNSW index is created on first write. HNSW m defaults to 16 and
controls the graph degree; HNSW ef_construction defaults to 64 and controls the
candidate list used while building it. Higher values can improve search quality
at the cost of a more expensive, larger index. Values are clamped to pgvector's
supported ranges (m 2–100 and ef_construction 4–1,000), and ef_construction is
raised to at least twice m. These values do not rebuild an index that already
exists.

### Tool Server Name

The tool-server name defaults to `rrvector`. It labels this node in the
messages the tool functions return (for example a refused write names
`rrvector.delete`); agents and apps address the functions by the node's
pipeline id, which already keeps several vector stores apart.

### Expose as tools

Off by default. When off, the node offers no tool functions: an agent's call
fails with "not found in tool catalog", an app's with the engine's "No handler
found for tool" error, and a direct call returns a failure object. The
documents and questions lanes are unaffected. Turn it on only for a pipeline
whose agent or app is meant to read this table through tools. It is the node's
setting, not a per-call parameter: the node reads it when the pipeline starts,
only the value `true` turns it on, and a call cannot change it. These reads are
not restricted to the matches above the questions lane's score threshold;
`list_documents` lists every document, `objdir` one object ID per distinct
parent path.

### Allow writes through tools

Off by default, and read only while Expose as tools is on. When off, `upsert`,
`delete`, `soft_delete`, and `restore` are not offered: an agent's call fails
with "not found in tool catalog", an app's with the engine's "No handler found
for tool" error. `search`, `objdir`, `list_documents`, `get`, and `stats` keep
working, and the documents lane still writes. Turn it on only for a pipeline
whose agent or app is meant to manage the documents in this table. Like Expose
as tools, it is the node's setting, not a per-call parameter: only the value
`true` turns it on, and a call cannot change it.

### Database scope

Database picks whose RocketRide cloud database the node uses. It defaults to
`@org`. The word is resolved for whoever makes the request, not for the
pipeline: a pipeline another person runs reaches that person's scope (their
`@me`, their `@team`), and a run with no caller resolves it on the rung it runs
on. `@org` reaches the organization's database, as the default always did.

- **`@org`**: the database shared by everyone in the organization. Data from
  before this choice existed lives here.
- **`@team`**: the database of your default team (the first team in your team
  order). On a team deployment run with no caller (a schedule, a listener), the
  deployment's team; an organization deployment has no team, so it is refused.
- **`@me`**: your own database in this organization. On a team or organization
  deployment run with no caller there is no person, so it is refused.
- **`@<team name>`**: the database of a team of your organization by name, in
  any case (`@Development`). You must be a member of it.
- **`=team/<team id>`**: a team of your organization by its id: your own team,
  or another as that team's admin or an organization admin. A person's own run
  with no caller (a schedule, a listener, a scan) may name a team that person is
  a member of (any team of the organization for an organization admin), checked
  live each time the database is opened. A team deployment may name only its
  own team, and an organization deployment names no team (use `@org`).

An empty scope is read as `@org`, the organization's database, as older
pipelines meant it. Other identities (`=user/<id>`, `=org/<id>`), paths,
`@spec`, `@public` and `@user` are not database scopes.

Through the server's vector door a read returns at most 25,000 rows (a larger
one is refused, never cut), an operation runs 600 seconds at most whatever
the node's own setting, and a result is 64 MiB at most. These are new with the
door; the node had no such bounds before it.

An operation whose result held a row of more than 1 MiB closes its database
connection when it ends, and the next operation opens a new one: the
connection's driver keeps a buffer as large as the largest row it received
until it closes, which the server's memory pool would not otherwise count.
Inside a transaction the connection stays open until the transaction ends,
and that buffer is counted in the pool until then.

Each choice is a separate database. Switching does not move or copy data, and
a database you have not used yet is created empty on the first call that needs
it. Documents indexed into one database are not searchable from another; after
switching, send your documents through again to index them into the new one.

A request with a caller reaches the caller's scope: a public app's visitors
each reach their own database (`@me`), their own default team (`@team`) or
their own organization (`@org`), never the publisher's.

Access is checked on the first operation of each run, against the run's caller
and live account facts (membership, a team that still exists). A scope the run
may not reach fails that operation with a message that says which and why.

Saving or validating the pipeline does not check the scope. To check it before
a run, press **Test** in the node's settings. The server decides the scope in
the form, as you, and when the database is already there it opens the vector
door and says whether it answers. It saves nothing and creates nothing, and an
empty scope is tested as `@org`. A database that has not been created yet (or,
on a server with a database broker, one no run has opened in the last few
minutes) passes on the access check alone, and the row says it was not
reached: the first run creates or opens it, so a database that cannot be
provisioned or reached fails on that run, and a Test after it checks it.

## Notes

### Storage and retrieval behavior

The server creates the table on the first write and creates a metric-compatible
HNSW index then, with the call's HNSW settings. pgvector cannot create that
index for embeddings wider than 2,000 dimensions, so the node warns and searches
run without the index in that case. Keyword search uses a content LIKE match (with Hybrid search on, a
semantic search ranks keywords too, as above); semantic search needs an
embedding bound to the question and raises if none is available. Missing tables
produce empty search results rather than an error.

The search behavior below is the server's pgvector backend, which runs the
same statements this node ran before the vector door.

On pgvector 0.8 or newer, semantic search uses an iterative HNSW scan in strict
distance order. It can continue past deleted or metadata-excluded neighbours
and serve limits larger than the initial candidate budget. The setting is
transaction-local, so it works through a transaction pooler and does not persist
after the search. The server's HNSW scan and memory budgets still apply.

If that scan returns no matches meeting the score threshold (and the 0.20
minimum floor), the server retries exactly with the same filters and limit.
Iterative scans can still miss a relevant neighbour, particularly among many
duplicate vectors. The retry avoids an empty answer when an eligible match
exists, but scans the eligible vectors even when the answer is genuinely empty.
This can be expensive on large tables. A nonempty qualifying result does not
trigger the retry merely because it contains fewer matches than requested;
it remains approximate and does not guarantee all qualifying neighbours.

On pgvector older than 0.8, iterative scans are unavailable, so an underfilled
qualifying result also triggers the exact retry. An unbounded search
(`limit=null`) uses the exact query directly on every version. Score thresholds
still apply, so a response can contain fewer matches than requested.

Deleted objects are excluded by default, while document rendering reassembles
stored chunks by chunkId. When a batch holds an object's chunk 0, the store removes
that object's existing chunks before inserting the batch, preventing duplicate
data for a re-ingested object; a later batch of the same object without chunk 0 adds
to it, and keeps both copies of a chunk number it repeats (rows get generated IDs);
to change a chunk, write the object again from chunk 0. The deleted mark is the same one the `soft_delete`
tool sets and `restore` clears: a document in the trash keeps its rows and its
chunk IDs, and the `delete` tool removes rows for good.

### Where the work runs

The node holds no connection. The server runs every vector operation against
the scope's database, with the table layout and collection names the node has
always used, so collections written before the vector door existed stay
readable. No connection string, database name or password reaches the task;
the engine holds only a token for the server's doors, issued when it starts and
good only for its own pipes while they are open. Embeddings travel to the
server as 32-bit floats.

Each vector operation, and each transaction begun with begin, starts by
returning the database session's settings to the role's defaults
(`RESET SESSION AUTHORIZATION`, `RESET ROLE`, `RESET ALL`) and clearing what
an earlier caller left on it (`CLOSE ALL`, `DEALLOCATE ALL`, `UNLISTEN *`,
`pg_advisory_unlock_all()`, `DISCARD TEMP`, `DISCARD SEQUENCES`), in the same
message as its first statement. The cloud database is reached through a
pooler, and a `search_path` another call set, or a temporary table it made
named like a collection, would otherwise send a search to the wrong table.
The clear runs again before every commit, so a temporary table, a held
cursor, a prepared statement, a `LISTEN` or a session-level setting lives
for one operation or transaction, never longer, on a direct connection and
behind a pooler alike. The node makes none of these itself; on develop its
own connection kept them for the node's life.

### Self-hosted servers

On a self-hosted server without a database broker, each scope's database is a
SQLite file on the server's disk, under `<store root>/.node-db/<org>/`
(`user-<uid>.sqlite`, `team-<tid>.sqlite` or `org.sqlite`), outside every file
space, so neither a node's files nor a client path reaches it. Such a server
has one person, one team and one organization, all named `local`, and their
databases stay three separate files. A collection is a table with the same
columns, its embeddings stored as 32-bit float blobs. Semantic search ranks
every row that passes the filter on the server, with no HNSW index, so the
server refuses a semantic search of a collection above 200,000 chunks, naming
the cap. Writes are not held to that number, so a collection can grow past it
and its searches are then refused; the HNSW settings have no effect. Keyword search uses
a content LIKE match, as on PostgreSQL. A server whose store is a bucket
(`s3://` or `azure://`) refuses the database without a broker, because the
files need a local disk. With `RR_DB_BROKER_URL` and `RR_DB_BROKER_TOKEN` set,
a self-hosted server provisions PostgreSQL databases with pgvector as
RocketRide Cloud does.

### Memory on the server

The rows a database operation reads take memory on the RocketRide server from
one shared pool, `RR_DOORS_MEMORY_BYTES` (2 GiB by default). At most 32
operations read rows at once, and one operation's largest reservation is
2 x 3.0 x 64 MiB = 384 MiB; the pool caps the sum. The pool has a floor of
1536 MiB (about 1.6 GB, `MIN_MEMORY_BYTES`): four of the largest single
operation's reservation. A smaller `RR_DOORS_MEMORY_BYTES` is raised to the
floor, and the server logs a warning saying so. A value the server cannot use
stops it at start, with a sentence naming the variable: an
`RR_DOORS_MEMORY_BYTES` that is not a whole number of bytes written in digits
(16 GiB is 17179869184) or is above 1 TiB, an `RR_DOORS_ORG_SHARE` that is not
a decimal above 0 and at most 1 (1/32 is 0.03125), or an `RR_DOORS_POOL_WAIT`
outside 0.5 to 60 seconds. Rows reserve three times their
bytes on the wire, plus 16 bytes for each of their columns (libpq's own cost
of a column), as they arrive. After each batch the operation settles its
reservation to what it actually holds: the reply bytes it keeps (64 MiB at
most) and the rows it is still reading. Rows passed over or NULLed are given
back at the statement's end, and the rest when the operation's reply is built
or refused.

Three parties have a cap each: the organization whose database it is; the
person acting (the caller, where a scoped key or a delegated token is its own
user, or in a run with no caller the person whose run it is; a team or
organization deployment counts as itself); and the pipeline's owner (the
person, team or organization that deployed or runs the pipeline, so one
pipeline called from many organizations is bounded as one). One person acting
in many organizations is one person. Each cap is the pool times
`RR_DOORS_ORG_SHARE` (a quarter, 512 MiB by default), at all times: memory is
granted only when the pool has room for it and each of the three stays within
its cap, however much of the pool is free, and no number of others holding or
waiting changes a cap. On the single-tenant edition (a self-hosted, open-source
server) each cap is the whole pool unless `RR_DOORS_ORG_SHARE` is set, so
nothing changes there. A cap below one operation's largest reservation would
refuse every large row by itself, so at start-up the server raises the share
to fit 384 MiB and logs a warning naming `RR_DOORS_ORG_SHARE`,
`RR_DOORS_MEMORY_BYTES` and the 1536 MiB floor.

An operation waits for memory at most `RR_DOORS_POOL_WAIT` seconds (10 by
default), or until its own deadline when that comes first, whatever the
statement's own timeout; an operation that already holds memory and waits for
its next rows is held to the same bound. The operation is then refused: busy
when no row of it had moved yet, and a timeout once its rows had begun to
arrive; either way nothing of it is saved. Inside a transaction open on the
vector handle, a busy undoes only that operation and the transaction goes on;
a timeout after rows had moved aborts the transaction (aborted): roll it back,
then begin again.

A paged result's unread pages take memory from the same pool, under the same
three caps, for up to 90 seconds (their 60-second life plus the 30-second
sweep). They get it at once or not at all: when the pool or one of the caps
cannot hold them, the result is refused, not answered busy: the operation
itself ran and what it wrote stands (inside an open transaction, as part of
it); ask for fewer rows at once, or try again.

No operation is ever cancelled for memory: it keeps what it holds until its
own reply is built or refused. That leaves one stated limit: 1 /
`RR_DOORS_ORG_SHARE` identities, four by default (organizations, persons or
owners), each at its cap, fill the pool for as long as their operations run:
each until its deadline (every vector operation has one, writes included: 600
seconds), or, when the database stops answering, until the server's cancel
ends it. That cancel comes 15 seconds past the deadline and cuts the
connection about a second later, and the memory comes back once the operation
has unwound, so even the deadline plus 15 seconds is not a strict bound. The
operations of others then wait `RR_DOORS_POOL_WAIT` and are refused as above. Many accounts acting
together are the account layer's to stop, not the pool's. When a wait ends
because the pool was full, not because a party of the waiting operation was at
its cap, the server logs one warning beginning `[doors][ops]` that names the
waiting organization, the three organizations holding most memory (by id) and
the pool's size: at most one a minute for each organization, and at most ten a
minute in all.

On a hosted server the operator sizes the pool for the identities that must be
able to work at once: `RR_DOORS_MEMORY_BYTES` is the cap times that number, so
16 identities at 512 MiB need 8 GiB. The recommended hosted values, where the
server's memory limit is 48 GiB, are `RR_DOORS_MEMORY_BYTES=17179869184`
(16 GiB) and `RR_DOORS_ORG_SHARE=0.03125` (1/32): each cap stays 512 MiB, and
32 identities can work at their caps at once.

A chunk's metadata comes back from the database as JSON: a whole number of
more than 4,300 digits in it fails the node's own reading of the reply
(Python's limit on the digits of an integer), as it failed before the doors.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `rrvector.allow_write` | `boolean` | **Allow writes through tools**<br/>Permit the upsert, delete, soft_delete and restore tool functions to change this table in your RocketRide cloud database. Applies only while Expose as tools is on. Leave OFF unless a trusted application or agent needs to manage documents through tools; the documents lane and the read tools (search, objdir, list_documents, get, stats) are unaffected. | `false` |
| `rrvector.collection` | `string` | **Table**<br/>Name of the table to store vectors in your RocketRide cloud database. Every call reads and writes this table: a call cannot name another. | `"rocketride"` |
| `rrvector.expose_tools` | `boolean` | **Expose as tools**<br/>Offer this table to agents and apps as tool functions: search, objdir, list_documents, get and stats, plus upsert, delete, soft_delete and restore when writes through tools are allowed. Leave OFF unless a trusted application or agent in this pipeline is meant to read the table through tools; objdir and get together return the whole table, not only the matches the questions lane returns. The documents and questions lanes are unaffected. | `false` |
| `rrvector.hnsw_ef_construction` | `integer` | **HNSW ef_construction**<br/>HNSW build-time candidate list size used when the index is first created. | `64` |
| `rrvector.hnsw_m` | `integer` | **HNSW m**<br/>HNSW graph degree (max connections per layer) used when the index is first created. | `16` |
| `rrvector.profile` | `string` | **RocketRide cloud database**<br/>Connect to... | `"cloud"` |
| `rrvector.provider` | `string` |  | const: `"rocketride_vector"` |
| `rrvector.scope` | `string` | **Database**<br/>Whose RocketRide cloud database the node uses. @org (default): the organization's, shared by everyone in it. @team: your default team's (on a team deployment run with no caller, that team's). @me: your own (refused on a team or organization deployment run with no caller). @<team name>: a team you are a member of, by name. =team/<team id>: a team by its id: your own team, or another as that team's admin or an organization admin. An empty scope is read as @org, the organization's database, as older pipelines meant it. Each is a separate database: switching doesn't move data, and a new one starts empty. | `"@org"` |
| `rrvector.score` | `number` | **Score threshold**<br/>Minimum similarity score for a document to be returned by search. | `0.5` |
| `rrvector.serverName` | `string` | **Tool Server Name**<br/>Label for this store in tool-response messages (for example, a refused write names rrvector.delete). Pipeline agents address the available functions as node-id.function; apps use the function name and node ID. Changing this label does not change those addresses. See the node README for the available functions and their tool-exposure and write-permission settings. | `"rrvector"` |
| `rrvector.similarity` | `string` | **Similarity Metric**<br/>The similarity metric to use for vector search. Also selects the HNSW index operator class. | `"cosine"` |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/rocketride_vector)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
