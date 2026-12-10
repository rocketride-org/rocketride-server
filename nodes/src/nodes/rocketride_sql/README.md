# rocketride_sql

A RocketRide database node for asking natural-language questions of, and writing
structured pipeline data to, a RocketRide-managed relational database: your
organization's, a team's, or your own, as its Database setting says. Pick it
instead of a connection-configured PostgreSQL node when the data belongs in a
managed RocketRide database.

## What it does

On the questions lane, the node asks its connected LLM to produce a SQL query,
validates a safe query with EXPLAIN, and returns the result as a table, text, or
answer. On the answers lane, it inserts structured rows into the configured
table. Every statement goes through the node's database door (`self.database`):
the node names only the scope it is configured with, and the server picks the
database, holds the connection and runs the statement, so no connection string
reaches the task. Use it for relational queries and writes against the managed
database; rocketride_vector is the sibling for document embeddings and
rocketride_graph is the sibling for Cypher graph queries.

## Connections

| Connection | Required | Description |
| --- | --- | --- |
| llm | no | Produces SQL from a natural-language question. Not needed for execute (raw SQL). |

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| answers | — | Inserts structured pipeline rows into the configured table. |
| questions | table | Returns an executed query result as a Markdown table. |
| questions | text | Returns the query result as text. |
| questions | answers | Returns the query result on the answers lane. |

## As a tool

The inherited database functions are registered under the bare names below; this
node defines no configurable server-name prefix. Input must be a JSON object
unless a function explicitly permits an empty object.

| Function | Description |
| --- | --- |
| get_data | Converts a required natural-language question into safe SQL, executes it, and returns rows. |
| get_schema | Returns the tables, columns, primary keys, and foreign keys, and the scope as database; table is optional. |
| refresh_schema | Re-reads the schema from the database and returns it with a refreshed_at timestamp. |
| get_sql | Converts a required question into SQL without executing it. |
| execute | Runs required raw SQL, with optional positional params; inside the pipe's transaction when one is open. |
| begin | Opens a raw-SQL transaction on the pipe's connection; needs an open pipe. |
| commit | Commits the pipe's transaction. |
| rollback | Rolls back the pipe's transaction. |
| dialect | Returns {"dialect": "postgres"}, or {"dialect": "sqlite"} on a self-hosted server without a database broker; it asks the server, so it can be refused. |

get_data returns {valid, rows, sql, row_limit} for a successful query. A
generation or execution problem returns valid: false with error, SQL, or an LLM
answer as applicable. It defaults to 250 rows; a supplied limit is clamped to
the shared maximum. get_schema reports an unknown requested table as an error
value rather than throwing. It serves the schema from the RocketRide server's
cache, which the server keeps for 60 seconds per database and drops on a
refresh_schema call or an execute statement that starts with CREATE, ALTER or
DROP; a change made any other way can take up to a minute to show, and
refresh_schema sees it at once. refresh_schema takes no arguments and returns
the schema read again from the database, in the same {database, tables} shape
get_schema returns, plus a refreshed_at UTC ISO-8601 timestamp recording when
that read completed. If the database refuses the read, the call fails with
Schema refresh failed: followed by the database's own message. The answers
lane does not use this cache: each insert batch reads the configured table's
columns from the database's catalog, inside the pipe's transaction when one is
open, so a column added or dropped since is picked up by the next batch.

In what get_schema and refresh_schema return, database is the scope word the
node reaches (@org, @team, @me or @<team name>), not the name of a database.
The node names only a scope; the server picks the database for each run and
never tells the node its name, so there is no name for these tools to report.

dialect also reaches the server: it opens the node's database door, so it
answers only when the run may reach the scope, and fails with the server's
sentence otherwise (a team name that does not exist, a team the caller is not
in). It names the database actually reached: postgres on RocketRide Cloud or
a server with a database broker, sqlite on a self-hosted server without one.

get_sql returns {sql, valid: true} only for safe generated SQL; unsafe SQL
returns {error, sql, valid: false}. execute, begin, commit, and rollback raise
for invalid input (the session_id argument of earlier versions included: it is
refused rather than ignored), for begin, commit or rollback without an open
pipe or a commit with no transaction open, or when direct execution is
disabled. A successful raw execution returns {rows, affected_rows}; commit
and rollback return {ok: true}, and begin returns {ok: true, nodeId}, where
nodeId names this node, the one holding the transaction (it is left out when
the engine gave the node no id). Send the transaction's execute, commit and
rollback calls to that node: a call sent to no node in particular can reach
another node of the pipeline that also has an execute tool and run there,
outside the transaction. A failed
execute raises "SQL execution failed:" followed by the database's own primary
message, identically inside a transaction and outside one. What is removed is the
tail: SQLAlchemy's [SQL: ...] / [parameters: ...] echo, PostgreSQL's LINE n:
quotation of the statement, and its DETAIL, HINT and CONTEXT blocks. The
primary sentence itself is passed through as PostgreSQL wrote it, so it can
name a value the statement carried or touched — including one an
INSERT ... SELECT or a CAST read from another table. That is deliberate:
reaching this tool at all requires direct execution to be enabled, and a
caller who has it can read the same data with a SELECT. The full text stays
in the server log.

