---
title: Portability and Licensing
description: What you can take with you and what is tied to where you run. RocketRide is MIT licensed, and a pipeline is plain JSON in one format on Cloud and self-hosted.
---

# Portability and licensing

RocketRide is MIT licensed. You can read, run, modify and ship the engine, the
SDKs and the nodes. See the
[LICENSE](https://github.com/rocketride-org/rocketride-server/blob/develop/LICENSE).
Third-party components bundled with the engine keep their own licenses; see
[NOTICE](https://github.com/rocketride-org/rocketride-server/blob/develop/NOTICE).

## What is portable

A pipeline is a plain JSON file ([the format](/concepts/pipelines)). You can
write it by hand, generate it from code, keep it in git and compare versions
with `rocketride diff`. The same format is used on RocketRide Cloud, on an
engine you host, and on the local engine the VS Code extension starts. Moving
between them means changing the address your client connects to
(`ROCKETRIDE_URI`), setting the nodes' keys again on the new engine, and
replacing any node that works on only one side (see below). The format can
change between releases: before you move a pipeline to an engine on another
release, check the breaking changes in the
[CHANGELOG](https://github.com/rocketride-org/rocketride-server/blob/develop/CHANGELOG.md).

Most nodes are Python files you can open, edit and test, and the SDKs are open
source.

## What is tied to where you run

RocketRide Cloud adds things a self-hosted engine does not have:

- The managed endpoint and API tokens.
- Cloud databases, with their [limits and backups](/operate/cloud-databases).
  There is no export today, so data you keep in them has to be copied out by
  you through a pipeline that uses the same database (the node's **Database**
  setting), not only the pipeline that wrote it.
- Developer-id registration for publishing apps, which is Cloud only. A
  self-hosted server registers nothing.

The Cloud database nodes (`rocketride_sql`, `rocketride_vector`,
`rocketride_graph`) need a RocketRide cloud database. They run on RocketRide
Cloud, and on a self-hosted engine only if it has a database broker. On an
engine without one the run fails at start with a message that says so, so
switch them to nodes you configure with your own database connection:
`db_postgres` for SQL, PostgreSQL (pgvector) for vectors, `graph_neo4j` for
graphs. Other pipelines need none of these to run.

## What Cloud refuses

RocketRide Cloud refuses to start a pipeline that contains:

- One of these nodes: Local File System, Local Text Output, Text Output, the
  audio Player or Remote Processing.
- An MCP client node that uses the `stdio` transport. Use `streamable-http` or
  `sse` instead.

## How to leave Cloud

1. Keep your pipelines in your own repository.
2. Start an engine; see [self-hosting](/operate/self-hosting) and
   [Docker](/operate/self-hosting/docker).
3. Point your client at it: set `ROCKETRIDE_URI`, and change or remove any
   `uri` your code passes to the client, which takes precedence over the
   variable. A client given an `env` map reads only that map, not the process
   environment, so set `ROCKETRIDE_URI` in the map or pass the new `uri`.
4. Set your model, store and database keys on the new engine: in each node's
   key field (`apikey` on a model node), or as a `${ROCKETRIDE_*}` placeholder
   there. Those placeholders are filled from the engine's environment or from
   values your client sends.
5. Copy out any data you kept in Cloud databases. The export pipeline runs on
   Cloud, so connect a client to Cloud for this step (or do it before step 3).
   [Export](/operate/cloud-databases#export) has the steps and limits (vector
   `get` reads at most 10,000 chunks of a document).

## What is not portable

A RocketRide pipeline describes RocketRide components. It does not run inside
another framework. Node logic is Python, so you can reuse it, but the wiring has
to be rebuilt elsewhere.

## Cloud terms

[Terms of Service](https://cloud.rocketride.ai/legal/terms),
[Privacy](https://cloud.rocketride.ai/legal/privacy-policy) and
[Pricing](https://cloud.rocketride.ai/pricing).

## Related

- [Choose how to run](/operate)
- [Cloud](/operate/cloud)
- [Pipeline Diff](/clients/python/pipe-diff)
