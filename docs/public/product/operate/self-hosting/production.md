---
title: Production
description: Guidance for running the RocketRide engine as a production workload. Deployment topology is the load-bearing decision today.
---

# Production

Guidance for running the engine as a production workload. This page grows with
the self-hosting docs; deployment topology is the load-bearing decision today.

## Deployment topology

- **Local**: engine and nodes on the same machine. Zero network latency between
  nodes; API calls to LLM/vector store providers cross the internet normally.
- **Self-hosted**: engine in Docker or Kubernetes, co-located with vector store.
  Reduces vector store latency significantly.
- **Cloud**: managed engine. Best for production — automatic scaling, managed
  auth, no infrastructure to operate.

For high-throughput workloads, run the vector store and embedding service on the
same network as the engine to minimise round-trip latency on the embedding and
upsert steps.

## Signed fetch URLs

The engine signs `/task/fetch` capability JWTs and local-filesystem `FileStore`
download/directory URLs with an HMAC secret and builds those URLs from its base
origin. Cloud storage backends (S3 and Azure Blob) return native presigned/SAS
download URLs directly from the storage provider, so `RR_SIGNING_KEY` and
`RR_BASE_URL` do not control the signer or origin of cloud download URLs.

| Variable         | Effect                                                                                                                                                                                                                                                                                    |
| ---------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `RR_SIGNING_KEY` | HMAC secret (HS256) used to sign and verify `/task/fetch` capability JWTs and local-filesystem `FileStore` URLs. Unset or empty, the engine generates a random ephemeral per-process key at startup and logs a warning — signed links will not survive restarts or validate across replicas. Set a persistent random secret in production and multi-replica deployments (for example `python3 -c 'import secrets; print(secrets.token_urlsafe(48))'`). |
| `RR_BASE_URL`    | Public base URL (`scheme://host[:port]`, no trailing slash) used when minting signed `/task/fetch` and local-filesystem `FileStore` URLs. Unset, the engine derives it from its bind host and port (for example `http://localhost:5565`). Set it to the externally reachable URL whenever the engine runs behind a reverse proxy, TLS terminator, or public hostname. |

## Public pages