The node holds no connection at all: the RocketRide server runs every
statement on a connection of the pipe's own, which the server holds (PgBouncer
pools in front of the cloud database). Outside a transaction two statements
may run on different server connections, so a plain SET, a temporary table or
a session advisory lock does not carry from one call to the next; SET LOCAL
inside a transaction does. An open transaction holds one server connection for
its whole life. Each pipe's connection is opened by the pipe's first call that
needs the database, and closed when the pipe ends — closed by the
client, cancelled, failed, or reaped after 60 seconds with no call, whether or
not its client is still connected (a call still running is not reaped, and
each call starts the 60 seconds again), so keep a transaction's calls
together. A transaction is plain tool calls on one open pipe: open a pipe,
send begin, execute as often as needed, then commit or rollback, and close the
pipe; any number of such cycles may run on one pipe. begin takes the
transaction's mode: `isolation` (`read committed`, the default; `repeatable
read`; `serializable`; `read uncommitted` runs as read committed),
`readOnly` and `deferrable` (a serializable read-only transaction that waits
for a snapshot that can never fail), each optional; `SET TRANSACTION
ISOLATION LEVEL ...` (or `READ ONLY`, `DEFERRABLE`) sent with execute as the
transaction's first statement, and `BEGIN ISOLATION LEVEL ...`, do the same.
After the first statement only `SET TRANSACTION READ ONLY` is taken; any
other mode is refused in PostgreSQL's words ("must be called before any
query") and the transaction stays as it was. A serializable or repeatable
read transaction may fail with SQLSTATE 40001 (could not serialize access),
answered with that code and PostgreSQL's own sentence: roll it back and run
it again. On SQLite every transaction is serializable, so any isolation is
taken; readOnly and deferrable are refused there. A pipe that ends with a
transaction open has it rolled back. A tool call that names no pipe runs as
one committed unit on a connection of its own. While a transaction is open on
a pipe, the insert lanes run inside it on that pipe and see its uncommitted
writes: an insert batch runs in a savepoint released when the whole batch
succeeds and rolled back to when it fails. A generated query is refused while a
transaction is open: get_data, get_sql and the questions lane answer that a
generated query cannot run inside a transaction, before the LLM is asked and
before anything reaches the database. Run the SQL directly with execute, or
commit or roll back first; after that, generated queries run as usual.

On RocketRide Cloud the pooler runs in transaction mode. Outside a transaction,
two statements of one pipe can run on different server connections, so session
state (a plain SET, a temporary table, a session advisory lock) does not carry
from one statement to the next; put such statements inside begin and commit.
The server also resets and clears the session at the start of each call and
transaction (see the limitations below), so nothing one call left reaches
another. The
hosted pooler should also run `server_reset_query_always = 1` with
`server_reset_query = DISCARD ALL`, as defence in depth.
An open transaction holds one of the database's few server connections for its
whole life: on RocketRide Cloud the pooler gives each database 3, and a
connection lands on one pooler instance, so 3 is what one caller can have
(the second instance does not add to it). So one request (one run's call
into the pipeline) may have at most 3 transactions open at once, across the
database and vector nodes, and a begin past that is answered busy, naming the
limit, with nothing begun. A transaction that finds the database's 3 taken
by other requests waits in the pooler (60 seconds on RocketRide Cloud) and is
then answered busy too, naming the same limit, with nothing begun (see the
limitations below). The server also
closes a pipe's connection after 600 seconds with no call, rolling back a
transaction left open.

A failed statement rolls nothing back and leaves the transaction open; the
error text is the same inside a transaction and outside one and carries no
recovery advice, so the policy is stated in the execute tool description
instead. Recovery is the client's: issue rollback to discard the transaction,
or rollback to savepoint <name> to undo only the failed portion and continue.
A statement PostgreSQL refuses aborts the whole transaction, so every later
statement in it fails until one of those runs, and a commit is refused rather
than allowed to degrade into a silent rollback. That refusal carries no
TRANSACTION_NOT_COMMITTED code: the failed statement was sent in the
transaction, and the code is sent only when nothing was. An execute whose result
exceeds the execution-row maximum (25,000 rows by default) is different: the
node refuses the result after PostgreSQL has run the statement, so the
transaction is not aborted, and a later commit keeps what that statement
wrote (an INSERT ... RETURNING, for example). To discard it, send rollback
before the commit, or rollback to savepoint <name> for a savepoint taken
before it. The pipe's end is the backstop for a transaction abandoned instead.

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
pipe. A statement the statement check refuses carries none on this node
either (the database nodes send `INVALID_STATEMENT` for it): the check runs in
the server's database door, which answers it as a refusal with its text and
no code, for example a `$n` past the end of `params`, or a `RELEASE` or
`ROLLBACK TO` naming a savepoint the pipe does not hold. A missing code says
only that the error is none of those in the table. Only
`TRANSACTION_NOT_COMMITTED` means nothing was committed: a `commit` refused
with any other code, or none, has an unknown outcome.

| Code | Sent by | When |
| --- | --- | --- |
| `EXECUTE_DISABLED` | `execute`, `begin`, `commit`, `rollback` | **Allow direct query execution** is off. |
| `ROW_LIMIT_EXCEEDED` | `execute` | The result has more rows than the row cap (25,000 by default). |
| `GENERATED_QUERY_IN_TRANSACTION` | `get_data`, `get_sql`, `questions` | A transaction is open on the pipe. |
| `UNSAFE_SQL` | `get_data`, `get_sql`, `questions` | The generated query fails the SELECT-only check. |
| `QUERY_VALIDATION_FAILED` | `get_data`, `get_sql`, `questions` | The database refused the plan (EXPLAIN) of every generated attempt. |
| `QUERY_EXECUTION_FAILED` | `get_data`, `questions` | The generated query failed when it ran; the cause is in the server log. |
| `TRANSACTION_NOT_COMMITTED` | `commit`, or any call after the transaction was lost | Nothing of the pipe's transaction was committed (see above). |

## Configuration

There is one built-in profile and no connection panel. The node names only a
scope (the Database setting below); the RocketRide server decides which
database that is for each run and runs every statement there, so no host,
user, password, database name or connection string ever reaches the pipeline.
Configure the table and the context supplied to the LLM; leave direct
execution disabled unless a trusted caller needs it.

### Table name and database description

Table name defaults to table and is the target used for structured answers-lane
inserts. Incoming keys are matched to columns case-insensitively, and a column
the row does not carry is inserted as NULL unless the database fills it in
itself: a generated primary key or a column with a DEFAULT is left out of the
statement so PostgreSQL supplies the value rather than receiving an explicit
NULL. A null supplied for any column the database fills in itself -- a
generated primary key, a DEFAULT -- counts as not carried, since the sender on
this lane is an upstream node that may emit every schema key with null for the
ones it has no value for; a null on a column with nothing behind it is inserted
as NULL as given. A primary key PostgreSQL is
not known to generate, and that a row omits, is left out of the statement too
rather than refused, and PostgreSQL decides.

The reason: whether the database generates a key is read from the database's
catalog, which does not describe triggers. A uuid or CHAR(36) primary key
populated by a BEFORE INSERT trigger reflects as a key with no default, so
refusing the row meant the trigger never ran; omitting the column is what lets
it run, and binding NULL is not the alternative: a BEFORE INSERT trigger fires
before the not-null check and would fill a bound NULL, but an explicit NULL
overrides a column default, and where no trigger exists it is a not-null
violation -- omitting the column is the one shape that works for a default, a
trigger and a generated key alike. Where nothing fills the key in, PostgreSQL
refuses the row and every row of the batch is rolled back; the failure is
raised as Insert into "<table>" failed: followed by the database's own primary
message, with the statement echo stripped. On the answers lane that error is
logged rather than returned to the caller, so check the server log when a batch
does not land.

Database description is empty by default and is included as context when the
node asks the LLM to write SQL. Change it when the database or table
has domain-specific meanings that a column name alone cannot convey; a concise
description helps the LLM choose relevant tables and predicates without
changing the actual schema.

### Max validation attempts

The node defaults to five LLM attempts when EXPLAIN rejects generated SQL.
Raise it when a complex, well-described schema produces repairable SQL errors;
lower it when fast failure matters more than another LLM round trip. It affects
only the natural-language path, not raw execute calls.

### Allow direct query execution

This setting is off by default. When enabled, the execute, begin, commit, and
rollback tools can run raw SQL without LLM translation or SQL safety checks.
Enable it only for a trusted application that needs write statements or
explicit transactions; otherwise keep it off so those tools fail rather than
executing input. It does not change the questions lane, which only ever runs
LLM-generated, safety-checked SELECT statements, in a read-only transaction
with a 60-second statement timeout.

Max execute rows caps what one execute call returns: 25,000 rows by default,
and at most 25,000. A result with more rows fails rather than being cut. Lower
it to keep a trusted caller's raw queries small. A pipeline saved with a larger
value is converted to 25,000, with a warning naming the old value.

### Database scope

Database picks whose RocketRide cloud database the node uses, by a scope word.
It defaults to @org. The word is resolved for whoever makes the request, not
for the pipeline: a pipeline another person runs reaches that person's scope
(their @me, their @team), and a run with no caller resolves it on the rung it
runs on. @org reaches the organization's database, as the default always did;
@team and @me reach the caller's team and the caller's own database, so data
that every caller must share belongs in @org or a named team.

- **@org** (the default): the database shared by everyone in the organization
  the run is in. Data from before this setting changed lives here.
- **@team**: your default team's database (the first team in your team order).
  On a team deployment run with no caller, that team's; an organization
  deployment has no team, and the node refuses with a sentence that says so.
- **@me**: your own database in this organization. On a team or organization
  deployment run with no caller there is no person, and the node refuses.
- **@<team name>**: a team of the organization you are a member of, by its name
  in any case (for example @Development). Membership is checked at each run.
- **=team/<team id>**: a team of your organization by its id: your own team, or
  another as that team's admin or an organization admin. A person's own run with
  no caller (a schedule, a listener, a scan) may name a team that person is a
  member of (any team of the organization for an organization admin), checked
  live each time the database is opened. A team deployment may name only its
  own team, and an organization deployment names no team (use @org).

An empty scope is read as @org, the organization's database, as older pipelines
meant it.

The server resolves the word for every run from its own records, never from the
pipeline: whose request it is, and which rung it runs on. Nothing reaches
across organizations. A pipeline exposed through a public link (a chat,
dropper, webhook, Discord or Telegram source) resolves each visitor's request
in the visitor's own organization; with a key scoped to its endpoints the key's
owner is the caller.

Each choice is a separate database. Switching does not move or copy data, and
a database you have not used yet is created empty on the first call that needs
it. Tables created in one database are not visible from the others. One
database per scope backs all three managed database nodes: this node sees every
table in it, including the tables rocketride_vector keeps its collections in,
and rocketride_graph's graphs are Apache AGE graphs in the same database.

A pipeline saved before this setting took scope words is rewritten when it is
next validated, started or published, with a warning: org becomes @org, team
becomes @team, user becomes @me and an empty scope becomes @org. A pipeline that
named a team's database by id (the old hidden target) becomes =team/<that id>.
One that named another person's database by id, which no pipeline may reach, is
refused instead, with a sentence naming the fix: a scope of your own.

The server checks access when the node first reaches the database in a run, not
when the run starts: a scope that resolves to nothing (no default team, a team
name that does not exist, a team you are not in) fails that call with a
sentence that names which.

Saving or validating the pipeline does not check the scope. To check it before
a run, press **Test** in the node's settings. The server opens the database
door for the scope in the form, as you, and says whether it answers. It saves
nothing, and an empty scope is tested as `@org`.

## Limitations

The node reaches its database only through the RocketRide server it runs on.
On a self-hosted server without a database broker each scope is a SQLite file
the server keeps for its owner, so the dialect tool answers sqlite there and
the node writes SQL for SQLite; with a broker configured it is PostgreSQL, as
on RocketRide Cloud. A server whose store is a bucket (`s3://` or `azure://`)
refuses the database without a broker, because the SQLite files need a local
disk. With `RR_DB_BROKER_URL` and `RR_DB_BROKER_TOKEN` set, a self-hosted server
provisions PostgreSQL databases as RocketRide Cloud does. The transactions one request (one run's call into the
pipeline) may have open at once in a server process, across the database and vector nodes, are bounded by what the database's pooler
gives one database on one pooler instance: 3, and on a self-hosted server what `RR_DOORS_MAX_TRANSACTIONS` says (3
when unset; set it to the pooler's `max_db_connections`).
A begin past it is answered busy, naming the limit, and nothing is begun: the node receives that as a doors error
of kind busy (rocketlib does not retry it), and a begin once another transaction has ended goes through. Reads
and cursors hold no transaction and are not counted.
LLM-generated queries are limited to the safe SQL path, while raw SQL is
unavailable until direct execution is explicitly enabled.

The database is reached through the server's database door, which bounds what
one call may do. These differ from the node before the doors:

- **One statement per call.** execute runs one statement; text holding a second
  is refused, naming the rule.
- **A transaction ends 60 seconds after its pipe's last call.** It belongs to
  the pipe that sent begin, and the server reclaims a pipe that has had no call
  for 60 seconds (a call still running keeps it), rolling the transaction back.
  There is no setting for it. Before the doors a transaction was held apart
  from any pipe, by its session id, until it had been idle 300 seconds by
  default, and the undeclared `tx_idle_timeout` and `tx_max_sessions` keys
  changed that and the number of sessions; a pipeline that still sets them
  loads with a warning naming each, and they are removed.
- **Statements the door refuses**, in words that name the rule: transaction
  control inside a call (`COMMIT`, `ROLLBACK`, `BEGIN` ...; use the begin,
  commit and rollback tools), `SET` or `RESET` of a setting that bounds the
  door (the statement timeout among them), `SET ROLE` and `SET SESSION
  AUTHORIZATION`, `DISCARD`, session-level advisory locks (`pg_advisory_lock`
  and its forms; the transaction-level `pg_advisory_xact_lock` stays allowed),
  `dblink` and the other calls that reach outside the database, and `EXECUTE`
  of a prepared statement (also behind `EXPLAIN` and as `CREATE TABLE ... AS
  EXECUTE`). On the read path also `CALL` and `DO`.
- **300 seconds per read at most** (one deadline for the whole read, every
  FETCH included), whatever the node's own setting, and **64 MiB per result**:
  a result past it is refused, never cut. The 64 MiB is the reply the node
  receives, its JSON, for text and json values. One row is still measured on
  the server by its text form, and a binary value is sent as hex, twice its
  size: a row holding more than about 32 MiB of binary data is refused, as
  before the doors.
  A write through execute has no
  ceiling of the door's own: it runs under the 300-second statement timeout
  the node always sends with it (the node has no setting for it), and ends
  with the request that made it.
- **Every row is bounded on the server.** Each row the database sends passes
  through a gate on the RocketRide server before it is read. A statement whose
  rows would pass what is left of the 64 MiB a result may carry (counted at 1.5
  bytes on the wire for each byte of the reply, so a large binary value fits as
  before) is refused as too large before any of its rows is read, in the words
  a result past the cap always got; a cursor's FETCH counts the rows it moved.
  A MOVE over rows (and the rows a FETCH ABSOLUTE passes before the one it
  returns) reads them through the door and keeps nothing of them: their large
  values are dropped as they pass, and the door holds none of its memory for
  them after each batch. Values come back byte for byte as before.
- **A cursor declared NO SCROLL is never rewound.** On a PostgreSQL server
  before 15, FETCH FIRST or FETCH ABSOLUTE back to or before where such a
  cursor stands is refused with PostgreSQL 15's own words, "cursor can only
  scan forward", as PostgreSQL 15 and later refuse it; nothing is sent, and the
  transaction is untouched.
- **LISTEN/NOTIFY:** notifications are not delivered to the node (no node ever
  read them on develop); NOTIFY still sends.
- **A transaction's mode is begin's.** `SET TRANSACTION` is taken only as
  the first statement of the transaction begin opened (or name `isolation`,
  `readOnly`, `deferrable` in begin); `SET` of `transaction_isolation` stays
  refused. `SET LOCAL lock_timeout` is the node's own again (see Session
  settings the door pins).
