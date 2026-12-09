# graph_hydradb

A RocketRide graph database and tool node for storing text as HydraDB memories
and recalling graph-enriched context. Pick it when an agent needs native memory
storage and retrieval rather than an embedding-backed data lane or Cypher queries.

## About HydraDB

HydraDB is a managed graph and memory store. This node uses its REST API to
ingest memories, retrieve context, inspect extracted relationships, and report
database readiness. HydraDB performs the knowledge-graph extraction and native
retrieval behind those operations.

## What it does

This is a tool-only node: it has no data lanes, so an agent calls it on demand.
`store_memory` sends text for memory ingestion, while `recall_memory` performs
HydraDB-native search over memories and knowledge. Choose it over graph query
nodes such as `graph_neo4j` when you want HydraDB's managed memory operations
instead of LLM-generated Cypher; it does not require an embedding input or an
LLM connection.

## As a tool

Pipeline agents address these functions as `<node id>.<function>`, where the node id is this node's id in the pipeline (for example `graph_hydradb_1.store_memory` for a node with id `graph_hydradb_1`).

| Function | Description |
| --- | --- |
| `store_memory` | Store text as a memory and return the ingest response. |
| `recall_memory` | Search knowledge and memories by natural-language query and return ranked, graph-enriched results. |
| `query_graph` | Inspect extracted entities and relationship triplets; it is not a free-form graph-query interface. |
| `get_schema` | Return collection IDs and infrastructure-readiness information for the configured database. |

`store_memory` requires a non-empty `text` string and accepts an optional
object `metadata`; it returns `{status: "ok", result}` when the ingest request
returns. `recall_memory` requires a non-empty `query`; optional `max_results`
uses the node setting when omitted and is clamped from 1 through 100. It returns
`{results, result}`, where `result` is the raw query response.

`query_graph` accepts an optional non-empty `source_id` string, which limits the
relations inspection to that ingested source; it returns `{relations, result}`.
`get_schema` takes an empty object (or no argument) and returns `{database,
collections, infra, result}`. Invalid argument shapes or missing required text
raise validation errors, and transport or non-success API responses raise a
HydraDB request error rather than looking like empty retrieval results.

## Configuration

Choose the node's HydraDB connection (see Authentication) and set the
database first, then normally keep the default collection and result limit. The
generated schema below is the field reference; the settings here determine the
database and collection scope used by every tool call.

### Database

**Database** is required and is sent with every request, so choose the database
that contains the memories the agent should be allowed to access. The node
trims it. Saving a configuration without it issues a warning rather than
attempting a network probe.

### Collection

**Collection** partitions memory operations inside the chosen database and
defaults to `default`. Change it to isolate separate users or workspaces that
share a HydraDB database. It is the node's setting, not a per-call parameter:
the node reads it once when the pipeline starts, a pipeline cannot expose it in
its `parameters` map, and a call cannot name another collection. It is not a
tool argument either: no tool takes a collection, so an agent cannot choose one.
To serve several users or workspaces, give each its own node. The collection
applies to ingestion, recall, and relation inspection alike. A collection that
is blank after trimming fails the pipeline's start rather than falling back to
`default`.

### Max results

**Max results** is the default result count for `recall_memory`, with a default
of 10 and an effective range of 1–100. Raise it when an agent needs a broader
set of possible context, accepting a larger result payload; lower it when the
agent needs only the most relevant context. It is also a per-call parameter: a
call may send its own value, which replaces the configured one for that call.
Separately, `recall_memory` takes its own `max_results` tool argument; when the
agent passes it, it overrides both and is subject to the same clamp.

## Authentication

The node has no API key or API URL field and holds no key. Its service declares
a `hydradb` credential, so the key is the one held by an **Agent Connections**
connection of the HydraDB type: add one in Settings > Agent Connections with
your HydraDB API key, then choose it for the node (for yourself, your team or
the workspace). The node fetches its key when the pipeline starts and sends it
to HydraDB as a Bearer authorization header; its request-error messages never
include request headers or bodies. A pipeline started with no connection chosen
for the node is refused with `TASK_AUTH_REQUIRED` naming the node.

