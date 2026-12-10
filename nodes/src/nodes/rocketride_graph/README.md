# rocketride_graph

A RocketRide graph database node for natural-language Cypher queries against
an Apache AGE graph in a RocketRide cloud database. Pick it over
rocketride_sql when relationships and traversals are the data model.

## What it does

The node accepts questions, asks its required LLM to generate read-only Cypher,
and returns rows as a table, text, or answer. Every query goes through the
node's graph door (`self.graph`): the node names only the scope it is
configured with and the graph, and the server picks the database, translates
the Cypher to Apache AGE SQL and runs it, so no connection string reaches the
task. It also exposes graph discovery and query functions to an agent. Use it for
graph labels, relationships, and multi-hop traversal; use rocketride_sql for
relational SQL or rocketride_vector for embedding-backed document retrieval.

## Connections

| Connection | Required | Description |
| --- | --- | --- |
| llm | yes | Produces Cypher from a natural-language question. |

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| questions | table | Returns an executed graph-query result as a Markdown table. |
| questions | text | Returns the graph-query result as text. |
| questions | answers | Returns the graph-query result on the answers lane. |

## As a tool

The inherited graph functions are registered under the bare names below; this
node defines no configurable server-name prefix. Inputs are JSON objects.

| Function | Description |
| --- | --- |
| get_data | Converts required natural-language question to a safe read-only Cypher query and returns rows; limit is optional. |
| read_query | Runs required Cypher query you wrote, read-only, against the call's graph; optional params and limit. Returns rows with the nodes, relationships, and paths they hold (see below). Console-only. |
| get_schema | Returns the discovered labels, sampled node properties, and relationships. |
| refresh_schema | Asks the gateway to reflect the call's graph again, past its 60-second cache, and returns the schema in the get_schema shape plus refreshed_at; the next get_schema and query generation read it. The gateway drops its cached entry first and reflects best-effort, as every read does: a label listing that fails returns an empty schema (not cached), a label whose property sample fails comes back with no properties, and an edge whose sample fails comes back with empty start and end labels, both cached that way, so none of these raises. A missing graph, a failed existence check, or a reflection past its time or cancelled raises `Schema refresh failed: ...` (the old entry is not kept); a refusal comes back as `error`. |
| get_query | Converts required natural-language question to read-only Cypher without executing it; limit is optional. |
| execute | Runs required raw Cypher query when direct execution is enabled; optional params binds `$name` values (for example `{"rows": [...]}` for `UNWIND $rows`), which need no escaping and do not count toward the 10,000-character query limit (params JSON is capped at 8 MiB). The statement may also be sent as sql, the key client.database.query uses; session_id and row_mode 'array' are refused, because graph nodes have no transactions and return row objects. If the result has more rows than the execute row limit, the call fails and nothing is saved. Remove repeated keys first, on both AGE versions: on 1.5.0, `UNWIND $rows ... MERGE` creates duplicates when rows repeat a key; on 1.6.0, rows that repeat a key keep only one write. |
| dialect | Returns {"dialect": "age"}. |

get_data defaults to the shared read limit, then clamps the requested limit to
the configured Max read rows ceiling. A successful result contains
{valid, rows, query, row_limit, truncated}. Generation, validation, or
execution failure returns {valid: false, error, query, rows: []}; a non-graph
question may instead carry an LLM answer with valid: false.

