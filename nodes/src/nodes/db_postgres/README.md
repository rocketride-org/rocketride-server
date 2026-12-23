# db_postgres

A RocketRide database node that answers natural-language questions against a PostgreSQL database and inserts structured pipeline data into tables.

## What it does

Plays two roles in a pipeline. As a pipeline node, it receives natural-language questions on the `questions` lane, asks a connected LLM to translate them into SQL, executes the query, and emits the results; it also accepts structured data on the `answers` lane and inserts it into the configured table. As a tool node, agents call it directly through nine functions: five that are always available (`get_data`, `get_schema`, `refresh_schema`, `get_sql`, `dialect`) and four raw-SQL ones gated behind `allow_execute` (`execute`, `begin`, `commit`, `rollback`).

Uses SQLAlchemy with the psycopg2 driver (`psycopg2-binary`). The node holds no host, user or password: it reaches PostgreSQL with the connection it names in Agent Connections, fetched when the pipeline starts (see Authentication).

Safety defaults: generated SQL must be shaped like a `SELECT` (see Notes), is validated with `EXPLAIN` against the live database, and runs in a read-only transaction with a 60-second statement timeout; raw SQL execution is disabled by default via `allow_execute`.

The same implementation also ships as a Supabase preset (`services.supabase.json`, protocol `rocketride.db_supabase://`): Supabase is managed Postgres, so it is a branded configuration, not separate code.

## Example pipelines

**Chat with your database**

`chat → db_postgres → response_answers + response_table`

<div align="center">

![The PostgreSQL node on the canvas answering questions from chat, with an LLM connected](example.png)