An engine that serves a public site builds its page map from the
`publicPages` of published platform apps (see
[Public pages](/guides/apps#public-pages-platform-apps)).

| Variable              | Effect                                                                                                                                                                                                                                                                   |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `RR_APP_URL`          | The public origin, such as `https://cloud.rocketride.ai`: canonical links, absolute sitemap and feed URLs, and a robots.txt that allows crawling. Set it to make published pages indexable. Unset, robots.txt disallows all crawling and the sitemap and llms.txt answer 404, which suits local and staging engines; an engine that serves published pages without it logs a warning once. |
| `RR_PUBLIC_ROOT_APPS` | The app ids allowed to declare pages, separated by commas. Default `rocketride.home`. An id outside the `rocketride` developer namespace never may, even when it is listed.                                                                                              |
| `RR_INDEXNOW_KEY`     | The IndexNow key: 8 to 128 letters, digits and `-`. With an `https://` `RR_APP_URL`, the engine serves it at `/<key>.txt` and, whenever the page map changes, submits the listed pages that changed to IndexNow. Unset or malformed, it serves and submits nothing.      |

## Outbound proxy and CA bundle

Some installs reach the internet only through a corporate proxy, or sit behind a gateway that inspects TLS with its own certificate. You name both once on the server, and the nodes that support the setting send through that proxy and trust that certificate.

> **Coverage is partial in this release.** The setting reaches the nodes listed under *Nodes that take the setting*. Every other node that connects out still connects directly, without the proxy or the operator's CA, and so do the parts listed under *Not covered yet*. Do not rely on the setting to keep all traffic inside the proxy yet.

| Variable              | Meaning |
| --------------------- | ------- |
| `RR_OUTBOUND_PROXY`   | The proxy a covered node's own client sends through: `http://host:port` or `https://host:port`. Put `user:password@` before the host when the proxy asks for a login, and write a password's reserved characters percent-encoded (`!` as `%21`). For an `https://` proxy, the hop to the proxy is verified with the usual roots plus `RR_OUTBOUND_CA_FILE`. |
| `RR_OUTBOUND_CA_FILE` | A PEM file holding one or more CA certificates that clients trust **beside** their usual roots, never in their place: a TLS-inspecting gateway's certificate, or a private CA. Only its certificate blocks are used. A file that also holds a private key is refused. |

Both are optional. Unset, the nodes connect exactly as before.

**Nodes that take the setting.** These nodes build their clients through the shared helpers that apply it. The list is generated from the source, and a test fails when it falls out of date:

<!-- outbound-nodes:begin (generated by scripts/outbound-nodes.py --write) -->
76 nodes: `accessibility_describe`, `aparavi_aql`, `authoritative_overlay`, `cloud_tts`, `db_clickhouse`, `db_hotdata`, `db_mysql`, `db_postgres`, `embedding_openai`, `graph_arango`, `graph_falkordb`, `graph_hydradb`, `graph_neo4j`, `image_orient`, `landing_ai`, `llamaparse`, `llm_anthropic`, `llm_baidu_qianfan`, `llm_bedrock`, `llm_deepseek`, `llm_gemini`, `llm_glm`, `llm_gmi_cloud`, `llm_kimi`, `llm_minimax`, `llm_mistral`, `llm_ollama`, `llm_openai`, `llm_openai_api`, `llm_perplexity`, `llm_qwen`, `llm_vision_gemini`, `llm_vision_mistral`, `llm_vision_ollama`, `llm_vision_openai`, `llm_xai`, `reducto`, `rerank_cohere`, `search_exa`, `store_astra`, `store_atlas`, `store_chroma`, `store_elasticsearch`, `store_milvus`, `store_pinecone`, `store_postgres`, `store_qdrant`, `store_weaviate`, `telegram`, `tool_apify`, `tool_bland_ai`, `tool_cognee`, `tool_crustdata`, `tool_deepl`, `tool_exa_search`, `tool_firecrawl`, `tool_gcs`, `tool_github`, `tool_gohighlevel`, `tool_google_workspace`, `tool_guild`, `tool_http_request`, `tool_masky`, `tool_mcp_client`, `tool_mem0`, `tool_microsoft_365`, `tool_n8n`, `tool_notion`, `tool_oura`, `tool_pipedrive`, `tool_redis`, `tool_slack`, `tool_tavily`, `tool_v0`, `tool_xtrace_memory`, `twelvelabs`.
<!-- outbound-nodes:end -->

A listed node builds its clients through the helpers. Most take both the proxy and the CA. These take the CA only and connect directly, past the proxy:

- The database, graph and cache connectors `db_clickhouse`, `db_mysql`, `db_postgres`, `graph_falkordb`, `graph_neo4j`, `store_atlas`, `store_postgres` and `tool_redis`: their protocols do not go through an HTTP proxy.
- `store_milvus`: its gRPC channel takes no proxy.
- `store_elasticsearch`: its Elasticsearch and OpenSearch clients are given the trust roots, never a proxy.
- The HTTP Request tool, `tool_http_request`: its calls go through its own DNS-pinned session, which trusts the operator's CA (and an HTTP API connection's) but takes no proxy.

Three take part of the setting. `store_weaviate` sends its REST calls through the proxy, trusting its client's usual roots rather than the CA, and its gRPC calls directly, trusting the CA. `tool_google_workspace` sends its Google API calls through an `http://` proxy (when PySocks is installed) and directly past an `https://` one. Its broker token refresh takes both; a refresh with the account's own OAuth client or a service account goes the way of the API calls. `tool_apify` sends through the proxy; its SDK's HTTP client takes no custom CA, so the operator's certificates do not apply to it.

A library inside a listed node that opens connections with a transport of its own can still go direct (see *Not covered yet*). The node lint refuses a proxy, trust roots or certificate checking written by hand in the forms it reads (a client's keywords, a context's attributes, a root-creating call through the file's imports). It cannot see every spelling: a value or function reached through a name bound at run time, or a relative import, can pass it.

The Git tool (`tool_git`) is not listed though it imports the helpers: its clones and fetches go through libgit2, which takes neither the proxy nor the CA. Only the check it makes before handing a Git connection's token to libgit2 goes through the helpers.

The clients built on Python's `urllib` (the Microsoft 365 nodes, the Google Workspace broker token refresh and the image orientation model download) take an `https://` proxy too. They open TLS to the proxy, verified with the usual roots plus `RR_OUTBOUND_CA_FILE`, send the tunnel request and the proxy's login inside it, and then open the target's TLS through the tunnel. A proxy whose certificate neither the usual roots nor `RR_OUTBOUND_CA_FILE` trusts is refused, naming `RR_OUTBOUND_CA_FILE`, before anything is sent. Before this release these clients connected directly with an `https://` proxy and logged a warning.

**The pipelines' environment.** The server passes these variables from its own environment to pipeline processes: `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`, `FTP_PROXY`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE`.

- A node's own HTTP client ignores them: it is built not to read the environment.
- A library that reads the environment itself can still follow them. Examples are the AWS SDK, gRPC's default roots, and Python's `urllib`.
- To steer the nodes' own clients, use `RR_OUTBOUND_PROXY` and `RR_OUTBOUND_CA_FILE`.

**The database doors.** The server's managed database tools (and an agent's database login) verify the database's certificate against the system's roots plus `RR_OUTBOUND_CA_FILE`'s certificates, the same file the nodes' clients trust. No other variable adds to that trust: `RR_EGRESS_CA_BUNDLE`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, `AWS_CA_BUNDLE` and `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` are not read there. Put the certificates any of them named in `RR_OUTBOUND_CA_FILE`'s file.

**What stops the start.** The server checks both variables when it starts, and refuses to start, naming the variable, when:

- the proxy is not an `http` or `https` URL with a host and a port from 1 to 65535, or has a path;
- the CA file cannot be read, holds a private key, holds no PEM certificate, holds one that does not load, or holds more than 256 KiB of certificates.

The message never repeats the value. The proxy's password is never written to a log line, an error, a status reply or a task file.

**How the setting reaches a pipeline.** Each pipeline process is started with the same two variables in its own environment and reads them as the server does, under every runtime. Under `--runtime=docker` and `--runtime=k8s` the CA file is copied into the task with its task file, owned by the user the task runs as, so the path the variable names inside the task is the runtime's own; you set the path once, on the server. Only the server needs to read your file: it may be readable by the server's user alone. A relative path is read against the directory the server was started in, and a symbolic link is followed to its file, once, as the server starts.

**Not covered yet:**

- the nodes outside the list above;
- the server's own outbound calls: OAuth token exchange, the cloud database provisioner and model downloads;
- the proxy, for the C++ connectors. Azure Blob and the S3-compatible object store trust `RR_OUTBOUND_CA_FILE` beside their usual roots, but connect directly, not through `RR_OUTBOUND_PROXY`. On Windows the S3-compatible object store does not read the CA file: it trusts the Windows certificate store, so install a private CA there. The SharePoint connector takes neither the proxy nor the CA file;
- the proxy, for the database connectors (`db_mysql`, `db_postgres`), which take the CA file only;
- libraries that build their own transport with no proxy setting, such as some gRPC clients (Milvus, Weaviate, Firestore). Their traffic goes direct, not through the proxy;
- `tool_daytona`: its SDK's `DaytonaConfig` has no proxy or TLS field and builds its own API client; `tool_tenki`: its data-plane channel is built inside the SDK, past where the node's control-plane setup can reach it; `tool_vertex_search`: `google-cloud-aiplatform` builds its own transport. None has a hook the node can give either setting to.

## Related

- [Self-hosting overview](/operate/self-hosting): install and run the engine.
- [Security](/operate/security): credentials, ports, and TLS before you expose anything.
- [Performance](/guides/performance): tuning levers inside the pipeline.