- **Session state lives for one unit or transaction.** A temporary table, a
  cursor declared `WITH HOLD`, a prepared statement, a `LISTEN`, what
  `currval()` and `lastval()` read, and a plain (session-level) `SET` such as
  `SET search_path`, `SET TimeZone` or `SET application_name`
  (each set back to the door's own value) live for the one call that made them,
  or, inside begin and commit, until that transaction ends; within it they
  work as before (a held cursor is FETCHed, a temporary table read, the
  search_path used). At the start of every call and transaction the server
  returns the session's settings to the role's and database's defaults
  (`RESET SESSION AUTHORIZATION`, `RESET ROLE`, `RESET ALL`) and clears its
  objects (`CLOSE ALL`, `DEALLOCATE ALL`, `UNLISTEN *`,
  `pg_advisory_unlock_all()`, `DISCARD TEMP`, `DISCARD SEQUENCES`), commits
  that reset and clear before the call's or transaction's own statements
  begin (in the same round trip), and clears the objects again before a
  commit, so a later call never sees what another call left: a call that
  fails or is rolled back does not bring any of it back, and no statement
  sees, in `pg_listening_channels()`, a channel an earlier call LISTENed to
  (`UNLISTEN *` takes effect only when a transaction commits, which is why
  the clear is committed first). This is the same on a direct connection
  and behind a pooler in transaction mode (the round trip keeps the server
  connection), so a pipe behaves the same when a pooler is added. On develop
  the node's own connection kept all of it for the node's life; the change
  is intended. One limit remains:
  - After `RESET ALL`, the settings a pooler tracks for the connection
    (`client_encoding`, `DateStyle`, `TimeZone`, `standard_conforming_strings`,
    `application_name`, `IntervalStyle`) are set back to the values the
    server's own client holds. A value holding a quote, a backslash or `%` is
    not set back and stays at the role's default: in practice only a
    `TimeZone` written in the POSIX form (`<+05>-05`) or an `application_name`
    with such a character. This is safe: everything the door depends on
    (`DateStyle`, `IntervalStyle`, `standard_conforming_strings`,
    `client_encoding` among it) is pinned again for every call, and the only
    effect is that the server's own name or time zone for that connection is
    the role's default.
- **The scope follows the caller** (see Database scope).
- **COPY through the client is not available.** `COPY ... TO STDOUT` and
  `COPY ... FROM STDIN` are refused before they are sent, in every spelling.
  No node ever ran them: the driver (psycopg2) refuses both on execute, on
  develop too, but only once the server has started the COPY. Refusing them
  first leaves no backend mid-COPY. When the driver changes (psycopg 3), turning
  them on is a decision, not an accident. COPY to or from a server file or a
  `PROGRAM` is left to the database's own permissions: a file needs
  `pg_read_server_files` / `pg_write_server_files` and a program
  `pg_execute_server_program`, which a tenant's role on RocketRide Cloud does
  not have. COPY to or from a `PROGRAM` or a server file stays allowed: it is
  the database role's own privilege (`pg_execute_server_program`,
  `pg_read_server_files`, `pg_write_server_files`), which a self-hosted owner's
  own role may hold, as on develop.
