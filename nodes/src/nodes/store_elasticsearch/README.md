# store_elasticsearch

A RocketRide store node that indexes text or embedded document chunks in Elasticsearch or OpenSearch and retrieves them through pipeline lanes.

## About Elasticsearch and OpenSearch

Elasticsearch and OpenSearch are search backends that index text and can search embedding vectors. This directory provides a RocketRide service for each backend, choosing one from configuration at runtime. Both services can use either text-index or vector-store mode, but their deployment and index-management behavior is not interchangeable.

## What it does

This directory provides two services: Elasticsearch and OpenSearch. Both ingest raw text for BM25-style index search or embedded documents for vector retrieval, then emit matching text, documents, or answers for incoming questions. Elasticsearch also supports a `questions` → `questions` lane for retrieved-context enrichment; OpenSearch does not declare that lane.

Pick this node when Elasticsearch or OpenSearch is already the searchable index for your pipeline, especially when the same lane layout must support either keyword or embedding retrieval. Choose a dedicated vector-store sibling when its database is where your vectors belong and you do not need the dual-mode search behavior.

In **index mode**, use the `text` lane for raw text and queries run BM25-style matching. In **vector-store mode**, use the `documents` lane after an embedding node. Changing mode changes how the inputs are handled; it is not merely a different ranking option on one index.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `text` | — | Ingest raw text for index mode. |
| `documents` | — | Ingest embedded documents for vector-store mode. |
| `questions` | `text` | Emit matching text. |
| `questions` | `documents` | Emit matching documents. |
| `questions` | `answers` | Emit matching content as answers. |
| `questions` | `questions` | Enrich the question with matching documents for the Elasticsearch service. |

## Profiles

The directory registers two backends and each keeps its own default. The
Elasticsearch service's profiles are its deployment types, and it defaults
to **Self-managed Elasticsearch** (`self-managed`). The OpenSearch service
has no deployment choice: its profiles are the three values of its
**Authentication** selector, and it defaults to **Basic authentication**
(`basic`). Both defaults are marked below; which one applies depends on the
service you added to the pipeline. The Mode column is the store mode each
service starts in.

| Profile | Backend | Mode |
| --- | --- | --- |
| Self-managed Elasticsearch **(default)** | Elasticsearch | Vector store |
| Elastic Cloud Hosted | Elasticsearch | Vector store |
| Elastic Cloud Serverless | Elasticsearch | Vector store |
| Basic authentication **(default)** | OpenSearch | Index |
| No authentication | OpenSearch | Index |
| OpenSearch connection | OpenSearch | Index |

## Configuration

Select the service and deployment profile before choosing the index or collection and search mode. Elasticsearch and OpenSearch have separate connection fields and separate index implementations, even though both expose the same core input lanes. Set the mode and index deliberately before first ingest; otherwise data can be written to an index with mappings intended for the other mode.

### Elasticsearch

The Elasticsearch profiles are self-managed, cloud-hosted, and cloud-serverless. Self-managed takes the cluster's **Host** and **Port** (`localhost:9200` by default) and sends no key; keep it for a local or independently hosted cluster. The two Elastic Cloud profiles take no host, port or key: the node reaches the deployment on its **Elasticsearch connection** (see [Authentication](#authentication)), whose URL names the deployment and its port. Pick the profile that matches the deployment; the two cloud profiles behave the same.

The index name defaults to `rocketride` and must be 1–255 lowercase letters, digits, `.`, `_`, or `-`. Slashes and spaces are invalid. On the two Elastic Cloud profiles it must also start with a letter or a digit: the connection reaches no hidden or system index (a name starting with `.`). Saving the node never contacts the server: a save checks the settings' shape and warns about a bad index name or a zero port (and, for OpenSearch, an empty host, a bad collection name, basic authentication with no username, or a password that is an unfilled reference).

