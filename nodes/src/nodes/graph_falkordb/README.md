# graph_falkordb

A RocketRide graph node that translates questions or agent calls into Cypher for FalkorDB; choose it when a FalkorDB graph is the data source rather than an ArangoDB database.

## About FalkorDB

FalkorDB is a graph database that uses Cypher queries and the Redis protocol. A server can host multiple named graphs, which this node can list and select.

## What it does

The node uses the required LLM connection to translate natural-language questions to Cypher, validates the result with `EXPLAIN`, and returns graph data through a pipeline or tools. It also provides a direct Cypher tool for callers that already have a query. Choose it over `graph_arango` for FalkorDB and Cypher; normal queries use the server’s read-only operation until writes are explicitly enabled.

## Connections

| Connection | Required | Description |
|---|---|---|
| `llm` | yes | LLM used to craft Cypher from a question. |

## Lanes

| Lane in | Lane out | Description |
|---|---|---|
| `questions` | `table` | Emits a table result. |
| `questions` | `text` | Emits a text result. |
| `questions` | `answers` | Emits the answer result. |

## As a tool

The registered tool names are the bare method names below (an agent catalog namespaces them by the pipeline component id, not by the services.json `prefix`). It registers its FalkorDB-specific tools plus the inherited graph-tool surface.

| Function | Description |
|---|---|
| `get_data` | Requires a non-empty `question`; optional `limit` is clamped to the graph row cap. Returns sanitized rows, generated query, applied limit, and truncation state; generation/execution failure returns `error`, `valid: false`, and no rows. |
| `read_query` | Requires non-empty `query`; accepts optional object `params` and integer `limit`, and has no `graph` argument: it reads the default graph. It always runs through `GRAPH.RO_QUERY` after the read-only check, whatever `allow_writes` says. Returns rows with the nodes, relationships, and paths they hold (see below). Console-only. |
| `get_schema` | Takes no meaningful arguments and returns reflected `labels`, node properties, and relationships. It serves the default graph's schema reflected at start until `refresh_schema` replaces it. |
| `refresh_schema` | Re-reads the default graph's schema, replaces the cache, and returns it in the `get_schema` shape plus `refreshed_at`. A failed reflection, or a missing default graph on a read-only call, raises `Schema refresh failed: ...` and keeps the old schema. |
| `get_query` | Requires a non-empty `question`, with optional `limit`; returns validated read-only Cypher and `valid: true`, or an `error`/off-topic `answer` with `valid: false`. |
| `execute` | Requires raw `query`, accepts an optional object `params` for `$name` placeholders, and runs the statement without LLM translation; it raises an error unless `allow_execute` is enabled. A read whose result exceeds the execute row cap fails. A write whose result exceeds it is already saved, so it returns the capped rows with `truncated: true`. A reply that reaches the server's `RESULTSET_SIZE` counts as over the cap. |
| `dialect` | Takes no meaningful arguments and returns `{dialect: "falkordb"}`. |
| `query` | Requires non-empty `cypher`; accepts optional object `params` and optional `graph`. Returns columns, serialized rows, count, and truncation state; Redis failures return `error` with empty rows. |
| `list_graphs` | Takes no arguments and returns graph names, or `error` with an empty graph list on a Redis failure. |