- **Every call states its own transaction.** Each call and transaction runs
  READ COMMITTED and NOT DEFERRABLE (or the modes begin names), read-write or
  read-only as it is, whatever the session's defaults; `SET` of
  `default_transaction_isolation`, `default_transaction_deferrable`,
  `default_transaction_read_only` or `transaction_timeout` is refused, as the
  door's other bounds are. So is `idle_session_timeout`: set as a role's
  default, it ended every later session of the tenant before its first
  statement.
- **The tenant's account is the database owner's.** `ALTER ROLE`, `ALTER USER`,
  `ALTER GROUP` and `ALTER DATABASE` in every form (`SET`, `RESET`, `PASSWORD`,
  `CONNECTION LIMIT`, `VALID UNTIL`, `RENAME`, `OWNER TO`, `WITH ...`), and
  `DROP OWNED` and `REASSIGN OWNED`, are refused: each "changes the tenant's
  account for every later session; the database's owner does that, not a
  node". `ALTER USER MAPPING FOR ...` (a foreign server's mapping, not the
  account) is not one of them: a role's defaults and password belong to every
  caller of the database, not to one node. Grants on the tenant's own tables (`GRANT` and
  `REVOKE` of object privileges, `ALTER DEFAULT PRIVILEGES` for its own
  objects) stay the node's. The tenant's role cannot run the rest of the
  family at all (creating or dropping roles, granting a role's membership,
  `ALTER SYSTEM`, `DROP DATABASE`, `COMMENT ON ROLE` or `DATABASE`, `SECURITY
  LABEL`), so the database refuses them itself. `DO`, `CREATE FUNCTION` and
  `CREATE PROCEDURE` are not available on RocketRide-hosted databases (below),
  so no body the door cannot read runs them.