The connection reaches HydraDB's public API, `https://api.hydradb.com`, unless
its **Custom endpoint** names another, such as a private deployment at
`https://hydradb.example.internal` (a base path, as in
`https://gw.example.com/hydradb`, is kept ahead of each request's path). The
connection allows only the node's four calls: memory ingestion, query, relation
inspection, and the database's collection list and status. It has no scopes: it
reaches every database and collection the key can. A private deployment behind
its own CA, which `REQUESTS_CA_BUNDLE` supplied before, takes that CA's PEM
certificate in the connection's **CA certificate** (a self-signed certificate
is given as its own CA). With it, the connection trusts this CA and the server's
outbound CA only, not the public roots. Since the key goes with every request,
an `http://` Custom endpoint is accepted only for a deployment on this machine
(`localhost`, `127.0.0.1` or `::1`); use `https://` for any other.

The node read its endpoint from its **API URL** before, and earlier from
`HYDRA_DB_BASE_URL` in the engine's environment. Neither is read now. A pipe
saved with an API URL still opens: the conversion drops it and names it, so the
connection can be given that endpoint, and drops the stored key without naming
it. Its notice says the key, whether the pipe held its own or read it from the
account variable `ROCKETRIDE_GRAPH_HYDRADB_APIKEY`, is now the connection's: that
variable no longer supplies the node's key. While the engine's environment
still sets `HYDRA_DB_BASE_URL` to an endpoint other than the public one, a pipe
holding the node is refused before it starts, naming the variable (the server
checks it; the node reads no environment variable): neither can see which
endpoint the connection names, so memories are never risked on the public API. Set that address as the connection's Custom
endpoint, then unset the variable (or unset it to use the public API).

A redirect is followed only on the connection itself (a trailing slash, another
path under its endpoint). A Custom endpoint that starts with `http://` is
reached exactly as written: a deployment that answers it with a redirect to
`https://` is not followed there, as the node's requests session followed it
before, since that would leave the connection. Give the `https://` address; a
converted pipe's notice says so when the address it held starts with `http://`.

## Limitations

The `noremote` capability pins this node to the local worker because it holds a
client to its connection. It calls HydraDB's REST API rather than exposing a
pipeline data lane, and it cannot run arbitrary graph queries: `query_graph`
only returns the extracted relations, optionally for one source.

## Notes

### Ingestion and retrieval behavior

Memory ingestion uses the `/context/ingest` endpoint with `type=memory`,
`infer=true`, and `upsert=true`; HydraDB is therefore asked to extract
knowledge-graph information and to replace a memory with the same content.
Recall searches both knowledge and memories with the configured collection,
using HydraDB's `hybrid` query mode, `fast` mode, and graph context. The node
does not calculate embeddings or translate requests into a query language.

### Readiness and result shapes

`get_schema` combines the database collection list with the infrastructure
status response, so it is useful for confirming that the backing layers are
ready before relying on ingestion. `recall_memory` accepts a result list from
the first available `chunks`, `results`, or `data` field in the service
response; an unfamiliar response shape therefore produces an empty `results`
list while still returning the raw response under `result`.

## Upstream docs

- [HydraDB API reference](https://docs.hydradb.com/api-reference/v2/sdks.md)
- [HydraDB query API](https://docs.hydradb.com/api-reference/v2/endpoint/query.md)
- [HydraDB context ingest API](https://docs.hydradb.com/api-reference/v2/endpoint/ingest-context.md)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `hydradb.api_key` | `string` | **API Key**<br/>HydraDB API key. Falls back to the HYDRA_DB_API_KEY environment variable if left blank. |  |
| `hydradb.collection` | `string` | **Collection**<br/>Collection scope within the database (per-user/workspace partition for memories). Every tool call stays in it: a call cannot name another. | `"default"` |
| `hydradb.database` | `string` | **Database**<br/>HydraDB database - the space that stores your context. Create one in the HydraDB dashboard. |  |
| `hydradb.max_results` | `integer` | **Max results**<br/>Default maximum number of results returned by recall_memory. | `10` |
| `hydradb.profile` | `string` |  | `"default"` |

## Dependencies

- `requests`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/graph_hydradb)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
