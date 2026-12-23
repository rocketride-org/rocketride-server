# db_mysql

A RocketRide database node for asking natural-language questions of MySQL and
inserting structured answers into a MySQL table. Choose it when your pipeline
needs both MySQL query tools and an `answers`-lane destination for rows.

## About MySQL

MySQL is the database product this node connects to. This implementation uses
SQLAlchemy with the PyMySQL driver to connect and reflect MySQL table schemas.
The same implementation also ships as a MariaDB entry (`services.mariadb.json`,
protocol `rocketride.db_mariadb://`; see Notes), so it is a node of its own, not separate
code.

## What it does

On the `questions` lane, the node gives a connected LLM its cached schema
snapshot (the start-up reflection until `refresh_schema` replaces it) and
optional database description, validates generated `SELECT` queries with
`EXPLAIN`, and emits results as a table, text, or answer. On the `answers`
lane, it inserts structured rows into the configured table, creating that table
from the first incoming data shape when necessary. It is also an agent tool
node, making it a better fit than a pipeline-only SQL destination when an agent
must decide what to retrieve or needs gated raw SQL.

## Connections

| Connection | Required | Description |
| --- | --- | --- |
| `llm` | no | LLM used to craft SQL queries from questions; not needed for execute (raw SQL) |

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `answers` | — | Insert structured answer data into the configured table. |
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
| `begin` | Open a transaction on the pipe's connection; needs an open pipe. |
| `commit` | Commit the pipe's transaction. |
| `rollback` | Roll back the pipe's transaction. |
| `dialect` | Return `{ "dialect": "mysql" }`. |

`get_data` and `get_sql` require a non-empty `question`; `get_data` accepts an
optional `limit`, defaulting to 250 and clamped to 1–25,000. `get_schema`
accepts an optional `table`; an unknown table returns an `error` field, while
omitting it returns all reflected tables. `get_schema` serves the snapshot the
node currently holds — the reflection taken at start-up, replaced by each
`refresh_schema` call — so DDL run since the last reflection is invisible to
it until the next one. `refresh_schema` takes no arguments, re-reflects the
database, replaces that database-wide cache, and returns the `get_schema`
shape plus a `refreshed_at` UTC timestamp. It also rebuilds the configured
table's cached column map from the same walk, which is how the next
`answers`-lane insert picks up added or dropped columns instead of continuing
against the start-up shape; no second reflection is needed. A configured table
the walk did not find leaves that map empty, and the next insert reflects the
table itself if it has come back. If the database refuses the reflection — a revoked grant, a lock
timeout, a table dropped mid-walk — the call fails with `Schema refresh
failed:` followed by the database's own message (for a table that disappeared
mid-walk, the name of that table) and leaves both cached schemas exactly as
they were. `get_data` returns
`{valid, rows, sql, row_limit}` on success; a non-database question returns
`{valid: false, answer}`, and a query execution failure returns
`{valid: false, error, sql, rows: []}`.

