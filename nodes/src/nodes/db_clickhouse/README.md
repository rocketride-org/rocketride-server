# db_clickhouse

A RocketRide database node for asking natural-language questions of ClickHouse
with an LLM, either on pipeline lanes or through agent tools. Choose it when
your data is in ClickHouse and you need its native-protocol connection.

## About ClickHouse

ClickHouse is the database product this node connects to. This implementation
uses the `clickhouse-sqlalchemy` dialect with the `clickhouse-driver` backend
over ClickHouse's native TCP protocol.

## What it does

On the `questions` lane, the node gives its reflected database schema and
optional database description to the connected LLM, asks it for a `SELECT`,
validates that query with `EXPLAIN`, and sends the result to the requested
`table`, `text`, or `answers` lane. It is also an agent tool node, so an agent
can retrieve data, inspect the cached schema snapshot (refreshable with
`refresh_schema`), generate SQL, or—when explicitly enabled—run raw SQL.
Unlike a write-oriented relational database node, its declared lanes contain
no data-ingestion input.

## Connections

| Connection | Required | Description |
| --- | --- | --- |
| `llm` | no | LLM used to craft SQL queries from questions; not needed for execute (raw SQL) |

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `questions` | `table` | Send query results as a Markdown table. |
| `questions` | `text` | Send the result as text. |
| `questions` | `answers` | Send the result as an answer. |

## As a tool

The registered tool names are bare method names; this node declares no
configurable server-name prefix.

| Function | Description |
| --- | --- |
| `get_data` | Generate a safe `SELECT` from a question and execute it. |
| `get_schema` | Return the schema snapshot the node currently holds. |
| `refresh_schema` | Re-read the schema, replace the cache, and return it. |
| `get_sql` | Generate a safe `SELECT` without executing it. |
| `execute` | Run raw SQL, bypassing LLM translation and the safety check. |
| `begin` | Opens no transaction (ClickHouse has none); needs an open pipe, as on other databases. |
| `commit` | Ends what `begin` started on the pipe; its statements were already executed. |
| `rollback` | Ends what `begin` started on the pipe; this undoes nothing. |
| `dialect` | Return `{ "dialect": "clickhouse" }`. |

`get_data` and `get_sql` require a non-empty `question`; `get_data` accepts an
optional `limit`, defaulting to 250 and clamped to 1–25,000. `get_schema`
accepts an optional `table`; an unknown table returns an `error` field, while
omitting it returns all reflected tables. `get_schema` serves the snapshot the
node currently holds — the reflection taken at start-up, replaced by each
`refresh_schema` call — so DDL run since the last reflection is invisible to
it until the next one. `refresh_schema` takes no arguments, re-reflects the
database, replaces that database-wide cache, and returns the `get_schema`
shape plus a `refreshed_at` UTC timestamp. If the database refuses the
reflection — a revoked grant, a lock timeout, a table dropped mid-walk — the
call fails with `Schema refresh failed:` followed by the database's own
message (for a table that disappeared mid-walk, the name of that table) and
leaves the cached schema exactly as it was. `get_data` returns
`{valid, rows, sql, row_limit}` on success; a non-database question returns
`{valid: false, answer}`, and a query execution failure returns
`{valid: false, error, sql, rows: []}`.

`execute` requires non-empty `sql` and optionally accepts positional values
for `$1`, `$2`, and so on. It returns
`{rows, affected_rows}`. A failed statement raises `SQL execution failed:`
followed by `Error <code>:` and ClickHouse's own primary message,
identically after `begin` and without it. The `clickhouse+native://`
driver does not raise a DBAPI error, so the node unwraps it to the driver
error it carries; the code and message come from the server's
own `ServerException`. The driver interpolates bound values into the
statement, so where ClickHouse repeats the statement or its input it repeats
the caller's values. That is removed: SQLAlchemy's `[SQL: ...]` /
`[parameters: ...]` echo, the stack trace, the `failed at position` quotation,
the rest of the input after `here:`, `before:` or `at:` (the remaining
`INSERT ... VALUES` rows), the expression after `Cannot deduce template of
expression:` and `(result column not found):`, the `Row N:` dump of a CSV or
TSV parse error, the text after `in scope`, `In query`, `while processing
query:`, `while processing:` and `While processing` (with the `required
columns` list), and a runtime context, `: while executing 'FUNCTION ...'`.
These are the shapes the node recognises, not a promise that ClickHouse has no
other. ClickHouse's own sentence is kept, so it can name a value or an
identifier the statement carried or touched. A `throwIf` message (code 395) is
the caller's own text: it comes back whole with its runtime context dropped,
while one reported without that context gets the markers like any other
message. If the cut leaves only the exception class, the result says the
server's message only repeated the statement. That is deliberate:
reaching this tool at all requires **Allow direct query execution**, and a
caller who has it can read the same data with a `SELECT`. The full text is
written to the server log. `begin`, `commit` and `rollback` take no arguments.
`commit` and `rollback` return `{ok: true}`; `begin` returns `{ok: true,
nodeId}`, where `nodeId` names this node (it is left out when the engine gave
the node no id). Send the sequence's `execute`, `commit` and `rollback` calls
to that node: a call sent to no node in particular can reach another node of
the pipeline that also has an `execute` tool. These four write-capable operations fail when
**Allow direct query execution** is off. Invalid tool input raises an error,
and so does the `session_id` argument of earlier versions: it is refused
rather than ignored.