read_query runs the same read-only check as generated Cypher, then the safe
translation (no writes, no CALL) in a READ ONLY transaction. It returns `{valid, query, rows, nodes, relationships, row_limit, truncated, truncated_by}`. A node, relationship or path in a row is a reference (`{kind: "node", id}`, `{kind: "relationship", id}`, or `{kind: "path", nodes, relationships}` with the path's nodes in traversal order); a map the query returns that has its own `kind` key comes wrapped as `{kind: "map", value}`, so it is never taken for a reference. The entities themselves are listed once in `nodes` (`{id, labels, properties}`) and `relationships` (`{id, type, start, end, properties}`). Node and relationship ids are strings. A relationship keeps its own `start` and `end`, so a path step that runs against a relationship is visible. `limit` is clamped to the node's read row cap, and a call also stops at 5,000 distinct nodes and 5,000 distinct relationships: `truncated_by` says which cap cut the result (`rows`, `nodes` or `relationships`), and a row that would pass a cap is left out whole, so every reference resolves. A refused query, or a database error, returns `valid: false` with `error` and empty lists. `read_query` is console-only: the in-engine agent host leaves it out of an agent's tool list and refuses it by name, while a client over DAP (an app, the SDK) calls it.
AGE ids are 64-bit integers that can pass what a JavaScript number holds exactly,
which is why node and relationship ids come back as strings. An id returned as a
value (`RETURN id(n)`, `start_id(r)`, `end_id(r)`) is still a number; return the
node or relationship itself to get its id as a string. The graph door hands the
node a vertex, edge or path as plain values, so the node reads them back by shape:
a map the query builds with exactly a vertex's keys (`id`, `label`, `properties`)
or an edge's (`id`, `label`, `start_id`, `end_id`, `properties`) and an integer
`id` comes back as a node or relationship too. Each id is listed once, as first
read: such a map that shares its id with a real node or relationship takes that
entity's place in `nodes` or `relationships` when it is read first (earlier in the
row or in an earlier row), and otherwise becomes a reference to it, its own values
dropped. Likewise a list the query builds of node, relationship, node, ... (three
or more, alternating) comes back as a path,
and a zero-length path (`MATCH p = (n) RETURN p`) comes back as a list holding its
one node, not as a path.

get_query returns {query, valid: true} only after its safe-query checks.
execute bypasses the read-only gate but still passes Cypher through the AGE
translation and resource limits; it raises if direct execution is disabled or
the input is invalid, and otherwise returns {rows, affected_rows}.

When the server refuses the database (the chosen Database is not one the run
may reach, or the server has no RocketRide cloud database; see Limitations),
get_data and get_query return {valid: false, error} and get_schema returns
{error} with the server's sentence; execute raises with that sentence; and the
questions lane writes it to the wired lanes. No LLM call is made before the
refusal.

The translator also guards AGE gaps that would otherwise return wrong data
without an error, with rules for the AGE version the database reports (1.5.0 or
1.6.0; any other version gets the 1.5.0 rules). An empty-list test such as
`x IN []` is rewritten to `false`, its standard Cypher value.

After a MERGE, SET, REMOVE and DELETE are checked. AGE 1.5.0 applies them only
to the first node or edge a MERGE creates in a statement, so they are rejected
unless they change a variable bound before that MERGE, or the node of a
single-node MERGE that starts the query; for a bulk upsert, run the MERGE, then
the SET as a separate execute call, for example
`UNWIND $rows AS row MATCH (n:Item {id: row.id}) SET n.name = row.name`.
AGE 1.6.0 applies them to every entity a MERGE creates, so the one-call form
`UNWIND $rows AS row MERGE (n:Item {id: row.id}) SET n.name = row.name` works.
It is still rejected when one MERGE-created entity would be written from several
rows, for example a node with a fixed key such as `{name: 'acme'}` that every row
reaches, because AGE keeps only one of those writes.

On both versions, keep keys unique within one call: when two rows reach the same
node or edge, AGE keeps only one of their writes. Properties written inside the
MERGE pattern are stored, but MERGE matches on them: with different values it
creates a second node or edge.

## Configuration

The single built-in profile supplies the default graph name. The node names
only whose RocketRide cloud database it uses (Database, below); the server
reaches that database for the run, so there is no host, user, password, or
database name to enter, and none reaches the pipeline. Start with the defaults,
then tune the graph context and read limits around the size and shape of the
graph your LLM must query.

### Graph name and graph description

Graph name defaults to rocketride and must name an existing AGE graph; it is a
per-call parameter, so a call may name another graph of the database. Every
call that reads the schema checks the graph exists (a missing one fails that
call; the node never creates a graph), and the server keeps the reflected
schema for a minute. Graph description is empty by
default and becomes LLM context, so describe labels, relationship meaning, and
domain vocabulary when those are not obvious from reflected schema. Change the
graph name when the database contains multiple AGE graphs; update the
description with it so generated Cypher targets the right model.

### Validation attempts and read rows

