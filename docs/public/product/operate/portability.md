---
title: Portability and Licensing
description: What you can take with you and what is tied to where you run. RocketRide is MIT licensed, a pipeline is plain JSON, and the same format runs on Cloud and on your own engine.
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
with `rocketride diff`. The same format runs on RocketRide Cloud, on an engine
you host, and on the local engine the VS Code extension starts. Moving between
them means changing the address your client connects to (`ROCKETRIDE_URI`) and
the credentials. Use the same release on both ends: the format can change
between releases, as the [CHANGELOG](https://github.com/rocketride-org/rocketride-server/blob/develop/CHANGELOG.md) records.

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

A pipeline that uses the Cloud database nodes (`rocketride_sql`, `rocketride_vector`, `rocketride_graph`) does: on a self-hosted engine with no database broker it fails at start, so switch those nodes to connection-configured ones such as `db_postgres` or a vector store node. Those replacements log in to their database through the server's egress proxy, which serves only engines the server starts as processes for now: on a Docker or Kubernetes engine they cannot log in yet (see the [CHANGELOG](https://github.com/rocketride-org/rocketride-server/blob/develop/CHANGELOG.md)). Other pipelines need none of these to run.

## How to leave Cloud

1. Keep your pipelines in your own repository.
2. Start an engine; see [self-hosting](/operate/self-hosting) and
   [Docker](/operate/self-hosting/docker).
3. Point your client at it: set `ROCKETRIDE_URI`, and change or remove any `uri` your code passes to the client, which takes precedence over the variable. A client given an `env` map reads only that map, not the process environment, so set `ROCKETRIDE_URI` in the map or pass the new `uri`.
4. Add your model, store and database keys as connections in Settings > Agent
   Connections on the new engine and choose them for the nodes that use them.
   Any `${ROCKETRIDE_*}` values your pipelines reference come from the engine's
   environment or from values your client sends.
5. Copy out any data you kept in Cloud databases. The export pipeline runs on Cloud, so connect a client to Cloud for this step (or do it before step 3). [Export](/operate/cloud-databases#export) has the steps and limits (vector `get` reads at most 10,000 chunks of a document).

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
