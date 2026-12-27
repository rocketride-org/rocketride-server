---
title: Cloud Databases
description: "The PostgreSQL databases RocketRide Cloud runs for the rocketride_sql, rocketride_vector and rocketride_graph nodes: limits, data removal and backups."
---

# Cloud Databases

RocketRide Cloud runs PostgreSQL databases for its built-in database nodes, so a
pipeline can keep data without a database of its own. The
[`rocketride_sql`](/nodes/rocketride_sql),
[`rocketride_vector`](/nodes/rocketride_vector) and
[`rocketride_graph`](/nodes/rocketride_graph) nodes use them. This page covers
what an app or pipeline owner gets: which database holds the data, the limits,
what happens to the data when people, teams, organizations or apps go away, and
what the backups cover. How each node reads and writes is on its own page.

The nodes never connect to a database themselves. Each node names a scope, and
the server picks the database, holds the connection and runs every statement,
so no database credential or connection string reaches a pipeline.

## One database per organization, team and person

Every organization has one database, shared by all of its members. Each team
also has its own database, and each member has a personal database in every
organization they belong to. One database backs all three nodes: the SQL node
sees every table in it, including the vector node's collections, and graphs
are Apache AGE graphs in the same database.

A node's **Database scope** setting (`scope`) picks the database, and the
server resolves it for every request:

| Scope                      | A request with a caller (a webhook, chat, dropper or tool call, on any rung)                                                       | A run with no caller (a listener or scan, on demand or scheduled)                                                                                 |
| -------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `@org` (default)           | The caller's organization                                                                                                          | The run's organization                                                                                                                            |
| `@team`                    | The caller's default team, the first in their team order; refused when the caller has no team                                    | A person's run: the run's team. A team deployment: that team. An org deployment: refused                                                         |
| empty                      | Read as `@org`: the caller's organization                                                                                          | Read as `@org`: the run's organization                                                                                                            |
| `@me`                      | The caller's own personal database                                                                                                 | A person's run: that person. A team or org deployment: refused                                                                                    |
| `@<team name>`             | That team of the caller's organization, for a member of the team only                                                             | Refused: there is no caller whose membership could be checked                                                                                     |
| `=team/<team id>`          | That team of the caller's organization by id, for a member of the team only (any team of the organization for an org admin)       | A person's run: one of that person's teams (any team for an org admin). A team deployment: its own team only. An org deployment: refused          |

- `@org` is the database these nodes used before the setting took scope
  words, so a pipeline that names it keeps its data. A pipeline saved with the
  old values (`org`, `team`, `user`) is refused when it is validated, started
  or published, with a message naming the word to write: `@org` for `org`,
  `@team` for `team`, `@me` for `user`. An empty scope is still taken, as
  `@org`.
  The old hidden `target` that named another team's or person's database by id
  is no setting any more and is refused by name; write `=team/<id>` for a
  team's database.
- A database is created empty on its first use. Every database comes with
  pgvector and Apache AGE installed and a graph named `rocketride`.
- Nothing crosses an organization. An app from the store runs its pipelines
  for the person using it, in that person's organization, so each organization
  that uses an app keeps that app's data in its own databases, not in the
  publisher's. The same holds for every caller of a published pipeline.
- A named team needs membership only; an organization admin reaches only the
  teams they are a member of. Access is checked when a node first uses its
  database in a request, against current membership, so a removed member or a
  deleted team is refused from the next request on.
- `@me` gives every caller a database of their own. Use it only when
  callers' data must stay apart. An empty scope is `@org`, shared by every
  caller.
- There is no database or schema per app. Every app and pipeline that uses the
  same database can read, change and drop the same tables in the `public`
  schema, so give your tables names that will not collide with another app's,
  for example with a prefix.

## Limits

These limits apply to each database on RocketRide Cloud today:

| Limit                 | Value                                                                                                                                                               |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Transactions at once  | Up to 6 server connections. A transaction that cannot get one waits up to 60 seconds, then fails.                                                                   |
| One operation         | 30 seconds at most (a statement, a graph query or a vector operation, whatever timeout the node asks for), then stopped as a timeout. One request or result holds 16 MiB at most and 25,000 rows at most: a larger result is refused, never cut. The one exception is a read that asks for its first rows (the SQL node's `get_data` tool, which reads up to its row limit and marks the answer `truncated`): it gets the first rows up to its limit, and a result past 16 MiB is still refused. |
| Idle open transaction | Closed after 10 minutes.                                                                                                                                            |
| Session state         | Connections are pooled per transaction, so `SET`, temporary tables, `LISTEN` and session advisory locks do not carry over to the next transaction. Use `SET LOCAL`. |

Each node adds its own query timeouts and row caps below those; see its page.
For example, the SQL node runs the queries it writes for a question read-only.

There is no quota per database on storage, tables, rows or queries per minute.
All databases run on one shared PostgreSQL cluster, so its disk, memory and
connections are shared by every organization.

## When data is removed

Removing an app does not touch any database. Removing a member, a team or an
organization retains its databases first and deletes them later.

| Event                                                      | Databases affected                                                                                     |
| ---------------------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| An app is removed from a desktop, or its subscription ends | None. The tables the app created stay where they are; drop them yourself when you no longer need them. |
| A member leaves an organization or is removed from it      | That member's personal database in the organization                                                    |
| A team is deleted                                          | The team's database                                                                                    |
| An organization is deleted                                 | The organization's database, every team database and every member's personal database in it            |

A retained database is closed: its login is disabled, its open connections are
cut, and a request that needs it is refused. Its data is kept for 30 days.

- A member who rejoins the organization within those 30 days gets their
  personal database back as it was. Once the cleanup has deleted it, they start
  with an empty one.
- A deleted team or organization cannot be brought back from the product.
- After 30 days a daily cleanup takes a final copy of the database (a
  `pg_dump`) and then deletes it. A database whose copy fails is not deleted.
  The final copy is held by RocketRide and is not offered for download.

## Backups

- Changes are archived continuously, and a full backup is taken every day.
  Backups cover the last 30 days; older ones become eligible for deletion.
- Live data is held on a primary and two replicas; a commit is on at least one
  replica before it is acknowledged.
- Backups are configured for point-in-time recovery of the whole cluster, never
  of one database. There is no restore of one organization's, team's or
  member's database, and no self-service restore. Within the 30-day retention
  above, the only way back is a removed member rejoining, which returns their
  personal database; a deleted team or organization cannot be brought back.
- After a member, team or organization is removed, its data remains in
  separate places, each with its own clock:
  1. The database itself: deleted by the daily cleanup once 30 days have
     passed, later if its final copy fails.
  2. Backups that hold it: eligible for deletion 30 days after the database
     is deleted, later while a backup is still needed for recovery.
  3. Backup files pruned after that: eligible for deletion 35 days later; the
     storage removes them some time after that.
  4. The final copy taken before deletion: no expiry is set today.

  These are the earliest points at which each copy can be deleted, not dates
  by which it is gone.

## Export

There is no export today. RocketRide offers no download or dump of a database,
and the databases accept connections only from inside RocketRide Cloud, so a
SQL client or `pg_dump` on your machine cannot reach them.

To take data out, read it through a pipeline and write it where you need it:

- **SQL**: with direct query execution on, run `SELECT` statements through the
  node's `execute` tool or `client.database.query()` in the
  [TypeScript](/clients/typescript) or [Python](/clients/python) SDK. A query
  returning more rows than the node's execute row limit fails, so page through
  a table.
- **Vector**: with **Expose as tools** on, `list_documents` lists the stored
  documents and `get` pages through one document's chunks. `get` reads at most
  10,000 chunks of a document, so a larger one comes back marked `truncated`,
  and a document in the trash is refused until it is restored.
- **Graph**: with direct execution on, run a `MATCH ... RETURN` query through
  `execute`, in pages that stay under the node's execute row limit.

## Self-hosted servers

A self-hosted server without a database broker keeps each scope's database as
a SQLite file on its own disk, under `<store root>/.node-db/<org>/`
(`user-<uid>.sqlite`, `team-<tid>.sqlite` or `org.sqlite`), outside every file
space, so no node's files and no client path reach it. Such a server has one
person, one team and one organization, and their databases stay three separate
files.

- `rocketride_sql` writes SQLite SQL there.
- `rocketride_vector` ranks without an index and searches a collection of at
  most 200,000 chunks. Writes are not held to that number: a collection can
  grow past it, and its semantic searches are then refused, so keep an eye on
  collection size.
- `rocketride_graph` is refused: "the graph door needs Postgres with Apache
  AGE; set RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN".
- A server whose store is a bucket (`s3://` or `azure://`) refuses the
  database without a broker, because the files need a local disk.

With `RR_DB_BROKER_URL` and `RR_DB_BROKER_TOKEN` set, a self-hosted server
provisions PostgreSQL databases with pgvector and Apache AGE as RocketRide
Cloud does.

## Related

- [`rocketride_sql`](/nodes/rocketride_sql),
  [`rocketride_vector`](/nodes/rocketride_vector),
  [`rocketride_graph`](/nodes/rocketride_graph): the nodes that use these
  databases, and which database each run may use.
- [Cloud](/operate/cloud): connect a client to RocketRide Cloud.
- [Security](/operate/security): what a running pipeline can see.
