# tool_vertex_search

A RocketRide tool node that looks up nearest neighbors in a Google Cloud Vertex AI Vector Search index. Pick it when an agent already has an embedding vector and needs the matching IDs out of an index that is deployed and managed in Vertex AI.

## About Vertex AI Vector Search

Vertex AI is Google Cloud's managed platform for machine-learning models and
the services around them. Vector Search, formerly called Matching Engine, is
its approximate-nearest-neighbor service: an index of embedding vectors is
built, then deployed onto an index endpoint that answers similarity queries at
low latency. Applications on Google Cloud use it as the retrieval layer behind
semantic search and recommendations.

## What it does

The node connects to one deployed Vertex AI Vector Search index when the pipeline starts and holds that endpoint open for the run. It has no data lanes and no invoke connections: its entire surface is a single nearest-neighbor lookup offered to a connected agent. Reach for it when the index already lives in Vertex AI and the pipeline only needs to query it.

It is a query-only tool, not a vector-store adapter. There is no way to add, upsert, or delete vectors through this node, and it does not embed text — the caller supplies the query vector, and indexing stays in Vertex AI.

## As a tool

Pipeline agents call it as `<node id>.search`, where the node id is this node's id in the pipeline (for example `tool_vertex_search_1.search` for a node with id `tool_vertex_search_1`).

| Function | Description |
| --- | --- |
| `search` | Return the nearest neighbors of a supplied embedding vector. |

`search` requires `query_vector`, an array of numbers holding the query embedding. `top_k` sets how many neighbors to request and falls back to `10` when it is omitted, zero, or not a number. `score_threshold` is optional and defaults to `0.0`.

A successful call returns a list of `{id, distance}` objects, one per neighbor, in the order Vertex AI returned them. Failures are not raised: a disconnected index endpoint or an error from the Vertex AI call comes back as a one-item list holding a single `error` key, so an agent should check for that key before treating the result as neighbors. A failed call is one sentence that names the cause and the field to fix (a refused key, permission denied, could not reach Google, a rate limit). Those sentences are fixed wording, with one exception: a permission denial adds Google's own message in parentheses when Google gives one, since it says why (an API not enabled, a missing role). A 4xx that is none of those carries Google's own message after its status, and an error raised locally before Google answers carries its own message. Any such message is sanitized to one line of at most 300 characters with no URL, host or key; a 5xx and every other cause never show the SDK's text, which goes to the run log.

`score_threshold` is applied by the node after Vertex AI answers, and only when the value is greater than zero — a zero or negative threshold filters nothing. Neighbors whose `distance` is below the threshold are dropped, which assumes similarity semantics where a higher number is a better match, such as an index built with `DOT_PRODUCT_DISTANCE`. It is wrong for a distance metric such as `SQUARED_L2_DISTANCE`, where a lower number is the better match and thresholding this way discards the closest results. Because the filter runs locally on the `top_k` neighbors Vertex AI already returned, a threshold can return fewer than `top_k` results and never more.

## Configuration

Choose the node's Google connection (see Authentication) and point the node at one deployed index: the region it lives in, the index endpoint, and the deployed index on that endpoint. Those three are the whole configuration: there is a single profile and nothing else to choose. The project is not a node setting: it is the connection's (see Authentication).

Each of the three is a setting the connection scopes: the connection lists the locations, index endpoints and deployed indexes it allows, and the node may use only those. Each may be left empty, and the node then takes the one value the connection allows for it when the pipeline starts. A start is refused, naming the connection, when the node names a value the connection does not allow ("... does not allow <value>"), or leaves one empty on a connection that allows several ("... allows more than one ...: choose one") or none ("... does not allow any ...").

### Index Endpoint ID and Deployed Index ID

These two identify the exact index the tool queries. The index endpoint is the deployed serving resource; the deployed index ID names one of the indexes deployed onto it, since an endpoint can carry several. Take both from the Vertex AI console rather than guessing: the deployed index ID is not the index's own resource ID. Left empty, each is the one the connection allows.

### Location

The Google Cloud region holding the index endpoint, for example `us-central1` or `europe-west4`. It must match the region the endpoint was created in: a valid endpoint ID looked up in the wrong region simply will not be found. It has no default: left empty, it is the one location the connection allows.

## Authentication