When the node starts, it makes one `info()` call to the server, a single attempt with no retries that gives up after 10 seconds (the Elasticsearch store's own calls wait up to 60). The start stops only when that call cannot succeed for any later call either. On the self-managed profile Elasticsearch reports "Elasticsearch: could not reach Elasticsearch (unreachable): check the node's Host and Port" (`timed out` or `TLS refused` in place of `unreachable`), and a server that wants a key as "Elasticsearch: Elasticsearch refused the key: check the node's Deployment Type" (the profile sends none). On an Elastic Cloud profile the same failures end "check the node's Elasticsearch connection", and a call the egress proxy refuses is reported as "Elasticsearch: the egress proxy refused the request (<the proxy's reason>): check the node's Elasticsearch connection". OpenSearch reports "OpenSearch: could not reach OpenSearch (unreachable): check the node's Host" and "OpenSearch: OpenSearch refused the sign-in: check the node's Username and Password" ("... check the node's Authentication" when it is `none`). Any other answer means the server is there and the node starts: a key limited to its index gets a 403 on `info()` because it lacks the cluster `monitor` privilege, and it still starts and works.

### Elasticsearch Store Mode and retrieval

Elasticsearch starts in vector-store mode. Turn **Store Mode** off to ingest and search raw text instead. In index mode, documents arriving on the `documents` lane are ignored; use `text`. In vector-store mode, documents must contain embeddings, and semantic questions need an embedding as well. If a pipeline appears to accept input but returns no results, first verify that its lane matches the selected mode.

The Elasticsearch vector store uses a dense-vector mapping, and its similarity defaults to cosine. Use another supported similarity only when the stored embedding model calls for it; an existing vector index should not be treated as metric-agnostic. The standard retrieval-score setting is the cutoff for semantic results: raise it when unrelated chunks contaminate context and lower it when recall is too sparse.

### Retrieval Score

The retrieval-score control is meaningful only for vector-store retrieval. Start with the default when bringing up a new embedding corpus, then raise it if the documents injected into an answer are merely adjacent in topic rather than useful context. Lower it when a precise question has no supporting chunks, but check the embedding model and index dimension first—threshold changes cannot make incompatible vectors comparable.

Tune the score after testing queries that represent the vocabulary and specificity of the actual pipeline. Text-index matches use the BM25-style path instead, so changing this field will not repair unexpectedly broad or narrow keyword results. Use the match operator and phrase controls for that job.

### Elasticsearch text search behavior

Enable **Customize Indexing Search Behavior** only when the default broad matching needs refinement. `or` is the default and is useful for recall; `and` requires all terms when queries are returning too much; `exact` performs phrase matching. **Slop** applies only to `exact` and defaults to `0`; increase it when the same phrase is expected with intervening words.

Enable contextual snippets when downstream consumers need just the matching passage instead of the full stored text. The default snippet size is 250 characters; increase it for more surrounding context and reduce it to keep answer payloads focused. These choices alter searching only, so they can be adjusted between runs without re-ingesting the text index.

The node scans every matching text hit in batches of 500 with a one-minute scroll context. That favors a pipeline which intentionally processes the complete matching set rather than a small top-k result page. Constrain the query or select a more specific index when a broad keyword search would make that full result set too large for downstream processing.

### OpenSearch

OpenSearch uses the configured host, collection, and the **Authentication** choice: `basic` (the default) sends the configured username and password, `none` sends no credentials. The service starts in index mode, unlike Elasticsearch's vector-store default. The collection defaults to `rocketride` and allows lowercase letters, numbers, and underscores. Choose a new collection before switching a production workload between modes, rather than relying on a common name to be safe for both mappings.

When **Authentication** is `basic`, a host without a scheme gets `http://`, then an `http://` URL is upgraded to `https://`. The client disables certificate verification on every connection, whichever authentication is chosen. This accommodates self-managed clusters with self-signed certificates, but it means the host and the authentication choice jointly determine the connection—not just the text entered in **Host**.

### OpenSearch Store Mode, embedding dimension, and score

Turn **Store Mode** on to create and use an OpenSearch vector index. **Embedding Dimension** is required in that mode and defaults to `768`; it must match every vector you send. A missing, non-numeric, or wrong-sized question embedding is skipped rather than searched, and a document without an embedding is skipped rather than indexed. If a vector query produces nothing without an error, compare the model dimension to this setting first.

**Retrieval Score** defaults to `0.5` and filters lower-scoring OpenSearch vector hits. Raise it for a more precise context window, or lower it when useful matches are missing. The same optional index-search controls—match operator, slop, and contextual snippets—apply only when index mode is active; do not expect them to tune k-NN ranking.

OpenSearch verifies the existing vector mapping before using it. If the index is not a `knn_vector` index or its dimension differs, the implementation deletes and recreates the index. Treat an embedding-dimension change as destructive for that index: use a new collection name when preserving existing data matters.

### OpenSearch text search behavior

With **Store Mode** off, raw `text` input creates a text mapping when the collection does not already exist, and questions use the shared BM25-style search path. Configure match operator, phrase slop, and snippets for the query shape rather than the ingest shape: none of these fields changes how the text is indexed. This makes them safe controls to experiment with between pipeline runs.

The OpenSearch text path emits every matching hit it scans, as answers, text, and documents when the corresponding listeners exist. If a large result set is surprising, narrow the query or use a more restrictive match operator; the node is not limiting text hits to the ten k-NN neighbors used by the vector path.

## Authentication

Self-managed Elasticsearch supplies no credentials to its client configuration and takes no connection. OpenSearch uses the configured username and password when **Authentication** is `basic`, its default; the connection normalizes the host to HTTPS in that case. With OpenSearch **Authentication** set to `none`, the implementation passes no username or password to the client. With OpenSearch **Authentication** set to `connection`, the node reaches the cluster on its OpenSearch connection (below) and holds no host, username or password.

### Elasticsearch connection (Elastic Cloud profiles)

On the **Elastic Cloud Hosted** and **Elastic Cloud Serverless** profiles the node's configuration names no host, port or key. It declares that it needs an **Elasticsearch connection**: a keyring entry that holds

| Field    | What it is                                                                                                                                                                                                                      |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `url`    | The deployment's Elasticsearch endpoint, with `https://` and its port: `https://<deployment>.es.<region>.<provider>.cloud.es.io:9243` for a Hosted deployment on its usual port, `https://<project>.es.<region>.<provider>.elastic.cloud` for Serverless (443). A URL with no port goes to 443 |
| `apikey` | The API key (secret): the **Encoded** value Kibana shows when the key is created, sent as `Authorization: ApiKey <value>`                                                                                                        |

Connections are added under **Settings › Agent Connections**. A connection belongs to one level: a person, a team or the workspace. Each level chooses, per node of an agent, one of its own connections; a run uses the person's own choice, else their home team's, else the workspace's. A run with no choice for this node does not start: the refusal names the node. A node on the self-managed profile is never asked for one.

The API key is the connection's, kept encrypted in the server's keyring. The node never sees it: the node's client sends its requests to the egress proxy with a label naming the run and the node, and the proxy writes the key into `Authorization` on the way out. The proxy lets through only the calls this node makes: the cluster's root (the start check), an index checked, created and deleted (the node deletes an index it finds corrupt), its documents counted, searched, indexed, updated and deleted by query, and bulk writes and scrolled searches. Anything else (cluster settings, security, snapshots, another index's mapping) is refused before it leaves the server. A call that names an index in its path names one (never a wildcard, a list, `_all`, or a hidden or system index), but the proxy does not read request bodies, so this is not a limit to one index:

- A bulk write (`PUT /_bulk`) names its indices in its body. Through it a node can write, delete and read back by id (an update that returns `_source`) in any index the API key can write, hidden and system indices included.
- A scroll's next page and its clear (`/_search/scroll`) name no index; a clear's body can name every scroll (`_all`).
- A search's body can read documents of another index the key can read (a terms lookup, `more_like_this`, `percolate`, an indexed shape), although its path names one index.

So the connection reaches every index the API key can: give the key a role descriptor that names only the node's index. The connection's **Test** asks `GET /_security/_authenticate`, which any valid key may call.

A pipe saved with an Elastic Cloud profile before the node took a connection converts when it is opened, validated, started or published: its API key is dropped, with a notice that names nothing of it, and its host and port are dropped with a notice naming each, so you can make the connection for that deployment. A Hosted pipe that kept the default port reached the deployment on 9243: put `:9243` in the connection's URL. A self-managed pipe keeps its host and port.

The node no longer reads `ROCKETRIDE_ELASTICSEARCH_APIKEY`. A pipe whose API key was `${ROCKETRIDE_ELASTICSEARCH_APIKEY}` (from a `.env` or an account variable) loses it on conversion, and the conversion's notice for its deployment names the variable: put that key on the Elasticsearch connection.

What changes on the Elastic Cloud profiles: an index whose name starts with `.` can no longer be reached (Elasticsearch reserves such names for hidden and system indices). On every profile the node's tile shows the deployment type instead of the host and port. Everything else the node did, it still does.

### OpenSearch connection (the `connection` authentication)

Basic authentication and no authentication work exactly as they always did: the node's own **Host**, **Username** and **Password** (which may still come from `ROCKETRIDE_OPENSEARCH_PASSWORD`), the host upgraded to HTTPS with basic authentication, and the server's certificate not checked. A third **Authentication** value, **OpenSearch connection** (`connection`), reaches the cluster on a connection instead. In that mode the node's configuration holds no cluster, user name or password (its **Host** is not read), and it declares that it needs an **OpenSearch connection**: a keyring entry that holds

| Field           | What it is                                                                                                                                                         |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `url`           | The cluster's URL with `https://` and its port: `https://search.example.internal:9200` for a self-managed cluster on its usual port. A URL with no port goes to 443 |
| `username`      | The internal user the node signs in as (`admin` by default)                                                                                                        |
| `password`      | That user's password (secret), sent with the user name as `Authorization: Basic`                                                                                    |
| `caCertificate` | Optional: the PEM certificate of the CA that issued the cluster's certificate, for a private CA or a self-signed certificate (the demo configuration's `root-ca.pem`) |

Connections are added under **Settings › Agent Connections**, and each level (a person, a team, the workspace) chooses one for the node, as for the Elasticsearch connection above. A node in basic or no authentication is never asked for one.

The password is the connection's, kept encrypted in the server's keyring. The node never sees it: the node's client sends its requests to the egress proxy with a label naming the run and the node, and the proxy writes `Authorization: Basic` on the way out. The proxy lets through only the calls this node makes: the cluster's root (the start check), an index checked, created and deleted (the vector path recreates an index whose mapping is not its vector mapping) and its mapping read, its documents searched (a vector search, a scrolled text search) and indexed (with a generated id, or by a vector document's id), and a scroll's next page and clear. No bulk call, cluster setting, security call, snapshot or other index's mapping goes out. A call that names an index in its path names one (never a wildcard, a list, `_all`, or a hidden or system index), but a scroll's next page and clear name no index, and a search's body can read documents of another index the user can read (a terms lookup, `more_like_this`, `percolate`). So the connection reaches every index its user can: give the user a role that names only the node's collection. The connection's **Test** asks `GET /_plugins/_security/authinfo`, which any user that signs in may call (`GET /` needs the cluster monitor permission, which a role limited to one index lacks).

On the start, the connection mode reports "OpenSearch: could not reach OpenSearch (unreachable): check the node's OpenSearch connection", "OpenSearch: OpenSearch refused the sign-in: check the node's OpenSearch connection" for a wrong user name or password, and "OpenSearch: the egress proxy refused the request (<the proxy's reason>): check the node's OpenSearch connection" for a call the egress proxy refuses.

What the connection mode does differently from basic authentication: the proxy checks the cluster's certificate (give the connection the cluster's CA when it is private or self-signed; the certificate check cannot be turned off for a connection whose password travels); the connection's URL is used as given (an `http://` URL is not upgraded); a collection whose name starts with `.` cannot be reached (hidden and system indices), and a save warns about one. Saved pipes are unchanged: nothing is dropped or converted, and a pipe stays in the authentication it was saved with.

## Notes

### Index-mode output behavior

In index mode, the node writes text from the `text` lane and searches it with BM25-style queries. Text search scans all matching results in batches of 500 using a one-minute scroll window, instead of returning only an initial page. Each result can be emitted as an answer, text, and document; with highlighting enabled, the highlighted fragments are emitted in place of the full content.

The `questions` → `questions` lane belongs only to the Elasticsearch service. Do not wire downstream behavior that depends on that enrichment lane when the configured service is OpenSearch, even though both services can emit text, documents, and answers.

In both backends, a highlighted text result replaces the otherwise emitted full content with each returned fragment. This is useful for prompt-sized evidence windows, but it also means a downstream consumer needing the whole source should leave snippets off or retrieve the source through a different flow.

### Vector ingestion and lifecycle

For OpenSearch vector ingest, an application document ID is built from `objectId` and `chunkId`, so writing the same pair updates that record. The vector mapping uses a k-NN field with an HNSW/FAISS cosine setup. Elasticsearch uses its document-store implementation, which batches writes at 500 actions or its payload limit, supports soft deletion through `meta.isDeleted`, and permanently removes matching object IDs with a delete-by-query operation.

The OpenSearch vector path does not silently coerce a bad question vector into a compatible query. It skips missing, non-numeric, or wrong-dimensional vectors, then applies the score threshold to the ten returned k-NN hits. That behavior protects the index from invalid input but can look like an empty retrieval result; confirm the embedding before reducing the score.

Elasticsearch can reconstruct a stored object by fetching chunk ranges in chunk-ID order. That render path is Elasticsearch-only; the OpenSearch service does not implement the equivalent object rendering path in this node.

### Mode-switching checklist

Before switching a pipeline, confirm the selected backend, mode, index name, and—when using OpenSearch vectors—embedding dimension. Then send data on the correct input lane: `text` for index mode or embedded `documents` for vector mode. This avoids the two silent skips in the implementation: document-lane input in index mode and invalid OpenSearch vector input in vector mode.

For a destructive migration, use a new OpenSearch collection name and ingest the new vectors before retiring the old one. Reusing a collection while changing its dimension gives the node a reason to delete and recreate its vector index, which removes the existing indexed data.

## Upstream docs

- [Elasticsearch documentation](https://www.elastic.co/guide/index.html)
- [OpenSearch documentation](https://docs.opensearch.org/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### Elasticsearch (`services.elasticsearch.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `elasticsearch.index` | `string` | **Index Name / Collection Name**<br/>Enter the name of the Elasticsearch index | `"rocketride"` |
| `elasticsearch.index_label` | `object` | **Index Mode** |  |
| `elasticsearch.matchOperator` | `string` | **Match Operator**<br/>Controls how multiple query terms are matched: 'or' (default) matches documents containing ANY of the query terms, 'and' matches documents containing ALL of the query terms, 'exact' requires the exact phrase to appear in order (phrase matching). | `"or"` |
| `elasticsearch.profile` | `string` | **Deployment Type**<br/>Connect to... | `"self-managed"` |
| `elasticsearch.provider` | `string` |  | const: `"elasticsearch"` |
| `elasticsearch.search` | `boolean` | **Customize Indexing Search Behavior**<br/>Customize the search behavior of the index. This option does not affect the ingestion and creation of the index. You can switch between behaviors when searching between pipeline runs. | `false` |
| `elasticsearch.search.exact.slop` | `number` | **Slop**<br/>The number of words to allow between terms when exact phrase search is enabled. | `0` |
| `elasticsearch.search.highlight` | `boolean` | **Return contextual snippets**<br/>Use the unified highlighter to return snippets around matches. | `false` |
| `elasticsearch.search.highlight.fragment_size` | `number` | **Snippet size (characters)**<br/>Maximum characters in the returned highlight snippet (context window) per hit. | `250` |
| `elasticsearch.store_enabled` | `boolean` | **Store**<br/>Enable document storage | `true` |
| `elasticsearch.store_mode` | `boolean` | **Store Mode**<br/>Toggle between index (text search) and vector store (semantic search). | `true` |
| `elasticsearch.type` | `string` | **Type**<br/>Elasticsearch operation type | `"vector_database"` |
| `elasticsearch.vstore_label` | `object` | **Vector Store Mode** |  |
| `vector.cloud.host` |  | Enter the Elastic Cloud host URL e.g. <your-deployment-id>.es.<region>.cloud.es.io |  |
| `vector.cloud.port` |  |  | `9243` |
| `vector.index` | `string` | **Index Name / Collection Name**<br/>Enter the name of the Elasticsearch index (must be lowercase) | `"rocketride"` |
| `vector.local.host` |  |  | `"localhost"` |
| `vector.local.port` |  |  | `9200` |

### OpenSearch (`services.opensearch.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `opensearch.auth.enabled` | `boolean` | **Use basic auth**<br/>Enable basic authentication when connecting. | `true` |
| `opensearch.auth.password` | `string` | **Password** | `""` |
| `opensearch.auth.username` | `string` | **Username** | `"admin"` |
| `opensearch.collection` | `string` | **Collection**<br/>The name of the collection to use for the OpenSearch index. Only lowercase letters, numbers, and underscores are allowed. | `"rocketride"` |
| `opensearch.dim` | `integer` | **Embedding Dimension**<br/>Required in vector store mode; dimension of embedding vectors. | `768` |
| `opensearch.host` | `string` | **Host**<br/>Localhost URL for OpenSearch. | `"http://localhost:9200"` |
| `opensearch.index_label` | `object` | **Index Mode** |  |
| `opensearch.matchOperator` | `string` | **Match Operator**<br/>Controls how multiple query terms are matched: 'or' (default) matches documents containing ANY of the query terms, 'and' matches documents containing ALL of the query terms, 'exact' requires the exact phrase to appear in order (phrase matching). | `"or"` |
| `opensearch.mode` | `boolean` | **Store Mode**<br/>Toggle between index and vector store. | `false` |
| `opensearch.provider` | `string` |  | const: `"opensearch"` |
| `opensearch.score` | `number` | **Retrieval Score**<br/>Minimum retrieval score for vector stores | `0.5` |
| `opensearch.search` | `boolean` | **Customize Indexing Search Behavior**<br/>Customize the search behavior of the index. This option does not affect the ingestion and creation of the index. You can switch between behaviors when searching between pipeline runs. | `false` |
| `opensearch.search.exact.slop` | `number` | **Slop**<br/>The number of words to allow between terms when exact phrase search is enabled. | `0` |
| `opensearch.search.highlight` | `boolean` | **Return contextual snippets**<br/>Use the unified highlighter to return snippets around matches. | `false` |
| `opensearch.search.highlight.fragment_size` | `number` | **Snippet size (characters)**<br/>Maximum characters in the returned highlight snippet (context window) per hit. | `250` |
| `opensearch.vstore_label` | `object` | **Vector Store Mode** |  |

## Dependencies

- `elasticsearch` `>=8.0.0,<9.0.0`
- `opensearch-py` `==3.2.0`
- `numpy`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/store_elasticsearch)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