The node keeps no connection pool. Each pipe has its own connection, opened by
its first call that needs the database and closed when the pipe ends — closed
by the client, cancelled, failed, or reaped after 60 seconds with no call,
whether or not its client is still connected (a call still running is not
reaped, and each call starts the 60 seconds again). The native
driver's own close does nothing, so the node disconnects the driver's socket
whenever a connection closes; a pipe that has ended leaves no socket open. A
tool call that names no pipe runs on a connection of its own, closed after
the call; `begin`, `commit` and `rollback` without an open pipe are refused,
as on the transactional databases.

ClickHouse has no transactions. `begin` opens none: every statement is
executed when it is sent, and other connections see its effect without
waiting for a `commit`; `commit` and `rollback` only end what `begin` started,
so `rollback` discards nothing, and neither does closing the pipe, though
`rollback` answers `{ok: true}`. As on every database, a commit the node
refuses (the connection lost, for example) carries the
`TRANSACTION_NOT_COMMITTED` code only when nothing was written or committed
since the pipe's last `begin`; otherwise it carries none: what ran is in the
database, so check it before repeating the work. Savepoints
do not exist either: `SAVEPOINT` is a syntax error, and
`rollback to savepoint <name>` fails with `unknown savepoint`. To undo a
write, run a statement that reverses it. A failed statement leaves the pipe
open for the next one. Its error text is byte-identical after `begin` and
without it and carries no advice, so this policy is stated in the `execute`
tool description instead.

Between `begin` and `commit` or `rollback`, a generated query is refused, as on
the transactional databases: `get_data`, `get_sql` and the `questions` lane
answer that a generated query cannot run inside a transaction, before the LLM
is asked and before anything reaches the database. Send the statements of the
sequence with `execute`, or end it with `commit` or `rollback` first.

### Error codes

The refusals in the table below carry a stable `code` beside their message;
the message itself is unchanged. `execute`, `begin`, `commit` and `rollback`
raise it on the error the client receives, as they do
`TRANSACTION_NOT_COMMITTED`. `get_data` and `get_sql` raise
`GENERATED_QUERY_IN_TRANSACTION` and answer the other codes in a `code` field
next to `error`. The `questions` lane writes `{"error": ..., "code": ...}` to
its `answers` lane (the `text` lane carries the message alone), or raises the
error when neither lane is wired. Every other error carries no code: a failure
the database reports (`SQL execution failed: ...`, a failed `commit`), a
failure of the LLM, and the node's other refusals, such as a malformed call,
`begin` while a transaction is open, or a transaction call outside an open
pipe. A missing code says only that the error is none of those in the table.
Only `TRANSACTION_NOT_COMMITTED` means nothing was committed: a `commit`
refused with any other code, or none, has an unknown outcome.