`read_query` returns `{valid, query, rows, nodes, relationships, row_limit, truncated, truncated_by}`. A node, relationship or path in a row is a reference (`{kind: "node", id}`, `{kind: "relationship", id}`, or `{kind: "path", nodes, relationships}` with the path's nodes in traversal order); a map the query returns that has its own `kind` key comes wrapped as `{kind: "map", value}`, so it is never taken for a reference. The entities themselves are listed once in `nodes` (`{id, labels, properties}`) and `relationships` (`{id, type, start, end, properties}`). Node and relationship ids are strings. A relationship keeps its own `start` and `end`, so a path step that runs against a relationship is visible. `limit` is clamped to the node's read row cap, and a call also stops at 5,000 distinct nodes and 5,000 distinct relationships: `truncated_by` says which cap cut the result (`rows`, `nodes` or `relationships`), and a row that would pass a cap is left out whole, so every reference resolves. A refused query, or a database error, returns `valid: false` with `error` and empty lists. `read_query` is console-only: the in-engine agent host leaves it out of an agent's tool list and refuses it by name, while a client over DAP (an app, the SDK) calls it. Unlike `query`, it reads `RESULTSET_SIZE` on each call: while that is at or below the row limit, a reply that reaches it is flagged `truncated` (`truncated_by` `rows`), since a complete reply of exactly that size looks the same.

## Profiles

Default: **Manual configuration (host and port)** (`default`).

| Profile | Model | Context |
|---|---|---|
| `default` *(default)* | Manual configuration | Uses host and port fields. |
| `url` | FalkorDB URL | Uses the supplied connection string. |
| `connection` | FalkorDB connection | Uses the address and login of a FalkorDB connection chosen in Settings > Agent Connections. |

## Configuration

Select Manual configuration for host and port fields, the URL profile for a connection string, or the FalkorDB connection profile for a connection held in Settings > Agent Connections. Every profile includes graph, LLM context, query safety, result caps, and timeout settings; begin with the defaults and adjust only for the actual graph and workload.

### Connection and credentials

The manual profile passes host, port, optional username/password, and TLS to the FalkorDB client. Over TLS (the TLS field, or a `falkors://` or `rediss://` URL), the client also trusts the CA in the engine's `RR_OUTBOUND_CA_FILE`, beside the system's roots. The URL profile requires a `falkor://`, `falkors://`, `redis://`, `rediss://`, or `unix://` URL. If a Password field is set with a URL, the node removes an embedded password and uses the field value, so the two cannot silently disagree.

### Graph description and retries

`graph` selects the named graph when a tool caller does not supply one, defaulting to `agent` when left blank. FalkorDB accepts a query against a missing graph and only fails later, on the first result, with a Redis-level error that gives no hint the graph itself was the problem, so the node checks the graph at two points. At pipeline start, the node connects and lists the server's graphs, so a wrong host or password fails there; a missing graph does not fail the start, because the two write switches are set per call. During a call that uses the default graph with neither write path on, a missing graph fails the call with a message naming the available graphs, and the node looks again on each such call until the graph exists (once it has seen the graph it stops looking, so a graph deleted later surfaces as FalkorDB's own error); a call with a write path on skips the check, since FalkorDB creates a graph lazily on its first write. `get_schema` does not check at all: it returns the schema read at pipeline start, which is empty while the default graph is missing, until `refresh_schema` replaces it. `refresh_schema` checks as a read-only call does, so with neither write path on a missing default graph fails it and the old schema stays. A `query` call that supplies its own `graph` argument is not checked either, so a missing graph there surfaces as FalkorDB's own error rather than the list of available graphs. `db_description` is supplied to the LLM when it writes Cypher; add labels, relationships, and domain language when generation targets the wrong shape. `max_attempts` defaults to five and controls how often a rejected `EXPLAIN` result is repaired.

### Write access, row caps, and timeout

`allow_writes` defaults to false, using `GRAPH.RO_QUERY` so the server rejects write clauses. With it off, `query` also runs the node's read-only check before the server sees the query, the same check generated reads pass: it refuses write clauses, `PROFILE`, admin commands, `USE`, and any `CALL` of a procedure not on the read list (`db.labels`, `db.relationshipTypes`, `db.propertyKeys`, `db.indexes`, `db.constraints`, and the fulltext and vector index queries `db.idx.fulltext.queryNodes` and `db.idx.vector.queryNodes` with their relationship forms). `extra_read_procedures` adds exact procedure names, such as `algo.pageRank`, to that list; it takes no wildcards and is configuration only, so neither a pipeline caller nor an agent can set it. Enable `allow_writes` only for a trusted workload; direct `query` then uses `GRAPH.QUERY` and can return write statistics. `max_rows` truncates ordinary results and marks them truncated; `max_execute_rows` caps what `execute` returns. FalkorDB saves a statement before it returns and cannot roll it back, so the cap applies to the reply: a read over the cap fails, while a write over the cap returns the first rows with `truncated: true` and no error, because retrying a saved write would store it twice. `query_timeout_ms` bounds a single server query.

Both caps are applied after the client has read the whole server reply, so neither limits what one query loads into worker memory. The bound for that is FalkorDB's own `RESULTSET_SIZE` setting, which the official Docker image sets to 10,000. The server cuts a larger result to that size without reporting it. `execute` reads `RESULTSET_SIZE` on every call and treats a reply that reaches it as over the cap, since a complete reply of exactly that size looks the same: a read fails, and a write returns its rows with `truncated: true`. The `query` tool does not read it, so while `RESULTSET_SIZE` is below `max_rows`, a `query` result can be incomplete with no `truncated` flag and no error.

## Authentication

Manual connections can omit credentials or provide the configured username and password. URL connections may carry credentials, but the separate Password field takes precedence when present. The node probes the connection at startup, so malformed connection settings or an unavailable server fail before a tool call. A configured graph that does not exist fails each read-only call that uses it as the default graph with a clear message (a write-capable call may create it), rather than surfacing as a Redis error on the query. The node remembers a graph once it has found it, so a graph deleted afterwards is reported by FalkorDB itself.

