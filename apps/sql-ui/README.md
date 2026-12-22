# SQL Explorer

Work with your SQL databases — MySQL, PostgreSQL and ClickHouse — right
inside RocketRide: browse the schema, page through rows, write and run SQL,
read a query plan, review the schema's health, draw the relationship
diagram, and stage table changes with the DDL spelled out before anything
runs.

<p align="center">
  <img src="./assets/screenshot.png" alt="SQL Explorer" width="900">
</p>

Every statement travels through a RocketRide database node, so it reaches
exactly the database that node is configured for, with that node's
permissions — whether that node lives in one of your pipelines or in a small
tool pipeline the app runs for you (see [Databases](#databases)). If
apps are new to you, read
[Apps](../../docs/public/product/concepts/apps.md) first. What the app
deliberately does not do is under [Limits](#limits); most of those gaps come
from the tool protocol rather than from the app.

SQL Explorer runs in the RocketRide shell and as a panel inside the
RocketRide VS Code extension. It is the same app either way, and your
list of databases follows you between them.

## Before you start

- **A reachable database.** The supported engines are the ones with database
  nodes: [`db_mysql`](../../nodes/src/nodes/db_mysql/README.md),
  [`db_postgres`](../../nodes/src/nodes/db_postgres/README.md),
  [`db_clickhouse`](../../nodes/src/nodes/db_clickhouse/README.md) and
  [`rocketride_sql`](../../nodes/src/nodes/rocketride_sql/README.md). You
  either point the app at a database node already running in one of your
  pipelines, or name one of your connections and the database on it — both
  under [Databases](#databases).
- **Direct execution, if you want to run statements.** Each database node
  has an **Allow direct query execution** setting (`allow_execute`), off by
  default and worth leaving off until a caller truly needs it. With it off,
  schema browsing, the diagram and the Insights page still work; statements
  do not. The first refused statement raises a banner: `This node does not
  allow execute (allow_execute is off). Schema browsing works; statements
  cannot run.` From then on Run, Run all, Explain and the table designer's
  Apply stay disabled with that sentence as their reason; **Try again** on
  the banner, or **Refresh Schema**, lets the next statement check once more.
  For a pipeline-bound database the setting belongs to that pipeline's node;
  a direct database's node always allows it, since the app starts that node
  only to run what you type.

## Databases

The sidebar carries your list of databases. Each saved database is a row;
hovering one offers edit and remove, **+ Add database** opens the add
dialog, and clicking a row opens that database's workbench. The list is
saved per user on the server you are connected to, so the same databases
appear in the shell, in the App Builder preview and in VS Code.

<p align="center">
  <img src="./assets/add-database.png" alt="Adding a database" width="700">
</p>

**Add database** offers two paths:

- **From pipeline** finds every database node in your currently running
  pipeline tasks and lets you pick one. The database stays bound to that
  node: it is usable while the pipeline runs and goes dark when it stops,
  and statements run with exactly that node's configuration and permissions.
  An empty list here means no running task has a database node.
- **Direct** has you pick the engine, then the **connection** its node logs
  in with, by name: every connection of that engine's type you can use is
  offered, your own, your team's and your workspace's, each with whose it
  is. **Add connection…** in the same list, and **View** or **Edit** on a
  row, open the connection screen over the editor. A connection keeps the
  server's address and login encrypted, and says what it allows: whether its
  node may write, and the databases it may open. Then type the **Database**
  on that connection, and a label for the sidebar. Save checks the node with
  the server first, and a connection that cannot serve it (disabled, signed
  out, or not allowing the database or writing) is named in the server's
  words, and nothing is saved. The app never changes what a connection
  allows; its owner does, on the connection screen.

  When you open a direct database, the app starts a small temporary tool
  pipeline holding just that database node, which names the connection, and
  stops it again when you close the database's last document (an idle one
  is reaped after 15 minutes either way; the app restarts it transparently
  the next time you run something). The server finds the name as yours,
  else your team's, else your workspace's.

A direct database's entry in your per-user file on the server holds its
label, the engine, the connection's type and name, whose that connection was
when you saved the entry, and the database: no address, no login, no
password. If the name later finds someone else's connection (you deleted
your own `Sales DB`, and your team has one), the app says so before running
anything: `The name "Sales DB" now finds your team's connection; when
Inventory was saved it found yours. Nothing was run.` **Continue on your
team's connection** saves that in the entry and opens it; **Pick another**
opens the entry's editor.

An entry saved by an older version of SQL Explorer is listed under the others
with `Saved by an older version of SQL Explorer. None of its settings are
used: set it up again.` **Set up again** opens the editor empty, and saving
replaces the old entry; deleting it removes it. Nothing of an old entry is
used, and it stays in the file, as it was saved, until then.

A run the server refuses because the node's connection cannot serve it shows
the server's sentence under the list, such as `no MySQL connection called
"Sales DB" is available to you`, with one button that opens the connection
screen: **Add connection…** for a name nothing has, **Edit connection…** for
a connection you may change, **View connection…** for one you may not. Once
the screen saves, the entry opens again.

Opening a database gives it a workbench document and fills the sidebar
with that database's tables. Everything else hangs off a database: query
documents, the data browser, the designer and the diagram are each pinned to
one for life, and two documents on two databases never see each other's
history or settings.

## The database workbench

**Overview** counts the tables, columns and foreign keys, names the dialect,
and lists the tables. Selecting a table opens its record drawer; the header
carries **Refresh Schema**, **Diagram** and **New Query**.

**Insights** reads the same snapshot and says what shape it is in. See
[Insights](#insights).

Both pages read one schema snapshot. The node reflects the database when the
pipeline task starts and serves that reflection to every caller, so the
snapshot is a point-in-time reading, not a live view. Panels derived from it
say so: `from schema snapshot HH:MM`.

## Browsing a table

A table document pages rows through the grid: page size and page number go
straight into `LIMIT` and `OFFSET`, per-column filters and the search box
become a bound `WHERE` clause, and a column sort becomes `ORDER BY`.

With no sort of your own, the app orders by the primary key so paging is
repeatable. A table with no primary key and no sort has no `ORDER BY` at
all, and SQL promises nothing about row order between pages in that case, so
the browser says `No primary key — page order is not guaranteed by the
database` above the grid rather than letting you find out by seeing a row
twice.

The total under the grid comes from a `COUNT(*)` over the same `WHERE`. It
is counted when the table opens, then cached per connection, table, filters
and search for 30 seconds, so turning pages, changing the page size or
sorting within that time does not count again. The app drops a connection's
cached counts after every Run from a query editor (a SELECT can write
through a function), after any other statement it sends that is not a read
(the table designer's Apply), whether or not the statement succeeded, and
when a direct connection is closed. Rows written outside this app are not in
the total until it is next counted: at the first page read 30 seconds or
more after the last count, or sooner when a page disagrees with the cached
total (a page with rows past it, or a short page that ends before it). Until
then paging and export stop at the old total. Close and reopen the table for
a fresh count.

Selecting a row (a click, or Enter on the focused row) opens it in a drawer;
a click that ends a text selection does not.
A column that is part of a declared foreign key has **Open parent row in
...**, which reads the parent row by its key (bound values, every column of a
composite key) and stacks it on top; the back arrow returns. **Referencing
rows** lists each key that points at this table and opens the child table
filtered to this row, shown as `Rows where ...` above the grid with **Show
all rows** to drop it; a column filter you add there narrows those rows
further. Only declared keys link, so ClickHouse rows have none. A key with a
NULL part has no link, nor does one holding a number the app may have
received rounded (an integer above 2^53, or a decimal), nor does a binary
key (`BINARY`, `VARBINARY`, `BLOB`, `bytea`), whose bytes reach the app as
text that cannot match, nor does a key that points to a table in another
schema. A parent that is gone says so in the drawer.

## Writing and running queries

A query document is a SQL editor over the results grid.

<p align="center">
  <img src="./assets/query.png" alt="Running a query" width="900">
</p>

### What a run sends

The node's `execute` tool takes one statement per call, so a buffer holding
several statements is split in the app before anything is sent. Three ways
to run:

- **Run** sends the selection if there is one, otherwise the statement your
  caret is in (`Ctrl/Cmd+Enter`).
- **Run all** sends every statement in the buffer, in order, and stops at
  the first error (`Ctrl/Cmd+Shift+Enter`).

Before you press anything, the line under the editor names what a run would
send: `Will run: statement 2 of 3 (lines 4–6)`, or `Will run: selection
(lines 2–3)`, or `Will run: nothing (editor is empty)`. The editor highlight
and that line always agree. After a batch, a strip above the results carries
one entry per statement, and selecting an entry shows that statement's rows.

The splitter understands strings, quoted identifiers, line and block
comments, and PostgreSQL dollar-quoted bodies, so a semicolon inside any of
those is not a separator. Each dialect's own rules apply: MySQL needs
whitespace after `--` before it is a comment (`SELECT 1--2` is arithmetic),
and a `$tag$` that continues an identifier opens no PostgreSQL dollar quote.
The text inside MySQL's `/*! … */` and MariaDB's `/*M! … */` executable
comments is code, because the server runs it; a connection whose dialect
could not be probed reads it as code too. PostgreSQL ends a `--` comment at a
bare carriage return. ClickHouse takes `--`, `//`, `# ` and `#!` line
comments (any other `#` is code), nests block comments, and reads a
`$tag$ … $tag$` heredoc as a string when its closing tag follows.
MySQL's `DELIMITER` directive is **not**
supported: a buffer that changes the terminator mid-file splits wrongly, so
run stored-routine definitions through the MySQL client instead.

### Each statement commits on its own

Plain `execute` wraps every call in its own transaction. A batch that fails
on statement 3 therefore leaves 1 and 2 applied, and the error banner says
so. The outcome line names read statements as `ran` and write or DDL
statements as `committed`, for example `1 ran · 2 committed · 3 failed · 4–5
not run`.

For the same reason `BEGIN`, `COMMIT` and `ROLLBACK` are refused before
anything is sent: `Transaction statements have no effect here: each
statement runs and commits on its own.` The other spellings are refused the
same way: `SAVEPOINT`, `RELEASE`, `SET autocommit`, PostgreSQL's `ABORT`,
`END` and `PREPARE TRANSACTION`, and MySQL's `XA …` and `SET @@autocommit`.
The node does have a transaction
surface (`begin` / `commit` / `rollback` with a session id), but SQL
Explorer does not use it, and transaction control that quietly does nothing
would be worse than a refusal.

One statement can also arrive twice. If the pipeline task restarts while a
statement is in flight, a statement the app classifies as a read may be
sent once more; a write never is. `SELECT … INTO` counts as a write. The
classification is by text, so a read that changes something — a `nextval`
or another volatile function — counts as a read here and can be re-sent.

### The row limit

The header toggle offers **200**, **1000** and **All**, applied to
row-returning statements. The results line states what was applied: `1,000
rows returned (limit 1000)` when SQL Explorer appended the limit, `N rows
returned (limit in statement)` when the statement's OUTERMOST query carries
its own `LIMIT` — one inside a subquery bounds that subquery, not the result,
so on **200** or **1000** the app still appends its own — or `N rows returned
(no limit applied)` when nothing bounds the result.

Read `no limit applied` literally, because **All** together with a `LIMIT`
that is not on the outermost query produces exactly that line. Only a
top-level `LIMIT` is recognised, so

```sql
SELECT o.*
FROM orders o
JOIN (SELECT customer_id FROM customers LIMIT 10) c
  ON c.customer_id = o.customer_id
```

run with **All** counts as carrying no limit: nothing is appended and the
line reads `no limit applied`. That is not a mistake in the reading — the
inner `LIMIT 10` bounds the customer subquery, and the statement can still
return every order belonging to those ten customers. The line describes the
RESULT, not the text. Choose **200** or **1000** to have a limit appended to
the outer query, or move the `LIMIT` to the top level, to bound what comes
back.

A `SELECT … INTO` (a new table, a file or variables) returns no rows, so it
goes out as typed with `no limit applied`. On ClickHouse, and on a
connection whose dialect could not be probed, a per-group `LIMIT n BY` is not
the statement's limit: the header's `LIMIT` follows it. There the limit is
also inserted in front of a trailing `SETTINGS` or `FORMAT` clause, since
ClickHouse rejects a `LIMIT` after either.

A statement that ENDS in a locking clause — `FOR UPDATE`, `FOR NO KEY
UPDATE`, `FOR SHARE`, `FOR KEY SHARE` or MySQL's `LOCK IN SHARE MODE` — gets
the limit INSERTED in front of that clause instead of appended after it, and
the line reads `limit 200` like any other bounded read. The two engines
differ on the order: MySQL documents `[LIMIT …] [FOR UPDATE | LOCK IN SHARE
MODE]` and rejects a `LIMIT` that follows the clause, while PostgreSQL
accepts either order — so putting the limit first is the one placement valid
on both, and the read stays bounded rather than streaming the whole table.
Your clause is otherwise untouched: its `OF` list, `NOWAIT` and `SKIP LOCKED`
are sent exactly as you typed them. A statement that already ends in its own
`OFFSET` keeps the appended form, because a `LIMIT` in front of the clause
would leave the `OFFSET` stranded behind it. A statement bounded by
`FETCH { FIRST | NEXT } … { ROW | ROWS } ONLY` is recognised the same way a
`LIMIT` is: SQL Explorer treats it as the statement's own limit and sends it
unchanged, locking clause and all — `SELECT … FETCH FIRST 10 ROWS ONLY FOR
UPDATE` goes out exactly as typed, and the line reads `limit in statement`
rather than `limit 200`.

That in-statement treatment holds whichever header option is selected —
**200**, **1000** and **All** all read `limit in statement` for a
self-bounded statement — and it covers `FETCH … WITH TIES` too, even though
`WITH TIES` can hand back more rows than the stated count: the line never
claims that number is a hard maximum, only that the statement carries its
own bound. As with `LIMIT`, only a `FETCH` on the outermost query counts —
one inside a subquery or a CTE body bounds that inner result, not what SQL
Explorer returns, so the outer query still gets the header's `LIMIT`
appended. A bare `OFFSET` is never a limit on its own, FETCH terms or
otherwise, so it doesn't change any of this. `FETCH` is also how PostgreSQL
spells advancing a cursor — `FETCH NEXT FROM mycursor` — which isn't a
`SELECT` and so never reaches this rewrite at all. MySQL has no `FETCH
FIRST` clause (MariaDB 10.6+ does); a statement using it is invalid MySQL
independent of anything SQL Explorer does, so it is left alone for the
server to report.

A locking clause that sits behind a `#` on the same line is left alone: the
statement goes out exactly as typed and the line reads `no limit applied`.
Only MySQL (and ClickHouse, for `# ` and `#!`) reads `#` as a comment, so on
any other database — including one whose dialect could not be probed — the
app cannot tell a commented-out `# for
update` from a real clause, and moving the limit in front of it would lift the
clause out of the comment. On a PostgreSQL database this also costs the
limit on a statement that uses `#` as an operator on that line — and, on a
statement that carries its own `LIMIT` or `FETCH` clause, it costs the `limit
in statement` reading too, even though the statement is genuinely bounded;
write the statement on two lines to have it bounded.

The same ambiguity applies to the statement's OWN limit clause. A `LIMIT` or
`FETCH { FIRST | NEXT } … ONLY` that sits behind an unmasked `#` on the same
line reads as `no limit applied`, not `limit in statement`, on any database
but MySQL — including one whose dialect could not be probed, where a MySQL
server is a live possibility. On MySQL that text is an ordinary comment and
the statement runs with no bound at all, so claiming `limit in statement`
would report a bound that does not exist on the server that actually runs it.
Nothing is rewritten: the statement goes out exactly as typed either way,
only the reported line changes.

One exception, older than this rule: a `WITH` chain that contains `FOR
UPDATE` or `FOR NO KEY UPDATE` anywhere — in a CTE body as much as in the
chain's own last clause — is read as a data-modifying chain, because the
`UPDATE` of the clause is taken for the chain's verb. Such a chain is treated
as a write, gets no limit and reads `no limit applied`. A chain whose only
locking clause is `FOR SHARE` or `FOR KEY SHARE` is bounded normally. That is
a gap in how a `WITH` chain is classified, not in the limit rule.

When the returned count equals an applied limit, a badge reads `Limit
reached — more rows may exist`, because a full page is not evidence the
result ended there.

Above the app's limit sits the node's own `max_execute_rows` cap. A
statement that exceeds it fails rather than returning a truncated answer,
and the banner adds `The node caps results at N rows; choose a lower limit
or add LIMIT.`

### Pattern checks

Each database has a safety level, set with the **Safety** toggle on the
editor line:

- **Default** asks before running `UPDATE` or `DELETE` with no `WHERE`, an
  `UPDATE` or `DELETE` inside a `WITH` clause, or `TRUNCATE`, `DROP` or
  `ALTER`: `Pattern check: <kind> detected. This is a text check, not a
  database safeguard.`
- **Strict** asks about those too, and also before every other statement
  that changes data or the schema (`INSERT`, an `UPDATE` with a `WHERE`,
  `MERGE`, `CREATE`, `SELECT ... INTO`): `Safety level strict: this
  statement changes data.` (or `changes the schema.`), with the same
  disclaimer. Any other statement it cannot tell is a read (`DO`, `COPY`,
  `LOAD DATA`, `CALL`, `GRANT`, even `VALUES`) is asked about too: `Safety
  level strict: this statement is not a known read and may change data.`
  Only transaction control and the session statements `SET`, `USE` and
  `RESET` run without asking; their server-wide forms (`SET GLOBAL`,
  `SET PERSIST`, `SET PASSWORD`, `RESET MASTER` and the like) are asked
  about.
- **Off** asks about nothing.

Confirm with **Run statement**, or **Run and stop asking on this
database**, which sets the level to **Off**. Under **Strict** that button
reads **Run and ask only about risky statements** and steps down to
**Default**. The level is kept per
database in your workspace prefs. A database whose checks were switched
off before levels existed stays **Off**; every other database starts at
**Default**. The level only decides what is asked: **Off** does not re-enable
Run on a node that refuses `execute`.

A statement that begins with `WITH` is checked on the verb the chain
carries: `WITH audit AS (SELECT id FROM orders) DELETE FROM orders` deletes
every row and is asked about like any other `DELETE` with no `WHERE`. A
`WITH` clause whose body LEADS with `UPDATE` or `DELETE` — even behind a
read-only `WITH` chain of its own — is reported as `UPDATE inside a WITH
clause` or `DELETE inside a WITH clause` instead, with no verdict on its
`WHERE`, because the text check cannot tell what a `WHERE` inside the clause
applies to. When both apply, the outer statement is the one named.

The verb has to be the statement's own, not a word inside one of its
clauses: `SELECT ... FOR UPDATE` locks rows, and an upsert's `ON CONFLICT
... DO UPDATE` belongs to its `INSERT`, so neither is asked about. `INSERT`
is never flagged, inside a clause or out.

`EXPLAIN ANALYZE` runs the statement it describes rather than only planning
it, so it is checked as that statement at every level: `EXPLAIN ANALYZE
DELETE FROM orders` is asked about like the `DELETE` it would run, and so are
the `ANALYSE` spelling and MySQL's `DESCRIBE ANALYZE` or `DESC ANALYZE`. A
plain `EXPLAIN` runs nothing and is never asked about.

Each MySQL `/*! … */` or MariaDB `/*M! … */` executable comment is read both
ways here, as code and as a comment, because which one runs depends on the
server and its version, and the app asks if any mix of readings calls for it
(past four such comments in one statement, only all-code and all-comment):
`DELETE FROM orders /*M!100100 WHERE id = 1 */` is asked about, since MySQL
skips that comment and deletes every row. The price is one extra
confirmation for a bounded statement such as `DELETE FROM t /*!50000 WHERE
id = 1 */`.

Read that sentence literally. The check reads the statement text; it never
consults the database, does not know what a `WHERE` clause actually matches,
and prevents nothing. It is not called a safe mode anywhere, and the
**Safety** toggle is always on the editor line, so the level is never
invisible.

### When a statement fails

The banner leads with the database's own first line, prefixed `Database
reported: `. Any wrapper the node puts around that line is left out of the
headline, so what follows `Database reported: ` is the database speaking; a
collapsible **Database said** block holds the message verbatim, exactly as
it reached the app. It also names the statement, its lines, and which
earlier statements already ran or committed.

Whether the driver text arrives at all depends on the node version. Older
nodes swallow the database's message and return a generic string; in that
case the banner says so instead of inventing detail: `The database's message
was not returned by this node version. The pipeline node's log has it.` The
message is in the pipeline node's log either way.

### Stop waiting

Nothing in the tool protocol cancels a running statement. A second after a
statement reaches the database a **Stop waiting** button appears, and it
does exactly what it says: the app stops listening and discards the late
answer.

It is not offered while a confirmation is still open, because nothing has
been sent yet. In a run of several statements the second is counted from the
first one dispatched, so the button stays available for the rest of an
uninterrupted run; a confirmation between statements takes it away until the
next statement is sent.

The banner is explicit — `Stopped waiting after N.N s. The statement may
still be running on the database; this tool cannot cancel it.` To stop it,
stop it on the database.

### Autocomplete

Suggestions come from the schema snapshot: columns of the aliased or named
table after a `.`, table names after `FROM` / `JOIN` / `UPDATE` / `INTO`,
then columns of any table mentioned in the buffer, then keyword snippets
(`SELECT … FROM`, `JOIN … ON`, `INSERT … VALUES`, `UPDATE … SET … WHERE`,
`CREATE TABLE`, `EXPLAIN`). Identifiers are quoted per dialect. A table
created since the task started is not in the snapshot, so it is not
suggested.

## Results

Columns are typed, and the header tooltip says on what basis. When the app
can name the single source table and every returned column belongs to it,
the type comes from the schema and reads `BIGINT (schema)`; otherwise it is
inferred from the returned values and reads `number (inferred from N rows)`.
Numbers are right-aligned and sort numerically; leading-zero strings stay
strings. Selecting a row opens a cell inspector with every column's full
value, so a long JSON document is readable without widening the grid.

Export is the grid's own exporter, in the gear menu of the grid header, and
carries the rows that run returned under whatever limit was applied.

A precision note rides under any result with a numeric column: `Decimal
values arrive as floating point; integers above 2^53 lose precision.` That
is the node's value conversion rather than the grid's rendering, so it
applies to exports too.

## Query history

The history drawer lists what you ran on this database, newest first, with
search and filters for reads, writes, errors and pins. Expanding an entry
shows the full statement, its outcome and its round trip, and lets you load
it into the editor, run it again, pin it, annotate it or delete it.

**Where it is stored matters.** History goes to your RocketRide workspace
preferences on the server, per user, not into the browser, and the drawer
says so whenever it is open: `Saved in your RocketRide workspace file on the
server, not in this browser. Statements are stored as typed, including
literal values.` A literal typed into a `WHERE` clause is stored as typed.
A failed statement is stored with its failure message as that message
reached the app — the node's own wrapper included, not just the sentence
the banner quotes — and such a message can carry a value from the
statement. Both stay in the preferences file until the entry is deleted,
the list is cleared, or the bounds below trim it. It is not a server audit
log, and not a place for secrets.

The list is bounded, because the preferences file is read and written on
every app switch: 100 entries per database including pinned ones, 8 KB per
statement, 256 KB across all databases. Recording can be turned off per
database, and **Clear** empties one database's list, pins included.

Re-running an entry that changed data asks first and quotes what it did last
time; the rerun is a fresh run with its own entry.

## Saved queries

**Saved** in the query editor's header opens a drawer for this connection.
**Save editor text** keeps the editor's statement under the name you type
(or one taken from its first line). Each saved query can be opened into the
editor, renamed or deleted. Opening one over text you have not run asks
first, as loading from history does.

Saved queries are stored like history: in your RocketRide workspace
preferences on the server, under the key `sql.savedQueries`, as typed,
literal values included, never with results. The bounds are 50 per
connection, 16,384 characters per statement, 120 characters per name and
256 KB across all connections. A save past a bound is refused with a
sentence saying which one; nothing is trimmed. Each edit re-reads the stored
list and changes one entry, so a query saved from another frame on this page
is kept, but two edits at the same instant can still overwrite each other.
Two browser windows or tabs each keep their own copy of your preferences, so,
as with history, a save in one can overwrite a save made in the other.
The drawer shows stored values within the same bounds: at most 50, names on
one line, and no statement over the cap.

## Ask

The Ask line above the editor sends a question in plain words to the
database node's `get_sql` tool. The node's LLM writes SQL from the question
and the node's schema (table and column names and types, keys; no rows), and
the node checks it with `EXPLAIN` without running it. The SQL opens in a new
query marked `Generated preview: review, then Run`, with the question as a
comment above it. The comment is sent with the statement when you Run it, so the
question can appear in the database's query log; delete it first if that
matters.

**Ask never runs anything.** Run in that query is the editor's own Run, so
the connection's safety level and the execute gate apply exactly as they do
to a statement you typed. SQL the node marks invalid is never opened; the
node's message is shown instead, as is its answer when it replies in words.
If the call fails (no LLM is connected to the node, or the node has no
`get_sql` tool), Ask shows the node's message. A direct connection's
pipeline is the database node alone, with no LLM, so Ask is off there and
says why.

## Relationships

The table record drawer shows the table's columns, primary key and declared
foreign keys, and adds:

- **Referenced by (n)** — the tables whose foreign keys point at this one,
  each opening its own drawer.
- **Query** — **Select top 100** and **Count rows**, which open a new query
  document with the statement written and nothing run.
- **Join path** — pick a second table and the app walks the declared foreign
  keys for the shortest paths, up to four joins. Where several equally short
  paths exist, or two tables are joined by more than one key, it lists them
  all rather than picking one silently; composite keys produce a
  multi-column `ON`.

Only **declared** foreign keys are used, anywhere: in the drawer, in join
generation and in the review rules. Two columns that look related because of
their names are not treated as related. ClickHouse declares no foreign keys
at all, so these sections say `ClickHouse declares no foreign keys; join
paths are unavailable.`

**Open as query** writes the join into a new query document. Generated SQL
is never run for you: the document opens under the banner `Generated preview:
review, then Run`, and the statement carries `-- generated from declared
foreign keys; review before running`. The banner clears on your first edit
or run.

## Insights

The Insights page orients you in an unfamiliar schema and reviews it. It
reads the snapshot only, queries nothing and changes nothing, so it works on
a database where execution is off. The orientation strip names hubs (the
most-referenced tables, with their inbound count), leaves (tables that only
reference others) and isolated tables; every name opens that table's drawer.

Three rules produce findings:

| Rule | What it reports |
| --- | --- |
| R1 | The table has no primary key, so rows cannot be addressed individually and the data browser cannot page in a guaranteed order. |
| R2 | The two sides of a foreign key spell their type differently. Informational — the comparison is textual after normalisation, and the engine may accept both. |
| R3 | A foreign key names a table or column that is not in this snapshot. |

The limitations footer is the scope of every claim on the page: the rules
read columns, primary keys and declared foreign keys and nothing else.
Indexes, other constraints and the data are not inspected, and a finding is
a reading of one snapshot rather than a verdict on the database.

## Query plans

The plan drawer (**Explain**, or `Ctrl/Cmd+Shift+E`) runs a plain `EXPLAIN`
for the same statement Run would send, including any limit the header
applied. The form is per dialect: `EXPLAIN FORMAT=JSON` on MySQL, `EXPLAIN
(FORMAT JSON)` on PostgreSQL, plain `EXPLAIN` on ClickHouse. On any other
dialect the drawer says `EXPLAIN is not available for <dialect> in SQL
Explorer`.

**The raw output is the default view**, because it is what the database
actually sent; an interpreted tree sits beside it as a second tab. A plan
shape the parser does not recognise is an informational note next to the raw
text — `Could not interpret this plan shape; raw output shown` — never an
error, because nothing went wrong on the database's side.

Every number in the tree is a planner estimate. Plain `EXPLAIN` does not run
the statement, so nothing on this page was measured; numbers are suffixed
`est.` under the legend `Planner estimates, not measurements.` There is no
`EXPLAIN ANALYZE`. The parsers are tested against recorded fixtures rather
than a live database.

## Changing a table

The table designer stages changes rather than applying them as you type: you
edit columns, keys and types, and the view keeps a plan and shows the exact
DDL it will run. Nothing reaches the database until you apply.

The Apply confirmation names how many statements will run, lists the inbound
foreign keys that reference any column you are dropping, renaming or
retyping (`from schema snapshot HH:MM`), and carries the dialect's commit
note. Those notes never say "rollback", because nothing here rolls back:

- **MySQL** — each DDL statement commits implicitly. A failure mid-plan
  leaves earlier statements applied. Nothing here can be rolled back.
- **PostgreSQL** — each statement runs in its own autocommit transaction. A
  failure mid-plan leaves earlier statements applied.
- **ClickHouse** — some `ALTER` forms run as asynchronous mutations and may
  finish after the dialog closes.

A batch that stops part-way reports what committed, which statement failed
and what was not run, and the plan keeps the remaining statements.

**After a successful apply**, what the app can tell you depends on the node.
When the node offers a `refresh_schema` tool, the app re-reads the schema
and says `Applied HH:MM · schema re-read from the database.` When it does
not, the snapshot is still the one taken at task start, and the banner says
so: `Applied HH:MM. The node reflected its schema at task start; the tree
and diagram will not show this change until the pipeline restarts.` The
statements ran either way; only the app's picture of the schema is behind.

## Limits

- **No cancel.** **Stop waiting** stops the app waiting, not the database.
- **No transactions.** Every statement commits on its own, and transaction
  control is refused.
- **No `EXPLAIN ANALYZE`.** Plan numbers are estimates, never measurements.
- **No `DELIMITER`.** Buffers that change the terminator split wrongly.
- **Declared foreign keys only.** Nothing is inferred from column names, and
  ClickHouse declares no foreign keys at all.
- **The schema is a snapshot** from pipeline start, unless the node can
  re-read it.
- **A pipeline-bound database does not need its pipeline running.** It is
  bound to an address and a node; the server resolves the publication (or
  your own Play'd run) that answers the address and starts a dormant engine
  on the first statement. The database editor picks the pipe from the
  pipelines published to you and your teams, a store search, or an address,
  and lists that pipe's database nodes. A direct database owns its
  temporary pipeline, which the app starts and stops.
- **A direct database logs in with a connection named in its entry**:
  yours, your team's or your workspace's, found by name when it opens. The
  per-user server file names it and holds no password.
- **The limit moves in front of a locking clause.** MySQL requires the
  locking clause after `LIMIT`; PostgreSQL accepts either order; the app
  inserts its `LIMIT` before a trailing locking clause so the read stays
  bounded and valid on both. `SELECT … FOR UPDATE` is therefore sent as
  `SELECT …` / `LIMIT 200` / `FOR UPDATE`. Two shapes keep no limit at
  all — a locking clause OR the statement's own limit clause behind a `#`
  on the same line (sent untouched) and a `WITH` chain containing `FOR
  UPDATE` or `FOR NO KEY UPDATE` (classified as a write) — and a third
  keeps the old appended placement: a locking clause trailed by the
  statement's own `OFFSET`, where the `LIMIT` is appended after `OFFSET`
  rather than inserted before the clause.
- **Duplicate column names collapse.** A projection that returns two columns
  with the same name shows one: the node hands back each row as an object
  keyed by column name, and the grid takes its headers from the first row.
  Alias one of them to see both.
- **The editor loads Monaco from a CDN.** An air-gapped browser gets the
  rest of the app without a working SQL editor.

## Next steps

- [`db_mysql`](../../nodes/src/nodes/db_mysql/README.md), [`db_postgres`](../../nodes/src/nodes/db_postgres/README.md),
  [`db_clickhouse`](../../nodes/src/nodes/db_clickhouse/README.md) and
  [`rocketride_sql`](../../nodes/src/nodes/rocketride_sql/README.md): the nodes behind every
  database, including the tool surface and the direct-execution setting.
- [Apps](../../docs/public/product/concepts/apps.md): what an app is and how it reaches your engine.
- [Shell API](../../docs/public/product/guides/apps/index.md): the framework SQL Explorer is built on, when
  you want to build one of your own.