| Code | Sent by | When |
| --- | --- | --- |
| `EXECUTE_DISABLED` | `execute`, `begin`, `commit`, `rollback` | **Allow direct query execution** is off. |
| `INVALID_STATEMENT` | `execute` | The node's statement check refuses the statement before sending it, for example a `$n` past the end of `params`, or a `RELEASE` or `ROLLBACK TO` naming a savepoint the pipe does not hold (on PostgreSQL, once an earlier statement aborted the transaction, the refusal is the uncoded abort message instead). |
| `ROW_LIMIT_EXCEEDED` | `execute` | The result has more rows than the row cap (25,000 by default). |
| `GENERATED_QUERY_IN_TRANSACTION` | `get_data`, `get_sql`, `questions` | A transaction is open on the pipe. |
| `UNSAFE_SQL` | `get_data`, `get_sql`, `questions` | The generated query fails the SELECT-only check. |
| `QUERY_VALIDATION_FAILED` | `get_data`, `get_sql`, `questions` | The database refused the plan (EXPLAIN) of every generated attempt. |
| `QUERY_EXECUTION_FAILED` | `get_data`, `questions` | The generated query failed when it ran; the cause is in the server log. |
| `TRANSACTION_NOT_COMMITTED` | `commit`, or any call after the transaction was lost | Nothing of the pipe's transaction was committed (see above). |

## Configuration

Start with the default connection values, then set the database endpoint and
target table. Most question-answering setups need the host, credentials,
database, and a useful database description; the generated schema below is the
complete field reference.

### Database description

This text is added to every LLM SQL-generation request alongside the reflected
schema. Describe the data's purpose, meanings, and conventions when names
alone are ambiguous—for example, explain whether `amount` is a gross or net
value. Change it when queries choose the wrong interpretation; it does not
replace the actual table and column information collected at startup.

### Sign in with

**Sign in with** chooses where the host and login come from. With **these
settings** (the default, and what a pipeline that names no mode gets) the node
logs in with its own host, user, password and TLS, as it always has; an empty
password is a valid login for a ClickHouse user that has none. With **a
ClickHouse connection**, chosen in **Settings > Agent Connections**, it uses
the connection instead: the server's host and port, the user (empty is
`default`), an optional password, and whether to use TLS. The node fetches the
connection once when it starts and sends the login only to that server. Its own
host, user and TLS are not used then, and its own password must be left empty:
one set beside the connection is refused rather than either one silently
winning. The database, table and every other setting stay the node's in both
modes. The save-time check does not probe a node on a connection; its start
does.

The connection's host is a host name or address, not a URL: the node speaks
ClickHouse's native protocol (port 9000, or 9440 with TLS), not its HTTP
interface, so an `http://` or `https://` address there is refused. The login
travels encrypted only with TLS on, on the node's own settings and on a
connection alike.

### ClickHouse host and TLS

With TLS off, a host without an explicit port uses ClickHouse's native default
of 9000. Turn TLS on for a TLS endpoint: the node adds `secure=true` to the
native DSN and supplies port 9440 if no port is present. Keep TLS off for a
plaintext local server. User, password, and database are URL-encoded when the
connection string is built, so reserved characters in those values are safe.
With TLS on and `RR_OUTBOUND_CA_FILE` set on the engine, the node trusts that
file's CA beside the machine's own roots; without it, the driver's default
roots stand.

### Target database and table

The database selects the connection's database; the table identifies the
target table whose schema is also cached at startup. Set both to the exact
objects the LLM should use. The node reflects the full database for LLM context,
but it warns if this particular target table does not exist. Since the declared
lanes do not accept data for insertion, create and populate ClickHouse tables
outside this node.

### Max validation attempts

The default of five gives the LLM several chances to repair a query rejected by
`EXPLAIN`. Lower it when fast failure matters more than recovery; raise it for
complex schemas that need another correction cycle. The runtime clamps this
setting to 1–20. After the final rejected attempt it returns the last generated
result, so `EXPLAIN` retries improve generated SQL but do not guarantee that a
subsequent execution will succeed.

### Allow direct query execution

Leave this off by default. When on, the `execute`, `begin`, `commit`, and
`rollback` tools can bypass LLM translation and the generated-query safety
check, and each raw statement is applied when it runs: ClickHouse holds no
transaction for it to commit or roll back. Enable it only for trusted callers
that need writes or dialect-specific SQL; use `get_data` for ordinary
read-only retrieval.

## Limitations

This node declares the `noremote` capability, so it cannot run in a remote
execution environment. It requires network reachability to the ClickHouse
server from the environment where the pipeline runs.

## Notes

### Generated-query safety

For LLM-generated SQL, the node only accepts `SELECT`, optionally preceded by
`EXPLAIN`. It masks literals and comments, and rejects multi-statement input
and CTEs plus a `SELECT` with `INTO` or a row lock. ClickHouse then parses each
candidate itself (`EXPLAIN AST`, which runs nothing), and the node rejects one
whose tree has a `SETTINGS` clause anywhere (a subquery included), `INTO
OUTFILE`, `FORMAT`, `PARALLEL WITH` or `EXPLAIN` options (`EXPLAIN PLAN
header = 1`). It validates each safe candidate with
`EXPLAIN` and feeds database errors and these refusals to the LLM for the next
attempt.