- **The server's memory settings are the server's.** The database is a shared
  server, so `SET`, `SET LOCAL` or `set_config` of `work_mem`,
  `hash_mem_multiplier`, `maintenance_work_mem`, `temp_buffers` or
  `logical_decoding_work_mem` is refused in words: every call runs at the
  database's default. So is a function's or procedure's own `SET` clause of
  one (`CREATE FUNCTION ... SET work_mem = '1GB'`, `ALTER FUNCTION ... SET
  work_mem ...`), and an aggregate (or operator) built over `set_config`
  (`CREATE AGGREGATE ... (SFUNC = set_config, ...)`, the name quoted or not),
  an `UPDATE` of `pg_settings` and anything made over it. `DO`, `CREATE
  FUNCTION` and `CREATE PROCEDURE` are not available on RocketRide-hosted
  databases. Before every statement it sends, the door puts these settings
  back to the database's default. A database you connect to yourself
  (`db_postgres`) keeps them free.
- **An object is no bound value.** A parameter that is an object (a dict), or
  holds one in a list, is refused naming its placeholder, as the driver
  refused it on develop: send it as JSON text, `$1::jsonb`. A list may nest at
  most 6 levels (PostgreSQL's array dimensions); a deeper one is refused in
  words before anything is sent.
- **A large bound list costs its own call its own time.** A parameter that is
  a list of 10,000 elements or more is written into the statement by the door
  itself, in pieces, byte for byte as the driver would write it, so other
  calls on the server keep running while it is written. Nothing is refused for
  its size: a frame-sized list takes its call tens of seconds, within the
  call's deadline. PostgreSQL has a limit of its own on one array, about 1 GiB,
  which the database enforces whatever the door does.

Each is stated here so a pipeline that relied on the old behaviour knows what
changed.

## Notes

### Query paths

The node inherits the shared database node's structured query surface; the
server reflects the schema and caches it for a minute, and refresh_schema reads
it again.
The questions lane does not dispatch on Question.type: every question takes the
same translate-then-execute path, so there is no dialect or raw-SQL branch on
the lane. The dialect and execute tool functions are how those are reached.
With direct execution disabled, execute fails the call rather than running;
when enabled, raw SELECT results are bounded by the shared execution-row
maximum, while writes report affected_rows.

### Session settings the door pins

A database role can carry default settings (`ALTER ROLE ... SET ...`), and
every session of that role inherits them, other callers' included. So at the
start of every transaction the door runs on PostgreSQL it pins, with
`SET LOCAL`, each setting that changes how it reads what the server sends:
`standard_conforming_strings = on`, `client_encoding = 'UTF8'`,
`IntervalStyle = 'postgres'` (under `sql_standard` an interval of
`-1 day 02:03:04` was read as plus one day), `DateStyle = 'ISO, MDY'`,
`bytea_output = 'hex'` and `extra_float_digits = 1`. A statement of the
node's cannot SET or RESET any of them. A transaction the door means to write
in (an `execute` of its own, or one the node began) starts with
`transaction_read_only = off`, whatever the role's default; the door's reads
run read-only. Its time bounds (`statement_timeout`,
`idle_in_transaction_session_timeout`, the client check) are set in the same
batch.

These stay the node's own, deliberately: `TimeZone` (a timestamp with time
zone keeps the offset the server wrote, so the instant is the same in any
zone), `search_path` (every name in the door's own SQL is schema-qualified),
`row_security` (a rule of the node's own data) and `lock_timeout` (the
node's own wait: `SET LOCAL lock_timeout = '2s'` inside a transaction makes a
lock wait past it fail with SQLSTATE 55P03, lock_not_available, as on
develop; no wait outlasts the call's own timeout, which the door sets before
every statement, so a lock_timeout longer than the time left ends as that
timeout instead).

### Memory on the server

Each connection the door opens to PostgreSQL goes through a gate inside the
RocketRide server, on a loopback port only that connection's one-time password
opens. A flood of other connections to that port arriving within the door's
own first round trip can make that one connect fail (R488); it fails as any
connect does, and the node's next call connects again.

The rows a database operation reads take memory on the RocketRide server from
one shared pool, `RR_DOORS_MEMORY_BYTES` (2 GiB by default). At most 32
operations read rows at once, and one operation's largest reservation is
384 MiB: a door cursor's full 64 MiB page and the 64 MiB row past it, each at
3.0 times its bytes (a json value's cost while it is shaped; text costs 2.0
times its reply, whatever its characters); the pool caps the sum. The pool has
a floor of 1536 MiB (about 1.6 GB, `MIN_MEMORY_BYTES`): four of the largest
single operation's reservation. At the default 2 GiB, each organization's
512 MiB holds one operation at its very largest and 128 MiB beside it, or,
more commonly, two 64 MiB text results (128 MiB each) and a 64 MiB json one
(192 MiB); four organizations at their caps fill the pool. A read's and an
execute's query rows come from the database the way a cursor's do, a large
row in parts written straight to the reply, so they cost the same as a
cursor's page and the results are unchanged. A single value too large for
any one share of the pool is refused at once as too large for one reply (read
it in parts, through a cursor or `substring()`), never shrunk to fit and never
answered "try again". A smaller `RR_DOORS_MEMORY_BYTES` is raised to the
floor, and the server logs a warning saying so. A value the server cannot use
stops it at start, with a sentence naming the variable: an
`RR_DOORS_MEMORY_BYTES` that is not a whole number of bytes written in digits
(16 GiB is 17179869184) or is above 1 TiB, an `RR_DOORS_ORG_SHARE` that is not
a decimal above 0 and at most 1 (1/32 is 0.03125), or an `RR_DOORS_POOL_WAIT`
outside 0.5 to 60 seconds. Rows reserve three times their
bytes on the wire, plus 16 bytes for each of their columns (libpq's own cost
of a column), as they arrive. After each batch the door settles its
reservation to what it actually holds: the reply bytes it keeps (64 MiB at
most), the parts of a large row being joined, and a door cursor's page being
read. Rows passed over or NULLed are given back at the statement's end, and
the rest when the operation's reply is built or refused.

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
statement's own timeout: that is all its waits together, on every connection
it uses (a cursor's too), not each wait. An operation that already holds
memory and waits for its next rows is held to the same bound, and is never
kept waiting behind another request of its own organization: it finishes and
gives its memory back. A statement that runs to its own timeout after waiting
is answered as a memory refusal (below) only when its waits took at least half
the time it had; otherwise it was slow, and its timeout says so in its usual
words. A statement whose wait reaches the bound is refused, and
the answer says where that leaves the node. It is busy when nothing the node
can see changed: the door's own read, or a statement outside the node's
transaction no row of which had moved yet (its unit is rolled back). It is
aborted inside the node's transaction: roll the transaction back, then begin
again. When the unit's commit had already been sent, the answer says whether
the commit was applied is not known: check what is in the database before
repeating the work. Otherwise it is a timeout: the statement's rows had begun
to arrive, its unit was rolled back, and nothing of it was committed. Rows a
MOVE (or a FETCH ABSOLUTE or RELATIVE) passes over that wait too long are
answered as a timeout, and the transaction open on the handle, if any, is not
affected. A door cursor whose FETCH waits too long is closed (cursor_gone).

Each of these refusals reaches the node as `DoorMemoryError`, a
`DoorQueryError` of the kind above, so a node or a retry policy can tell
"temporary, ask again" from a statement the database refused (the error
reply's class is `memory`, not `query`). Its words name what held it, and
nothing more: no number, no other organization, no other person. "The server
is short of memory for database door results" when the pool itself was full;
"This pipeline's share of the server's memory ... is in use" when the
pipeline's owner was at its cap (every organization calling one pipeline
counts together); "Your organization's share ..." or "Your share ..." when
the organization or the person was. On the single-tenant edition, where the
cap is the whole pool, it is always the server's.

A paged result's unread pages take memory from the same pool, under the same
three caps, for up to 90 seconds (their 60-second life plus the 30-second
sweep). They get it at once or not at all: when the pool or one of the caps
cannot hold them, the result is refused, not answered busy: the operation
itself ran and what it wrote stands (inside an open transaction, as part of
it); ask for fewer rows at once, or try again. That refusal's class is
`memory` too, with no kind, and its words name what held the pages; the node
gets it as `DoorRefused`, its sentence as it is.

No operation is ever cancelled for memory: it keeps what it holds until its
own reply is built or refused. That leaves one stated limit: 1 /
`RR_DOORS_ORG_SHARE` identities, four by default (organizations, persons or
owners), each at its cap, fill the pool for as long as their statements run,
and a write's statement has no ceiling of its own; the operations of others
then wait `RR_DOORS_POOL_WAIT` and are refused as above. Many accounts acting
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

A json or jsonb value holding a whole number of more than 4,300 digits fails
the node's own reading of the reply (Python's limit on the digits of an
integer), as it failed before the doors.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `rocketridesql.allow_execute` | `boolean` | **Allow direct query execution**<br/>Permit the execute, begin, commit, and rollback tool functions to run raw SQL without LLM translation or safety checks. Leave OFF unless a trusted application explicitly needs to issue SQL directly. | `false` |
| `rocketridesql.db_description` | `string` | **Database description**<br/>What is this database used for? Describe its content and purpose, this helps the LLM generate more accurate queries. | `""` |
| `rocketridesql.max_attempts` | `integer` | **Max validation attempts**<br/>Maximum number of times to re-ask the LLM if EXPLAIN rejects the generated SQL | `5` |
| `rocketridesql.profile` | `string` |  | `"default"` |
| `rocketridesql.table` | `string` | **Table name**<br/>Name of the table to read from or write to in your RocketRide cloud database | `"table"` |

## Dependencies

- `psycopg2-binary` `==2.9.12`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/rocketride_sql)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