`execute` requires non-empty `sql` and optionally accepts positional values
for `$1`, `$2`, and so on, and a `row_mode`:
`object` (default) keys rows by column name, while `array` returns positional
arrays that preserve column order and keep duplicate column names — the shape
ORM drivers such as Drizzle require. It returns `{rows, affected_rows}`. A
failed statement raises `SQL execution failed:` followed by the database's own
primary message, identically inside a transaction and outside one. What is removed
is the tail: SQLAlchemy's `[SQL: ...]` / `[parameters: ...]` echo. The primary
sentence itself is passed through as MySQL wrote it: a `SIGNAL`'s text comes
back whole, a constraint error names the value that collided, and a syntax
error (1064) quotes the rest of the statement from where the parser stopped,
up to 80 characters (`near '...' at line N`), so a value bound after that point
can appear in it (the driver interpolates bound values client-side; see
#2732). That is deliberate: reaching this tool at all requires **Allow direct
query execution**, and a caller who has it can read the same data with a
`SELECT`. The full text is written to the server log. For ClickHouse, use the
`db_clickhouse` node: pointed at ClickHouse's MySQL interface, this node
returns ClickHouse's error text as is, which can repeat the statement and its
bound values. `begin`, `commit` and `rollback` take no arguments. `commit` and
`rollback` return `{ok: true}`; `begin` returns `{ok: true, nodeId}`, where
`nodeId` names this node, the one holding the transaction (it is left out when
the engine gave the node no id). Send the transaction's `execute`, `commit`
and `rollback` calls to that node: a call sent to no node in particular can
reach another node of the pipeline that also has an `execute` tool and run
there, outside the transaction. These four write-capable operations fail when **Allow direct
query execution** is off. Invalid tool input raises an error, and so does the
`session_id` argument of earlier versions: it is refused rather than ignored,
because ignoring it would commit a statement its caller believed was inside a
transaction.

On MySQL, a statement sent with parameters needs the session's character set
and `sql_mode`, which the node reads on the connection. What it read is kept
while only `SELECT`, `INSERT`, `UPDATE`, `DELETE`, `REPLACE`, `WITH` and
`SHOW` statements run, so inside a transaction opened with `begin` a
statement, with parameters or without, sees `ROW_COUNT()` and the warnings of
the statement before it. Any other statement (a `SET`, a `USE`, a `CALL`, one
that fails) makes the node read the session again before the next statement
with parameters, and that one statement sees the read instead. The first
statement with parameters on a connection also reads the session first,
since nothing is kept yet: after `begin` and an `UPDATE` sent without
parameters, a statement with parameters sees the read's `ROW_COUNT()`, not
the `UPDATE`'s. Outside a transaction each statement is committed on its
own, so no statement sees the previous call's `ROW_COUNT()`. The
affected-row count the node returns for a statement is always that
statement's own.

What is kept is tied to the server's connection id, so it assumes a direct
connection, or one a proxy pins to a single server session for its whole
life. Behind a proxy that multiplexes statements onto different server
sessions (ProxySQL, RDS Proxy), the connection id can stay the same while
the session behind it changes.

The node keeps no connection pool. Each pipe has its own connection: opened by
the pipe's first call that needs the database, closed when the pipe ends —
closed by the client, cancelled, failed, or reaped after 60 seconds with no
call, whether or not its client is still connected (a call still running is
not reaped, and each call starts the 60 seconds again), so keep a
transaction's calls together. A transaction is plain tool calls on one open pipe:
open a pipe, send `begin`, `execute` as often as needed, then `commit` or
`rollback`, and close the pipe; any number of such cycles may run on one pipe.
A pipe that ends with a transaction open has it rolled back: closing the
connection ends it, and InnoDB rolls back the transaction of a session that
goes away. A rollback, however it comes, undoes only what MySQL itself can
roll back, though `rollback` still answers `{ok: true}`: not work a statement
commits by itself (DDL, which also commits the transaction's work before it),
and not writes to a table whose engine has no transactions, such as MyISAM.
Check such writes in the database before repeating them. A commit the node refuses
(the transaction lost with its connection, for example) carries the
`TRANSACTION_NOT_COMMITTED` code only when nothing was written or committed
since the pipe's last `begin` (a savepoint statement aside); otherwise it
carries none, whatever the SQL: check what is in the database before
repeating the work. A tool call that names no pipe runs as
one committed unit on a connection of its own; `begin`, `commit` and
`rollback` without an open pipe are refused,
because the transaction would end with the call. While a transaction is open
on a pipe, the insert lanes run inside it on that pipe and see its uncommitted
writes: an insert batch runs in a savepoint released when the whole batch
succeeds and rolled back to when it fails. A generated query is refused while a
transaction is open: `get_data`, `get_sql` and the `questions` lane answer that
a generated query cannot run inside a transaction, before the LLM is asked and
before anything reaches the database. MySQL cannot make a transaction that has
begun read-only, and a transaction's statements are already written, so send
them with `execute`, or `commit` or `rollback` first; after that, generated
queries run as usual, in a read-only session of their own.

A failed statement does **not** roll the transaction back. It stays open and
MySQL leaves it usable, so a later `commit` persists the work that preceded
the error — recovery is the client's responsibility. Issue `rollback` to
discard it, or `rollback to savepoint <name>` to undo only the failed portion
and continue; the pipe's end is the backstop for a transaction that is
abandoned instead. That holds for an error of the statement alone. A deadlock
is the exception: InnoDB rolls back the whole transaction of the session it
chooses as the victim, the writes before the failed statement included, so a
later `commit` has nothing of them to persist. After a deadlock error, send
`rollback` and run the transaction again from `begin`. An `execute` whose
result exceeds the row cap (25,000 rows by default) fails after MySQL has run
the statement, so a later `commit` persists what that statement wrote as well;
to discard it, send `rollback` before the commit, or
`rollback to savepoint <name>` for a savepoint taken before it. (Postgres
differs: a statement it refuses aborts the whole transaction, so the node
refuses the later commit rather than letting it degrade to a silent
rollback.)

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

Choose a connection for the node (see Authentication), then set the database
and target table. The generated schema below is the complete field reference;
describe the data well and leave direct execution disabled unless a trusted
caller truly needs it.

### Database description

This text is added to every LLM SQL-generation request alongside the reflected
schema. Describe the data's purpose, meanings, and conventions when names
alone are ambiguous—for example, explain whether `amount` is a gross or net
value. Change it when queries choose the wrong interpretation; it does not
replace the actual table and column information collected at startup.

### Connection and target table

Set the database and table. Where the server is and who logs in belong to the
node's connection, which must allow the database; the database is the node's
scope, so it is configuration, never a per-call parameter. The node reflects
the complete database for query context at startup, then separately checks the
target table: if it is absent, it warns and waits to create it from the first
incoming `answers` data.

### Max validation attempts

The default of five gives the LLM several chances to repair a query rejected by
`EXPLAIN`. Lower it when fast failure matters more than recovery; raise it for
complex schemas that need another correction cycle. The configuration field
allows 1–20, while the runtime accepts any positive configured number and
falls back to five for an invalid value. After the final rejected attempt it
returns the last generated result, so retries improve generated SQL but do not
guarantee that a subsequent execution will succeed.

### Allow direct query execution

Leave this off by default. When on, the `execute`, `begin`, `commit`, and
`rollback` tools can bypass LLM translation and the generated-query safety
check. A raw call outside a transaction is a unit of its own that commits on
success; send `begin`, the `execute` calls and `commit` on one open pipe when
several statements must share a transaction. Enable it only for trusted callers that need writes
or dialect-specific SQL; use `get_data` for ordinary read-only retrieval.

## Authentication

The node has no host, user or password field. Its service declares a `mysql`
credential (`db_mariadb` a `mariadb` one), so the password lives in an
**Agent Connections** connection of that type, kept encrypted in the server's
keyring: add one in Settings → Agent Connections with the server's host, user
and password and the databases it may open (the port, 3306 unless you change
it, the read-only login and the TLS settings are under More options), then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node fetches the connection when
the pipeline starts and logs in to the server with its user and password, and
its TLS settings and certificates.

The connection must allow the node's database, and the server checks it when
the pipeline starts. Leave the node's database empty to use the one its
connection allows.

When the connection allows only some databases, the node also reads every
statement it is about to send (a generated query, or one sent with `execute`)
for the databases it names: a qualified table (`payroll.salaries`), a
three-part column, a qualified routine or sequence, `USE`, a `DATABASE` or
`SCHEMA` statement and `SHOW ... FROM`. A statement naming one the connection
does not allow (`information_schema` and `mysql` included) is refused before it
is sent, with `<connection> (<whose>) does not allow <database>`. Quotes,
backticks, comments and the executed comments (`/*! ... */`) are read as the
server reads them, with and without `NO_BACKSLASH_ESCAPES` and `ANSI_QUOTES`;
a statement the node cannot read that way (an unclosed string, `PREPARE` or
`EXECUTE`, a name of four parts) is refused while the connection is limited.
This check reads only what the node already holds: it asks nothing of the
server or the database. It is a check the node makes, not a wall: nodes are
trusted to make it, and the database user's own grants remain the real
boundary. Give the connection's users privileges on the databases the node may
reach and no others.

Reads use the connection's read-only user when it has one and its main user
otherwise; writes use the main user and need **May write**, which a new
connection has on. With May write on and a read-only user given, the node's
generated queries run as the read-only user, and its inserts and `execute`
statements as the main user. With May write off the node refuses to insert
rows, and `execute` refuses anything but one `SELECT`, before anything is sent.

A pipeline started while the node names no connection is refused with
`TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one"), and so is one
whose connection does not allow the node's database.

## Limitations

This node declares the `noremote` capability, so it cannot run in a remote
execution environment. The engine needs network reachability to the MySQL
server the connection names.

## Notes

### Generated-query safety

For LLM-generated SQL, the node only accepts `SELECT`, optionally preceded by
`EXPLAIN`, and rejects a `SELECT` with `INTO` (`INTO OUTFILE` and
`INTO DUMPFILE` included) or a row lock. It masks literals and comments before
checking, under MySQL rules (backslash escapes, `#` and `-- ` comments) as well
as PostgreSQL's, rejects comments MySQL runs (`/*! */`, `/*M! */`) and optimizer
hints (`/*+ */`), and rejects multi-statement input and CTEs.
It validates each safe candidate with `EXPLAIN` and feeds database errors to the
LLM for the next attempt. If the LLM decides a question is not a database query, its text
answer is emitted instead of executing SQL.

The `EXPLAIN` and the query run in a read-only session
(`SET SESSION TRANSACTION READ ONLY`), which refuses writes and DDL, with
`max_execution_time` (`max_statement_time` on MariaDB) set to 60 seconds; both
get back the values the session had before, not the server defaults, before the
pipe's next statement runs on the connection. The shape check is a first pass, not
the guarantee, and a read-only session does not stop `LOAD_FILE()` or
`SELECT ... INTO OUTFILE`, because a file is not a table: connect as a user that
has `SELECT` on the tables it should answer from and no `FILE` privilege.

### Inserting answers

Incoming JSON rows are matched to the target schema case-insensitively; unknown
incoming keys are ignored. A schema column a row does not carry becomes `NULL`,
unless the database fills it in itself: an `AUTO_INCREMENT` primary key or a
column with a `DEFAULT` is left out of the statement so the server supplies
the value rather than receiving an explicit `NULL`, which would override the
default. A `null` supplied for any column the database fills in itself -- a
generated primary key, a `DEFAULT` -- counts as not carried, because on this
lane the sender is an upstream node that may emit every schema key with `null`
for the ones it has no value for, while a `null` on a column with nothing
behind it is inserted as `NULL` as given. A primary key MySQL is not known to
generate (a composite key, a text key with no default) that a row omits is left
out of the statement as well, and MySQL decides what to do with it. Lists and
dictionaries are serialized as JSON strings and booleans as `0` or `1`. For a
new table, the node adds an auto-increment `id` primary key and infers integer,
float, datetime, or text columns; short text becomes `VARCHAR(255)` and longer
text becomes `TEXT`.

Why the node does not refuse such a row: whether the database generates a key
is read from reflected metadata, which does not describe triggers. A `CHAR(36)`
primary key filled by a `BEFORE INSERT` trigger -- the usual UUID idiom before
MySQL 8.0.13 -- looks exactly like a text key with no default, so refusing the
row meant the trigger never ran. Leaving the column out of the statement is
what lets it run. Binding `NULL` is not the alternative: a `BEFORE INSERT`
trigger fires before the not-null check and would fill a bound `NULL`, but an
explicit `NULL` overrides a column default, and where no trigger exists it is a
not-null violation -- omitting the column is the one shape that works for a
default, a trigger and a generated key alike. Where nothing fills the key in,
MySQL refuses the row itself (`Field '<name>' doesn't have a default value`, or
a not-null error) in strict mode -- `STRICT_TRANS_TABLES`, the default since
MySQL 5.7 -- and the batch is rolled back, as far as MySQL can roll it back
(above). Under a non-strict
`sql_mode` MySQL stores the implicit default instead, so an omitted `CHAR` key
lands as an empty string and the next such row collides with a duplicate-key
error. SQLAlchemy emits a Python `SAWarning` (once per column per process under
the default filter) for a statement that leaves a primary key unbound; that is
expected here.

A failed insert raises `Insert into "<table>" failed:` followed by MySQL's own
primary message, with SQLAlchemy's statement and parameter echo stripped the
same way `execute` strips it. The `answers` lane logs that error rather than
returning it, so the server log is where a batch that did not land is
explained.

### Connection checks and transactions

Saving configuration checks it against the schema and opens no connection: the
node's connection is the keyring's, which a save does not open, and it is
tested from the Agent Connections screens. At run time there is no connection
pool: each pipe opens one connection when it first needs the database and
closes it when it ends, which rolls back a transaction still open on it. The
schema is reflected at start-up on a connection opened for that alone and
closed after it.

### MariaDB

`services.mariadb.json` registers the same node as MariaDB (`rocketride.db_mariadb://`);
its tools carry the same bare names and its fields are MySQL's. It takes a
`mariadb` connection instead of a `mysql` one, and SQLAlchemy uses its
`mariadb` dialect (`mariadb+pymysql`) and the MariaDB names of the session
variables (`max_statement_time` for the generated-query time limit). The
`dialect` tool answers `mysql` on both entries, since the SQL is MySQL's.
Everything above holds for it.

## Upstream docs

- [MySQL documentation](https://dev.mysql.com/doc/)
- [MariaDB documentation](https://mariadb.com/kb/en/documentation/)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### MySQL (`services.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `db_description` | `string` | **Database description**<br/>What is this database used for? Describe its content and purpose, this helps the LLM generate more accurate queries. | `""` |
| `database` | `string` | **Database name**<br/>Name of database. The node's connection must allow it. Leave it empty to use the one database the connection allows. |  |
| `table` | `string` | **Table name**<br/>Name of table | `"table"` |
| `max_attempts` | `integer` | **Max validation attempts**<br/>Maximum number of times to re-ask the LLM if EXPLAIN rejects the generated SQL | `5` |
| `allow_execute` | `boolean` | **Allow direct query execution**<br/>Permit the execute, begin, commit, and rollback tool functions to run raw SQL without LLM translation or safety checks. Leave OFF unless a trusted application explicitly needs to issue SQL directly. | `false` |

### MariaDB (`services.mariadb.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `db_description` | `string` | **Database description**<br/>What is this database used for? Describe its content and purpose, this helps the LLM generate more accurate queries. | `""` |
| `database` | `string` | **Database name**<br/>Name of database. The node's connection must allow it. Leave it empty to use the one database the connection allows. |  |
| `table` | `string` | **Table name**<br/>Name of table | `"table"` |
| `max_attempts` | `integer` | **Max validation attempts**<br/>Maximum number of times to re-ask the LLM if EXPLAIN rejects the generated SQL | `5` |
| `allow_execute` | `boolean` | **Allow direct query execution**<br/>Permit the execute, begin, commit, and rollback tool functions to run raw SQL without LLM translation or safety checks. Leave OFF unless a trusted application explicitly needs to issue SQL directly. | `false` |

## Dependencies

- `pymysql` `>=1.2.0`
- `cryptography`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/db_mysql)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