On the FalkorDB connection profile, the node uses a FalkorDB connection chosen in Settings > Agent Connections. A FalkorDB connection holds either a host and port (with an optional username, password, and TLS switch) or a `redis://`, `rediss://`, `falkor://`, or `falkors://` URL that may carry the login, never both. On that profile the node's own host, port, username, password, TLS, and URL are not used: it connects with the connection's values only and sends the login only to that server, while the graph and the query settings stay the node's own. The Manual configuration and URL profiles ask for no connection and run as before, an empty password included (a server with no auth).

## Notes

### Result representation

The direct query tool serializes graph nodes, relationships, paths, maps, lists, and temporal values into JSON-safe values. It returns no more than the configured row cap, allowing agents to recognize broad results through the `truncated` flag.

### Explore button

When the node starts, it publishes an `open-tool` status note naming
`rocketride.graph` (Graph Explorer) once per control, so the running node
shows an **Explore** button on the canvas. The button opens the node in
Graph Explorer (`apps/graph-ui`), which runs read-only Cypher on it through
`read_query`. A note that cannot be published is logged at debug level and
does not stop the node.

## Upstream docs

- [FalkorDB documentation](https://docs.falkordb.com/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `graph_falkordb.allow_execute` | `boolean` | **Allow Execute**<br/>Enable the execute tool, which runs raw Cypher with no LLM translation and no read-only gate. Leave OFF unless a trusted application explicitly needs to issue Cypher directly. | `false` |
| `graph_falkordb.allow_writes` | `boolean` | **Allow Writes**<br/>Permit CREATE/MERGE/SET/DELETE in the query tool. When off, queries run via GRAPH.RO_QUERY and the server itself rejects write clauses. | `false` |
| `graph_falkordb.db_description` | `string` | **Graph Description**<br/>What is this graph used for? Describe its content and domain, this helps the LLM generate more accurate Cypher queries. | `""` |
| `graph_falkordb.graph` | `string` | **Default Graph**<br/>A FalkorDB server hosts many graphs. This is the one queried when the caller does not name another. | `"agent"` |
| `graph_falkordb.host` | `string` | **Host**<br/>FalkorDB host, e.g. localhost or your-instance.falkordb.cloud. | `"localhost"` |
| `graph_falkordb.max_attempts` | `integer` | **Max Validation Attempts**<br/>Maximum number of times to re-ask the LLM if EXPLAIN rejects the generated Cypher query. | `5` |
| `graph_falkordb.max_execute_rows` | `integer` | **Max Execute Rows**<br/>Upper cap on rows returned by the execute tool. A read over the cap fails. A write over the cap is already saved, so it returns the first rows flagged as truncated. | `25000` |
| `graph_falkordb.max_rows` | `integer` | **Max Rows**<br/>Upper cap on rows returned per query. Results beyond it are cut and flagged as truncated. | `250` |
| `graph_falkordb.password` | `string` | **Password**<br/>Password for the FalkorDB instance. Stored encrypted. When set it is the one used, replacing any password embedded in the FalkorDB URL. Leave empty for no auth, or to use the one the URL already carries. | `""` |
| `graph_falkordb.port` | `integer` | **Port**<br/>FalkorDB port (Redis protocol). FalkorDB Cloud assigns a per-instance port. | `6379` |
| `graph_falkordb.profile` | `string` | **Connection**<br/>How this node connects to FalkorDB | `"default"` |
| `graph_falkordb.query_timeout_ms` | `integer` | **Query Timeout (ms)**<br/>Server-side timeout for a single query. | `30000` |
| `graph_falkordb.tls` | `boolean` | **TLS**<br/>Connect with TLS. Required by FalkorDB Cloud TLS endpoints. | `false` |
| `graph_falkordb.url` | `string` | **FalkorDB URL**<br/>Connection string as shown in the FalkorDB Cloud console, e.g. falkor://falkordb@r-xxxx.instance-yyyy.cloud:53939. Use falkors:// for TLS. The URL may carry credentials, so it is stored encrypted; the password can also be left out of it and typed in the Password field below, which then replaces whatever the URL embeds. | `""` |
| `graph_falkordb.username` | `string` | **Username**<br/>Username, e.g. "default" for FalkorDB Cloud. Leave empty for no auth. | `""` |

## Dependencies

- `falkordb` `>=1.6.1,<2`
- `redis` `>=7.1,<8`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/graph_falkordb)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