The `EXPLAIN` and the query are sent with the settings `readonly=1` and
`max_execution_time=60`: ClickHouse refuses writes, DDL, setting changes inside
the query and table functions such as `url()` and `file()`, and stops a query
that runs longer. ClickHouse refuses a query that carries a setting the user
may not change, so the node reads the user's settings before each query, which
also picks up a profile changed while the node runs, and sends only what the
user may change. A profile with `readonly=1` or `readonly=2` already refuses
writes, and the node does not send `readonly`. It keeps the time limit within the
setting's `MIN`/`MAX` constraint, and keeps a stricter `max_execution_time` from
the profile. `readonly=1` locks every setting, so the profile's own
`max_execution_time` applies unless a `CHANGEABLE_IN_READONLY` constraint lets
the user change it. When a query would run with no limit or a longer one than
the node's (the user may not change it, or a `MIN` constraint is higher), the
node writes a warning to the log that says what to change in the profile.

A user who may change `max_execution_time` (a `readonly=2` profile, or a
`CHANGEABLE_IN_READONLY` constraint) could also lift the limit from a
`SETTINGS` clause in the query. The node rejects that clause after ClickHouse's
own parse of the query; to have the server refuse the change too, constrain the
setting in the profile, for example `max_execution_time MIN 1 MAX 60`.
ClickHouse applies the five settings that rewrite a query (`select`, `filter`,
`order`, `sort`, `page`) before it prints the tree, so a `SETTINGS` clause of
only these passes; they cannot change the time limit. With `readonly=2` the node cannot send
`readonly=1`, so table functions such as `url()` and `file()` run when the user
holds the grants for them: do not grant them to this user. The shape check is a
first pass, not the guarantee; connect as a user with `SELECT` on the tables it
should answer from.

### ClickHouse schema details

The ClickHouse driver reports no foreign keys, so reflected schema output has
columns and best-effort primary keys but no foreign-key relationships.

## Upstream docs

- [ClickHouse documentation](https://clickhouse.com/docs/)


<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `clickhouse.authMode` | `string` | **Sign in with**<br/>Where the ClickHouse host, user, password and TLS come from: the settings below, or a ClickHouse connection (Settings > Agent Connections). On a connection the node's own password must be left empty, and its host, user and TLS are not used; the database name and the other settings are still the node's. | `"settings"` |
| `clickhouse.allow_execute` | `boolean` | **Allow direct query execution**<br/>Permit the execute, begin, commit, and rollback tool functions to run raw SQL without LLM translation or safety checks. Leave OFF unless a trusted application explicitly needs to issue SQL directly. | `false` |
| `clickhouse.database` | `string` | **Database name**<br/>Name of database | `"default"` |
| `clickhouse.db_description` | `string` | **Database description**<br/>What is this database used for? Describe its content and purpose, this helps the LLM generate more accurate queries. | `""` |
| `clickhouse.host` | `string` | **ClickHouse host**<br/>Host name or IP address of the ClickHouse server, optionally including a native-protocol port (e.g. localhost:9440). Defaults to port 9000 when none is given. | `"localhost"` |
| `clickhouse.max_attempts` | `integer` | **Max validation attempts**<br/>Maximum number of times to re-ask the LLM if EXPLAIN rejects the generated SQL | `5` |
| `clickhouse.password` | `string` | **Password**<br/>Password to connect to the ClickHouse server. Leave it empty when signing in with a ClickHouse connection. |  |
| `clickhouse.profile` | `string` |  | `"default"` |
| `clickhouse.table` | `string` | **Table name**<br/>Name of table | `"table"` |
| `clickhouse.tls` | `boolean` | **Use TLS**<br/>Connect over TLS. Required for managed services such as ClickHouse Cloud (native TLS port 9440 is assumed when the host has no explicit port). Leave OFF for a plaintext local server on port 9000. ClickHouse-specific, MySQL/PostgreSQL nodes do not expose this. | `false` |
| `clickhouse.user` | `string` | **User**<br/>User to connect to the ClickHouse server | `"default"` |

## Dependencies

- `clickhouse-sqlalchemy` `==0.3.2`
- `clickhouse-driver` `==0.2.9`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/db_clickhouse)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