[![Download example.pipe](https://img.shields.io/badge/example.pipe-Download-41b6e6?style=for-the-badge)](example.pipe)

</div>

`llm_anthropic` is wired to `llm`. Natural-language questions arrive from
chat; PostgreSQL returns conversational answers and tabular results on the
two response lanes.

**Structured extraction into a table**

`webhook → ocr → extract_data → db_postgres`

Scanned documents are OCR'd, `extract_data` structures the fields, and the
rows arrive on this node's `answers` lane — the table is auto-created on
first insert.

**Agent with database access**

An agent (e.g. `agent_deepagent`) with this node connected as a tool. The
agent calls `get_schema` to learn the shape of the data, then `get_data` to
answer questions; generated queries must be shaped like a `SELECT` and run in a read-only transaction, so they cannot change data.

## Connections

| Connection | Required | Description                                    |
| ---------- | -------- | ---------------------------------------------- |
| `llm`      | no       | LLM used to generate SQL from natural language; not needed for execute (raw SQL) |

## Lanes

| Lane in     | Lane out | Description                                                    |
| ----------- | -------- | -------------------------------------------------------------- |
| `questions` | `table`  | Translate question to SQL, execute, return as a markdown table |
| `questions` | `text`   | Translate question to SQL, execute, return as text             |
| `questions` | `answers`| Translate question to SQL, execute, return as answers          |
| `answers`   | —        | Parse structured rows and insert into the table                |

If the LLM decides a question is not a database query, its text response is emitted instead of query results.

The `questions` lane has one behaviour: every question takes the natural-language path above, and only SQL the LLM generates for a question it judges to be a database query is executed — when it reports the question is not one (`isValid: false`), the prose answer is emitted and nothing runs against the database. The lane does not branch on `Question.type` — there is no dialect or raw-SQL path on the lane, so a `QuestionType.DIALECT` or `QuestionType.EXECUTE` question is handled exactly like any other natural-language question. (The graph node `graph_neo4j` *does* dispatch on those two types; this node never has.) Reach the dialect and raw-SQL behaviours through the `dialect` and `execute` tool functions below instead.

## As a tool

When connected to an agent, the node exposes nine functions: the five below, plus the four raw-SQL functions in **Raw SQL and transactions**. The registered tool names are the bare method names below; the services.json `prefix` is a URL/path prefix and never appears in a tool name. An agent catalog namespaces each tool by the pipeline component id (for example `<component-id>.get_data`).

| Tool         | Description                                                                                                       |
| ------------ | ----------------------------------------------------------------------------------------------------------------- |
| `get_data`   | Natural language to SQL, executes it, returns rows plus the generated SQL (default 250 rows, max 25,000 via `limit`) |
| `get_schema` | Returns tables, columns, types, primary keys, and foreign keys, for the full database or one table                |
| `refresh_schema` | Re-reads the schema from the database and returns it, plus a `refreshed_at` UTC timestamp                     |
| `get_sql`    | Natural language to SQL only, no execution                                                                        |
| `dialect`    | Takes no arguments; returns `{"dialect": "postgres"}` so a caller can branch on the underlying engine              |

`get_data` and `get_sql` return `valid: false` with an `error` (unsafe SQL) or an `answer` (the question was not a database query) when no executable query is produced.

`get_schema` serves the snapshot the node currently holds — the reflection taken at start-up, replaced by each `refresh_schema` call — so a table created or altered since the last reflection is invisible to it until the next one. `refresh_schema` takes no arguments and re-reflects the database, updating both caches the node keeps, but not in the same way: it *replaces* the database-wide schema that the natural-language path describes to the LLM, and it *rebuilds* the configured table's column map that the `answers` lane builds its INSERTs from, out of the same walk rather than with a second reflection. That is when a column added by DDL starts being populated instead of dropped as unknown. A configured table the walk did not find leaves that map empty, and the next insert reflects the table itself if it has come back. If the database refuses the reflection — a revoked grant, a lock timeout, a table dropped mid-walk — the call fails with `Schema refresh failed:` followed by the database's own message (for a table that disappeared mid-walk, the name of that table) and leaves both cached schemas exactly as they were.

### Raw SQL and transactions

Four more tool functions run raw SQL and explicit transactions. All four are gated on the node's **Allow direct query execution** setting (`allow_execute`); with it off, each call fails with an error rather than running. That gate is the node's only raw-SQL switch: it does not change what the `questions` lane does, because the lane never runs raw SQL in the first place.

| Tool       | Input                     | Returns                    | Description                                                                                                   |
| ---------- | ------------------------- | -------------------------- | ------------------------------------------------------------------------------------------------------------- |
| `execute`  | `{"sql": "<statement>"}`, optional `params` (positional `$1..$n`) and `row_mode` (`object` or `array`) | `{"rows": [...], "affected_rows": N}` | Runs the statement as written — no LLM translation and no SELECT-only check. Outside a transaction it is a unit of its own, committed when it succeeds, and a `SELECT` over the row cap (25,000 by default) fails and rolls back rather than returning a truncated result; inside a transaction that overflowing statement's writes stay pending there, and a later `commit` keeps them unless the client rolls back first (see below). A failed statement raises `SQL execution failed:` followed by PostgreSQL's own primary message (see the error contract below). |
| `begin`    | _(none)_                  | `{"ok": true, "nodeId": "..."}` | Opens a transaction on the pipe's connection. Needs an open pipe (see below). One transaction per pipe at a time. `nodeId` names this node, the one holding the transaction (left out when the engine gave the node no id): send the transaction's `execute`, `commit` and `rollback` to it, since a call sent to no node in particular can reach another node with an `execute` tool and run there, outside the transaction. |
| `commit`   | _(none)_                  | `{"ok": true}`             | Commits the pipe's transaction; the pipe stays open for more work. Errors if an earlier statement aborted the transaction (see below). |
| `rollback` | _(none)_                  | `{"ok": true}`             | Discards the pipe's transaction; the pipe stays open for more work. |

The node keeps no connection pool. Each pipe has its own connection to the database: it is opened by the pipe's first call that needs the database and closed when the pipe ends, however it ends — closed by the client, cancelled, failed, or reaped after 60 seconds with no call, whether or not its client is still connected (a call still running is not reaped, and each call starts the 60 seconds again), so keep a transaction's calls together. A transaction is plain tool calls on one open pipe: open a pipe, send `begin`, then `execute` as often as needed, then `commit` or `rollback`, and close the pipe; every tool call that names the pipe runs on the same connection, so the transaction carries from one call to the next, and any number of `begin`/`commit` cycles may run on one pipe. A pipe that ends with a transaction still open has it rolled back: closing the connection ends it, and PostgreSQL rolls back the transaction of a session that goes away in any case.

A tool call that names no pipe (a standalone call) gets a binding of its own that ends with the call, so it connects, runs as one committed unit, and disconnects. `begin`, `commit` and `rollback` without an open pipe are refused, because the transaction would end with the call. The `session_id` argument of earlier versions is refused too rather than ignored: ignoring it would commit a statement its caller believed was inside a transaction.

A failed `execute` raises `SQL execution failed:` followed by PostgreSQL's own primary message, identically inside a transaction and outside one. What is removed is the tail: SQLAlchemy's `[SQL: ...]` / `[parameters: ...]` echo, PostgreSQL's `LINE n:` quotation of the statement, and its DETAIL, HINT and CONTEXT blocks. The primary sentence itself is passed through as PostgreSQL wrote it, so it can name a value the statement carried or touched — `invalid input syntax for type integer: "..."` names the offending value even when an `INSERT ... SELECT` or a `CAST` read it from another table. That is deliberate rather than overlooked: reaching this tool at all requires **Allow direct query execution**, and a caller who has that can read the same data with a `SELECT`, so the error channel grants no access a query would not. The full text stays in the server log.

The `execute` tool also accepts an optional `row_mode` field: `'object'` (default) returns rows as objects keyed by column name; `'array'` returns rows as positional arrays (column order preserved, duplicate column names kept) — the shape ORM drivers such as Drizzle require.

A failed statement leaves the transaction open so the caller can recover with `rollback`, or `rollback to savepoint` for nested transactions. A statement Postgres refuses, however, marks the whole transaction aborted: a later `COMMIT` silently degrades to `ROLLBACK` and reports success while discarding the write. The node therefore refuses that commit — it rolls the transaction back and returns an error instead of `{"ok": true}`, so a discarded write is never reported as committed. That refusal carries no `TRANSACTION_NOT_COMMITTED` code: the failed statement was sent in the transaction, and the code is sent only when nothing was. An `execute` over the row cap is not such a statement: the node refuses its result after Postgres has run it, so the transaction is not aborted and a later `commit` keeps what that statement wrote (an `INSERT ... RETURNING`, for example). To discard it, send `rollback` before the commit, or `rollback to savepoint <name>` for a savepoint taken before it.

While a transaction is open on a pipe, the `answers` insert lane runs inside it on that pipe and sees its uncommitted writes. An insert batch runs in a savepoint released when the whole batch succeeds and rolled back to when it fails. A transaction a failed statement aborted refuses this work as it refuses every statement, until `rollback`.

A generated query is refused while a transaction is open on the pipe: `get_data`, `get_sql` and the `questions` lane answer that a generated query cannot run inside a transaction, before the LLM is asked and before anything reaches the database. A transaction's statements have a known purpose and are already written, so send them with `execute`, or `commit` or `rollback` first; after that, generated queries run as usual, in a read-only transaction of their own.

From the SDK, `client.database.transaction(...)` opens a pipe, sends `begin` on it and sends the transaction's later calls to the node passed as `node_id`, else to the node `begin` named (broadcast when it names none). To send the tool calls yourself, open a pipe and send every call of the transaction, `begin` included, to this node by its id in the pipeline (`node`, e.g. `'db_postgres_1'`), so none reaches another node with an `execute` tool — Python `async with await client.pipe(token, mime_type='text/plain') as pipe:`, then `pipe.tool(tool='begin', node_id=node)`, `pipe.tool(tool='execute', node_id=node, input={'sql': ..., 'params': [...]})` and `pipe.tool(tool='commit', node_id=node)`; TypeScript `const pipe = await client.pipe(token, {}, 'text/plain'); await pipe.open();`, then `pipe.tool('begin', node)`, `pipe.tool('execute', node, { sql, params })`, `pipe.tool('commit', node)` and `pipe.close()`. Parameters travel as values, never pasted into your SQL text, but they are not bound by the PostgreSQL server: psycopg2 quotes each value and puts it into the statement on the client before sending it, so PostgreSQL receives the statement with the values in it. `client.database.query(...)` makes a standalone call: one committed unit, not part of any transaction.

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

The database and the table, plus three fields that shape query behavior,
detailed below. The database defaults to `postgres`; it is the node's scope, so
its connection must allow it, and it is configuration, never a per-call
parameter. Where the server is and who logs in belong to the connection (see
Authentication).

### Database description

Free-text description of what the database contains and what it is used for,
included in the prompt when the LLM generates SQL. This is the highest-leverage
field on the node: a specific description ("orders and customers for the EU
webshop; `orders.status` is an enum of pending/shipped/returned") measurably
improves query accuracy, while a blank one leaves the LLM guessing from column
names alone. Update it when the schema's meaning changes, not just its shape.

### Max validation attempts

How many times the node re-asks the LLM after `EXPLAIN` rejects the generated
SQL (default 5). Raise it for complex schemas where first attempts often fail;
lower it to fail fast in latency-sensitive pipelines. Each retry feeds the
database error back to the LLM, so attempts are not blind retries.

### Allow direct query execution

Gates the raw-SQL tool functions (`execute`, `begin`, `commit`, `rollback`).
Off by default — leave it off unless a trusted application explicitly needs to
issue SQL directly, because enabled callers bypass the LLM translation, the
SELECT-only check and the read-only transaction.

## Authentication

The node has no host, user or password field. Its service declares a
`postgres` credential, so the password lives in an **Agent Connections**
connection of the PostgreSQL type, kept encrypted in the server's keyring: add
one in Settings → Agent Connections with the server's host, user and password
and the databases it may open (the port, 5432 unless you change it, the
read-only login, the TLS settings and the session options are under More
options), then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node fetches the connection when the
pipeline starts and logs in to PostgreSQL with its user and password, and its
TLS settings and certificates.

The connection must allow the node's database, and the server checks it when the
node logs in; leave the node's database empty to use the one its connection
allows. Reads use the connection's read-only user when it has one and its main
user otherwise; writes use the main user and need **May write**, which a new
connection has on. With May write on and a read-only user given, the node's
generated queries run as the read-only user, and its inserts and `execute`
statements as the main user. With May write off the node refuses to insert
rows, and `execute` refuses anything but one `SELECT`, before anything is sent.

PostgreSQL reaches no other database by name (a three-part name is an error
there); it reaches one through `dblink` or a foreign server (`postgres_fdw`),
whose target sits in a string. So, when the connection allows only some
databases, the node refuses before it is sent a statement that calls a
`dblink` function or creates, changes or imports from a foreign server, and
one it cannot read (an unclosed string or comment), with
`<connection> (<whose>) does not allow a statement whose databases cannot be
told`. The check reads only what the node already holds, and it is a check the
node makes, not a wall: grant each database user what the node should be able
to do and no more, since its grants are what PostgreSQL enforces.

A pipeline started while the node names no connection is refused with
`TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one"), and so is one
whose connection does not allow the node's database.

## Limitations

Declared `noremote`: this node runs on the local engine host only and is not
available for remote execution. The engine needs a network path to the
PostgreSQL server the connection names.

## Notes

### SQL safety & validation

Generated SQL passes three gates:

1. **Shape check**: only statements beginning with `SELECT` (optionally prefixed by `EXPLAIN`) are allowed, and a `SELECT` with `INTO` or a row lock (`FOR UPDATE`, `FOR SHARE`) is rejected. Literals and comments are masked first, under PostgreSQL quoting rules (with `standard_conforming_strings` on and off; a name may hold `$` and any non-ASCII character) and under MySQL quoting rules, so text inside them can neither hide a clause nor trip a check. Multi-statement input is rejected, and `WITH` (CTE) is deliberately excluded because PostgreSQL accepts CTE-into-mutation (e.g. `WITH x AS (...) DELETE ...`).
2. **`EXPLAIN` validation**: the query is validated against the live database. If `EXPLAIN` rejects it, the rejected SQL and the database error are fed back to the LLM for a corrected query, up to `max_attempts` times (default 5).
3. **Read-only transaction**: the `EXPLAIN` and the query run in a `READ ONLY` transaction with `statement_timeout` set to 60 seconds. PostgreSQL refuses any write (`SELECT ... INTO`, `nextval`, `setval`, `FOR UPDATE`, a function that modifies data) and cancels a query that runs longer. The transaction covers one statement: psycopg2 sends a multi-statement input as one string, and a later statement in it could end the transaction (`COMMIT`) or lift the time limit (`set_config()`), so the shape check's refusal of multi-statement input is what stops such an input.

Apart from multi-statement input, the shape check is a first pass, not the guarantee: a `SELECT` can call a function whose side effects its text does not show. The read-only transaction stops writes, but not reads of server files (`pg_read_file`, `lo_import`), signals to other sessions (`pg_terminate_backend`) or connections out of the database (`dblink`). The role the node connects as controls those: grant it `SELECT` on the tables it should answer from and nothing more, not superuser and not membership of `pg_read_server_files`, `pg_signal_backend` or `pg_execute_server_program`.

Insert operations never go through SQL generation; they use the `answers` lane.

### Data insertion

Rows arriving on the `answers` lane are inserted into the configured `table`:

- The table is auto-created from the shape of the first batch if it does not exist (column types inferred from the data).
- Incoming keys are matched to columns case-insensitively (`UserName` maps to `username`); a schema column the data does not carry is inserted as `NULL`.
- Unless the database fills it in itself: a generated primary key (`SERIAL`, `IDENTITY`) or a column with a `DEFAULT` is left out of the statement when the row does not carry it, so PostgreSQL supplies the value instead of receiving an explicit `NULL` — which it would reject for a `NOT NULL` column and would use in place of the default elsewhere.
- A `null` supplied for any column the database fills in itself — a generated primary key, a `DEFAULT`, an identity — counts as not carried, because the sender on this lane is an upstream node that may emit every schema key with `null` for the ones it has no value for. A `null` on a column with nothing behind it is inserted as `NULL` as given. (The `execute` tool is unaffected: a statement you write binds your `NULL`.)
- A primary key PostgreSQL is not known to generate (a composite key, a text key with no default) that a row omits is left out of the statement too, and PostgreSQL decides. The node does not refuse the row: "generates it itself" is read from reflected metadata, which does not describe triggers, so a `uuid`/`CHAR(36)` key filled by a `BEFORE INSERT` trigger is indistinguishable from a key nobody supplies — omitting the column is what lets the trigger run. Where nothing fills it in, PostgreSQL rejects the row with `null value in column "..." violates not-null constraint` and the whole batch is rolled back. (SQLAlchemy emits a Python `SAWarning` — once per column per process under the default filter — for a statement that leaves a primary key unbound; it is expected here.)
- Lists and dicts are serialised as JSON strings; booleans are stored as `0`/`1`.
- Each batch is inserted as one unit (a transaction of its own, or a savepoint in the pipe's open transaction): on failure every row of it is rolled back and the error is raised as `Insert into "<table>" failed:` followed by PostgreSQL's own primary message, with the statement echo stripped exactly as for `execute`. On the `answers` lane the error is logged, not returned, so check the server log when rows do not appear.

### Supabase preset

`services.supabase.json` registers the same node as Supabase (`rocketride.db_supabase://`); its tools carry the same bare names. It takes a PostgreSQL connection like the PostgreSQL entry and reaches Supabase over TLS. Operational notes for the connection:

- **Give it the Supavisor pooler** from the Supabase dashboard (Connect button) as its host and port: `aws-0-<region>.pooler.supabase.com` with `6543` (transaction) or `5432` (session). It works over IPv4.
- The **direct connection** (`db.<project-ref>.supabase.co:5432`) is IPv6-only and will fail to resolve on networks without IPv6.
- For the pooler, the connection's user must include your project ref: `postgres.<project-ref>`. Without the suffix the pooler returns `no tenant identifier`. For the direct connection it is just `postgres`.
- The connection's password comes from your Supabase project (Project Settings -> Database); the node's database defaults to `postgres`, which the connection must allow.

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### PostgreSQL (`services.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `db_description` | `string` | **Database description**<br/>What is this database used for? Describe its content and purpose, this helps the LLM generate more accurate queries. | `""` |
| `database` | `string` | **Database name**<br/>Name of database. The node's connection must allow it. Leave it empty to use the one database the connection allows. |  |
| `table` | `string` | **Table name**<br/>Name of table | `"table"` |
| `max_attempts` | `integer` | **Max validation attempts**<br/>Maximum number of times to re-ask the LLM if EXPLAIN rejects the generated SQL | `5` |
| `allow_execute` | `boolean` | **Allow direct query execution**<br/>Permit the execute, begin, commit, and rollback tool functions to run raw SQL without LLM translation or safety checks. Leave OFF unless a trusted application explicitly needs to issue SQL directly. | `false` |

### Supabase (`services.supabase.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `db_description` | `string` | **Database description**<br/>What is this database used for? Describe its content and purpose, this helps the LLM generate more accurate queries. | `""` |
| `database` | `string` | **Database name**<br/>Name of database (Supabase default is 'postgres'). The node's connection must allow it. Leave it empty to use the one database the connection allows. |  |
| `table` | `string` | **Table name**<br/>Name of table | `"table"` |
| `max_attempts` | `integer` | **Max validation attempts**<br/>Maximum number of times to re-ask the LLM if EXPLAIN rejects the generated SQL | `5` |
| `allow_execute` | `boolean` | **Allow direct query execution**<br/>Permit the execute, begin, commit, and rollback tool functions to run raw SQL without LLM translation or safety checks. Leave OFF unless a trusted application explicitly needs to issue SQL directly. | `false` |

## Dependencies

- `psycopg2-binary` `==2.9.12`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/db_postgres)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