The node retries failed Cypher validation up to five times by default, and up
to 20 at most. Raise
Max validation attempts for a complex schema where the returned validation error
is likely to let the LLM repair its query, or lower it to fail faster. Max read
rows defaults to 1,000 and is an owner-controlled cap for both the questions
lane and get_data; increase it only when agents truly need larger result sets,
since results beyond the cap are intentionally truncated.

### Query timeout

Query timeout (ms) defaults to 30,000 and is applied inside each query's
transaction. Reduce it to protect an interactive pipeline from expensive
traversals; increase it only for known queries that legitimately need more
time. The server allows a graph query 600 seconds at most (the setting takes up
to 600,000 ms), and a result 64 MiB at most, refused past it, never cut. It
works with the row cap: one limits execution time and the other limits returned
data.

The 64 MiB counts each value as the text the database writes it in, the JSON
form of the value (a node or relationship with its id, label and properties),
where every `"` and `\` inside a string is written with a backslash before it.
A result of plain text reaches the cap at about 64 MiB of text; text in which
every character is a quote or a backslash counts double, so its cap is 32 MiB.
Text heavy in quotes or backslashes (JSON, code) reaches the cap sooner than
its own size suggests.

### Allow direct query execution

This setting is off by default. Turning it on permits raw Cypher through the
execute tool; those calls skip LLM translation and the
safe read-only gate. They still use the AGE translator and its resource
controls. Enable it only for trusted callers that require writes or raw Cypher.
It is the node's setting, not a per-call parameter, so a call cannot turn it on.

Max execute rows caps what one execute call returns: 25,000 rows by default,
and at most 25,000. A result with more rows fails, and a write is rolled back
first, so nothing of it is saved and a retry cannot store it twice. Lower it to
keep a trusted caller's raw queries small.

### Database scope

Database names whose RocketRide cloud database the node uses, as a scope word.
It is configuration, not a per-call parameter, so a caller cannot switch it.
It defaults to `@org`. The word is resolved for whoever makes the request, not
for the pipeline: a pipeline another person runs reaches that person's scope
(their `@me`, their `@team`), and a run with no caller resolves it on the rung
it runs on. `@org` reaches the organization's database, as the default always
did.

- **`@org`** (default): the database shared by everyone in the organization.
  Data from before this choice existed lives here.
- **`@team`**: the database of the caller's default team (the first team in
  their team order). On a run with no caller, the run's team: your current dev
  team on a builder run, the team a deployment is billed to.
- **`@me`**: the caller's own database. On a team or organization deployment
  run with no caller (a schedule, a listener) there is no person, so it is
  refused.
- **`@<team name>`**, for example `@Development`: that team's database, in the
  caller's organization, for a member of the team only. Any case.
- **`=team/<team id>`**: a team of the caller's organization by its id: the
  caller's own team, or another as that team's admin or an organization admin.
  A person's own run with no caller (a schedule, a listener, a scan) may name a
  team that person is a member of (any team of the organization for an
  organization admin), checked live each time the database is opened. A team
  deployment may name only its own team, and an organization deployment names
  no team (use `@org`).

An empty scope is read as `@org`, the organization's database, as older
pipelines meant it.

Each choice is a separate database. Switching does not move or copy data, and
a database you have not used yet is created empty on its first use. Every
database, new ones included, comes with a graph named rocketride, so the
default Graph name works in each.

The server decides what each word reaches from the run and its caller, at the
node's first call of each run, and refuses a database the caller may not use
with a sentence that says which and why. A pipeline exposed through a public
link resolves each visitor's words in the visitor's own organization; with an
endpoint key, the caller is the key's owner.

A pipeline saved with the older Organization, Team or Personal values is
converted when it is opened: Organization becomes `@org`, Team `@team`,
Personal `@me`, and an empty scope `@org`. A pipeline that named a team's
database by id becomes `=team/<its id>`; one that named a user's database by id
cannot be converted and is refused, naming the node.

Saving or validating the pipeline does not check the scope. To check it before
a run, press **Test** in the node's settings. The server opens the graph door
for the scope and graph name in the form, as you, and says whether it answers.
It saves nothing, and an empty scope is tested as `@org`.

## Limitations

This node runs on the RocketRide engine host and does not support remote
execution. It holds no database connection and no credential: every query
runs in the RocketRide server, which reaches the database for the run. A
server without a RocketRide cloud database (a local or self-hosted server
with no database broker) refuses every call of this node with a sentence
naming the settings it needs (RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN); use a
connection-configured node such as graph_neo4j or graph_falkordb there. On
RocketRide Cloud, that refusal is a server configuration error: contact the
server operator to restore it and retry. The database must contain the
configured graph. Read paths are intentionally read-only; raw execution
remains disabled until explicitly enabled. Each query is one transaction of
its own: the node has no transaction that spans calls.

Each call starts by returning the database session's settings to the role's
defaults (`RESET SESSION AUTHORIZATION`, `RESET ROLE`, `RESET ALL`) and
clearing what an earlier caller left on it (`CLOSE ALL`, `DEALLOCATE ALL`,
`UNLISTEN *`, `pg_advisory_unlock_all()`, `DISCARD TEMP`,
`DISCARD SEQUENCES`), in the same message as its first statement, and runs
the clear again before its commit. The cloud database is reached through a
pooler, so a temporary table, a held cursor, a prepared statement, a
`LISTEN` or a session-level setting lives for one call, never longer, on a
direct connection and behind a pooler alike, and a prepared statement
another call left can never collide with the one a query prepares. The node
makes none of these itself; on develop its own connection kept them for the
node's life.

## Notes

### Translation and schema discovery

Apache AGE cannot execute bare Cypher. Every query path is translated in the
RocketRide server, for the AGE version the database reports, and the safe path
runs in a read-only transaction with a semantic firewall, the base Cypher
safety check, and a transaction-local statement timeout. Schema reflection is
best effort: it lists AGE labels, samples node properties, and samples
relationship endpoints; a reflection the database refuses warns and leaves
the schema empty rather than failing the call.

### Functions the read-only path allows

The read-only path (the questions lane, get_data and get_query) refuses, before
translation, a write clause (CREATE, MERGE, SET, REMOVE, DELETE), a CALL, and
every function call that is not on the list below. A function named with a
schema (`pg_catalog.set_config(...)`, back-quoted or not) is refused by name,
whatever follows the dot. This is a change from the node before the doors,
which refused only writes and CALL.

The reason is security: AGE runs a schema-qualified function in Cypher as the
PostgreSQL function it names, and a read-only transaction does not stop most of
them. `pg_catalog.set_config` would lift the query's statement timeout,
`pg_catalog.query_to_xml` runs SQL text of its own, and
`pg_catalog.pg_advisory_lock` takes a lock that outlives the query. So the
read-only path calls Cypher's own functions and nothing else.

The functions allowed, matched in any case:

- Predicate: `exists`.
- Aggregates: `avg`, `collect`, `count`, `max`, `min`, `percentileCont`,
  `percentileDisc`, `stDev`, `stDevP`, `sum`.
- Scalars: `coalesce`, `end_id`, `endNode`, `head`, `id`, `label`, `last`,
  `length`, `properties`, `size`, `start_id`, `startNode`, `timestamp`,
  `toBoolean`, `toFloat`, `toInteger`, `type`.
- Lists: `keys`, `labels`, `nodes`, `range`, `relationships`, `reverse`,
  `tail`, `toBooleanList`, `toFloatList`, `toIntegerList`, `toStringList`.
- Strings: `left`, `lTrim`, `replace`, `right`, `rTrim`, `split`,
  `substring`, `toLower`, `toString`, `toUpper`, `trim`.
- Numbers: `abs`, `ceil`, `floor`, `rand`, `round`, `sign`, `e`, `exp`,
  `log`, `log10`, `sqrt`, `pi`, `acos`, `asin`, `atan`, `atan2`, `cos`,
  `cot`, `degrees`, `haversin`, `radians`, `sin`, `tan`.

`datetime` and `shortestPath` are on the list only so the translator refuses
them with its own guidance: AGE has neither. Any other function, an AGE or
PostgreSQL one included, is refused with words naming it.

The execute tool (raw Cypher, when direct execution is enabled) is held to the
same list and the same CALL and schema-name refusals; only its write clauses
(CREATE, MERGE, SET, DELETE, REMOVE) differ from the read-only path. This is a
change from the node before the doors, where a write with direct execution
enabled ran with no function or CALL check: a function of your own in the
graph's database (one taking agtype, which AGE can call from Cypher, with or
without its schema) can no longer be called from a write. Compute the value in
the pipeline, or in a query of the database node, and write it as a literal.

### Large values

A value that holds graph entities (vertices, edges or paths) is decoded on the
server by a parser that costs about 125-180 MiB of memory for each MiB of the
value's text, so one such value is refused, in words, when its text passes
1 MiB (`MAX_AGTYPE_VALUE_BYTES`): about 10,000 small vertices, 7,500 edges or
3,000 one-hop paths in one value. The node before the doors decoded such values
in its own process and returned them. Return rows instead of one collected
value (`MATCH (n) RETURN n`, not `RETURN collect(n)`): each row is its own
value, and the result as a whole is bounded only by the 64 MiB cap. A value
with no entities (lists and maps of numbers, strings and booleans, however
large) is never refused by this bound.

An operation whose result held a row of more than 1 MiB closes its database
connection when it ends, and the next operation opens a new one: the
connection's driver keeps a buffer as large as the largest row it received
until it closes, which the server's memory pool would not otherwise count.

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
default), or until its own deadline when that comes first, whatever the query
timeout; an operation that already holds memory and waits for its next rows is
held to the same bound. The query is then refused: busy when no row of it had
moved yet, and a timeout once its rows had begun to arrive. Each query is one
transaction of its own, so either way nothing of it is saved.

A paged result's unread pages take memory from the same pool, under the same
three caps, for up to 90 seconds (their 60-second life plus the 30-second
sweep). They get it at once or not at all: when the pool or one of the caps
cannot hold them, the result is refused, not answered busy: the query itself
ran and what it wrote stands; ask for fewer rows at once, or try again.

No operation is ever cancelled for memory: it keeps what it holds until its
own reply is built or refused. That leaves one stated limit: 1 /
`RR_DOORS_ORG_SHARE` identities, four by default (organizations, persons or
owners), each at its cap, fill the pool for as long as their operations run:
each until its deadline (every graph operation has one, writes included: its
timeout, 30 seconds when the call names none, 600 at most), or, when the
database stops answering, until the server's cancel ends it. That cancel comes
15 seconds past the deadline and cuts the connection about a second later, and
the memory comes back once the operation has unwound, so even the deadline plus
15 seconds is not a strict bound. The operations of others then wait
`RR_DOORS_POOL_WAIT` and are refused as above. Many accounts acting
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

AGE's agtype values (vertices, edges, paths and their properties) come back as
JSON: a whole number of more than 4,300 digits in one fails the node's own
reading of the reply (Python's limit on the digits of an integer), as it
failed before the doors.

### Explore button

When the node starts, it publishes an `open-tool` status note naming
`rocketride.graph` (Graph Explorer) once per control, so the running node
shows an **Explore** button on the canvas. The button opens the node in
Graph Explorer (`apps/graph-ui`), which runs read-only Cypher on it through
`read_query`. A note that cannot be published is logged at debug level and
does not stop the node.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `rocketridegraph.allow_execute` | `boolean` | **Allow direct query execution**<br/>Permit callers of the execute tool to run raw Cypher without LLM translation or read-only safety checks. Resource limits still apply. Leave OFF unless a trusted application explicitly needs to issue Cypher directly. | `false` |
| `rocketridegraph.db_description` | `string` | **Graph description**<br/>What is this graph used for? Describe its content and purpose, this helps the LLM generate more accurate queries. | `""` |
| `rocketridegraph.graph` | `string` | **Graph name**<br/>Name of the AGE graph to query in your RocketRide cloud database | `"rocketride"` |
| `rocketridegraph.max_attempts` | `integer` | **Max validation attempts**<br/>Maximum number of times to re-ask the LLM if validation rejects the generated Cypher | `5` |
| `rocketridegraph.max_rows` | `integer` | **Max read rows**<br/>Row ceiling for read queries on the questions lane and get_data tool | `1000` |
| `rocketridegraph.profile` | `string` |  | `"default"` |
| `rocketridegraph.query_timeout_ms` | `integer` | **Query timeout (ms)**<br/>Per-query statement timeout applied inside each query's transaction | `30000` |

## Dependencies

- `psycopg2-binary` `==2.9.12`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/rocketride_graph)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