The node takes a **Google connection** (Settings > Agent Connections), named in its config (`"connection": "Google Service account"` by default: the type's standard name then the title of the one mode this node takes), whose credential is **Service account**, the one way of the connection this node takes; a connection that signs in as a person or holds a Gemini API key is refused for it by the server. The connection's **Service account key** is the service account's JSON key file, its whole text as Google downloads it; the same connection serves the Firestore, Cloud Storage and Google Workspace nodes, so one key is entered once, and this node does not use its acting user or its Cloud Storage endpoint. The node holds no key of its own: it fetches the connection's key when the pipeline starts and signs in with it, with the `https://www.googleapis.com/auth/cloud-platform` scope, and a run whose node names no connection is refused at start, naming the node.

The project is the connection's: the index endpoint is looked up in it, so each caller's own connection decides it. It is the connection's **Project ID** when it names one, else the one the key names (its `project_id`), which Google Cloud writes into every key file it gives. Leave the Project ID empty when the index is in the key's own project. Set it when the credentials resolve to a different project than the one holding the index: a service account whose key was made in project A and that holds its Vertex AI roles in project B, where the index endpoint lives, takes a connection whose Project ID is B. The node's Index Endpoint ID is the ID alone, never a full resource name (`projects/<p>/locations/<l>/indexEndpoints/<id>`), which carries a project of its own: the start refuses one with "Vertex AI Vector Search: give the Index Endpoint ID alone (the number), not its full resource name: ...", and the project is set on the connection instead. A Project ID that is not a Google Cloud project ID (6 to 30 lowercase letters, digits and hyphens, starting with a letter and not ending with a hyphen) fails the start with "Vertex AI Vector Search: the Google connection's Project ID (projectId) is not a Google Cloud project ID: ...", and a connection that names no project either way fails with "Vertex AI Vector Search: the Google connection names no Google Cloud project: set its Project ID, or use the key file Google Cloud gave for the service account, which names its project (project_id)".

**Application Default Credentials are no longer supported**: the engine host's own Google identity is not a connection. Create a Google connection with a service account key instead.

The connection reaches every index endpoint the service account can, and the locations, index endpoints and deployed indexes it allows bound what this node may search: grant the service account only the projects and endpoints it needs, with enough IAM to read the index endpoint and query the deployed index.

Saving the node checks the configuration against the schema only; it never contacts Google or builds credentials. The credentials are resolved when the pipeline starts, where a problem is one sentence naming what to fix: "Vertex AI Vector Search: Google refused the service account key: check the connection chosen for this node in Agent Connections" (also for a key that is not a JSON key file), "Vertex AI Vector Search: Google refused the service account's sign-in (invalid_grant): check the key of the connection chosen for this node in Agent Connections, and that this server's clock is right" (Google answers `invalid_grant` for a bad key and for a token dated wrong by a server clock that is off), or "Vertex AI Vector Search: no usable Google credentials: check the service account key of the connection chosen for this node in Agent Connections".

## Limitations

Declared `noremote`: this node runs on the local engine host only and is not available for remote execution. It needs network access to the Vertex AI API and to Google's token endpoint.

## Notes

### Startup checks

Connecting builds the index endpoint handle with the resolved project, region, and credentials passed in directly; the node deliberately avoids `aiplatform.init()`, which would mutate process-global SDK state and affect other nodes in the same runtime. It then lists the endpoint's deployed indexes and fails startup when the configured deployed index ID is not among them, so a wrong ID surfaces at pipeline start instead of as empty search results later: "Vertex AI Vector Search: the deployed index is not on the index endpoint: check the node's Deployed Index ID and Index Endpoint ID". An endpoint that does not exist fails startup as "Vertex AI Vector Search: the index endpoint does not exist: check the node's Index Endpoint ID and Location, and the connection's project (its Project ID, else the one its service account key names)". In configuration-only open mode the node skips connecting entirely.

### Missing dependency

`google-cloud-aiplatform` is imported optionally, and its absence is reported as an explicit `ImportError` when the node starts rather than as a confusing failure on the first tool call.

## Upstream docs

- [Vertex AI Vector Search documentation](https://cloud.google.com/vertex-ai/docs/vector-search/overview)
- [google-cloud-aiplatform Python client](https://cloud.google.com/python/docs/reference/aiplatform/latest)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `location` | `string` | **Location**<br/>The Google Cloud region of the index endpoint, e.g. us-central1. It must be one the node's Google connection allows; left empty, the node takes the one location the connection allows. |  |
| `indexEndpointId` | `string` | **Index Endpoint ID**<br/>The ID of the Vector Search Index Endpoint. It must be one the node's Google connection allows; left empty, the node takes the one index endpoint the connection allows. |  |
| `deployedIndexId` | `string` | **Deployed Index ID**<br/>The ID of the deployed index. It must be one the node's Google connection allows; left empty, the node takes the one deployed index the connection allows. |  |

## Dependencies

- `google-auth` `>=2.23.3`
- `google-cloud-aiplatform` `>=1.40.0`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_vertex_search)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
