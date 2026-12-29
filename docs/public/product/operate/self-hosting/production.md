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

## Run agents with Docker Compose

This runs RocketRide agents on a machine you control: one engine container, two volumes, your connections and your clients. Kubernetes has its [own page](/operate/self-hosting/kubernetes).

Save this as `compose.yaml` next to an `.env` file that holds `RR_APIKEY`, the engine's key (a long random value that starts with `rr_`). Do not put the engine's key in `.env` as `ROCKETRIDE_APIKEY`: that name belongs to clients, and an engine that has it without `RR_APIKEY` refuses to start. Pin the version tag you run instead of `latest`:

```yaml
services:
  engine:
    image: ghcr.io/rocketride-org/rocketride-engine:<version>
    platform: linux/amd64
    stdin_open: true
    ports:
      - '127.0.0.1:5565:5565'
    volumes:
      - rocketride-data:/opt/data
      - rocketride-home:/home/rocketride
    env_file: .env
    restart: unless-stopped

volumes:
  rocketride-data:
  rocketride-home:
```

```bash
docker compose up -d
docker compose ps
curl http://localhost:5565/version
```

`/version` needs no key and answers `{"status":"OK","data":{"version":"<version>","hash":"...","stamp":"..."}}`. The image is `linux/amd64` only and runs as a non-root user (uid 1000); see [Run the Engine in Docker](/operate/self-hosting/docker) for the image details.

### Volumes and backups

- `/opt/data` holds the engine's runtime data. The engine checks at start that uid 1000 can write to it and refuses to start if it cannot.
- `/home/rocketride` holds `.rocketlib`: the file store (`store/`: deploy versions, their history, schedules and run logs) and the saved connections (`credentials.json` and `credentials.key`, the key that opens them). Without this volume all of it is lost when the container is recreated.

Back up both volumes and your `.pipe` files, and restore both volumes together. Back up `credentials.key` with `credentials.json`: without the key the connections and sealed run-log values cannot be opened. If `.env` sets `RR_STORE_URL`, the file store is in that store, not on the home volume: back it up as well. `docker compose down` followed by `docker compose up -d` keeps named volumes; `docker compose down -v` deletes them and everything in them.

### Keys and exposure

- **Engine key.** Clients send the `RR_APIKEY` value as their own `ROCKETRIDE_APIKEY`. The built-in MCP server at `/mcp` accepts only keys that start with `rr_`. An engine without `RR_APIKEY` starts only when it listens on `127.0.0.1` or `localhost`, and then accepts any non-empty key; the image listens on all interfaces, so the container needs `RR_APIKEY`.
- **Model and database keys** are connections. Each node names its connection in its config (`"connection": "Anthropic"`); add a connection by that name in Settings > Agent Connections. A pipeline file holds no key, so keep every `.pipe` file in git. Nothing fills a `${...}` in a pipeline, and no `ROCKETRIDE_*` variable from the engine's environment reaches a pipeline. See [Security](/operate/security).
- **Models.** Hosted providers take their key from a connection. `llm_ollama` reaches an Ollama server by its address and needs no key; [Run agents on local models](/guides/local-models) covers Ollama and llama.cpp.
- **Exposure.** The `127.0.0.1:` prefix keeps the port on the host. To reach the engine from other machines, put TLS and authentication in front of it first. [Security](/operate/security) covers ports and TLS, and [MCP self-hosting](/connect/mcp/http/self-hosting) covers MCP clients on other machines.

### Run and call an agent

With the engine up, start the [example agent](/guides/agent-to-production#the-agent) on the engine host. From another machine, set `ROCKETRIDE_URI` to the engine's address behind your TLS proxy (for example `wss://engine.example.com`):

```bash
export ROCKETRIDE_URI=ws://localhost:5565   # on the engine host; from another machine, your wss:// address
export ROCKETRIDE_APIKEY=rr_your_key   # the RR_APIKEY value from .env
rocketride validate agent.pipe
rocketride start --pipeline ./agent.pipe
```

`start` prints `Pipeline started.` and the run's control id after `Token:`. It sends no question. To ask the run a question, call `chat()` from an SDK, as [Take an Agent to Production](/guides/agent-to-production#3-call-it-from-code) does, or send data over HTTP as [Run RocketRide with curl](/connect/curl) shows. That guide also has the deploy commands.

A run that crashes is not resumed: the work it was doing is lost. The engine of a listener or a scheduled run restarts by itself with backoff, at most 5 times an hour; any other engine starts again on its next request.

### Upgrade the engine

Change the `image` tag in `compose.yaml` to the new version, then pull it and replace the container. The volumes stay:

```bash
docker compose pull
docker compose up -d
curl http://localhost:5565/version
```

Read the [CHANGELOG](https://github.com/rocketride-org/rocketride-server/blob/develop/CHANGELOG.md) first and re-validate your pipelines afterwards. [Upgrade from 3.6](/operate/self-hosting/upgrade-from-3-6) lists the 4.0 changes and the SDK and CLI steps.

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
76 nodes: `accessibility_describe`, `aparavi_aql`, `authoritative_overlay`, `cloud_tts`, `db_clickhouse`, `db_hotdata`, `db_mysql`, `db_postgres`, `embedding_openai`, `generate_gemini`, `graph_arango`, `graph_falkordb`, `graph_hydradb`, `graph_neo4j`, `image_generate_openai`, `image_orient`, `landing_ai`, `llamaparse`, `llm_anthropic`, `llm_baidu_qianfan`, `llm_deepseek`, `llm_gemini`, `llm_glm`, `llm_gmi_cloud`, `llm_kimi`, `llm_minimax`, `llm_mistral`, `llm_ollama`, `llm_openai`, `llm_openai_api`, `llm_perplexity`, `llm_qwen`, `llm_vision_gemini`, `llm_vision_mistral`, `llm_vision_ollama`, `llm_vision_openai`, `llm_xai`, `reducto`, `rerank_cohere`, `search_exa`, `store_astra`, `store_atlas`, `store_chroma`, `store_elasticsearch`, `store_milvus`, `store_postgres`, `store_qdrant`, `store_weaviate`, `telegram`, `tool_bland_ai`, `tool_brightdata`, `tool_cognee`, `tool_crustdata`, `tool_deepl`, `tool_exa_search`, `tool_firecrawl`, `tool_gcs`, `tool_github`, `tool_gohighlevel`, `tool_google_workspace`, `tool_guild`, `tool_http_request`, `tool_masky`, `tool_mcp_client`, `tool_mem0`, `tool_microsoft_365`, `tool_n8n`, `tool_notion`, `tool_oura`, `tool_pipedrive`, `tool_redis`, `tool_slack`, `tool_tavily`, `tool_v0`, `tool_xtrace_memory`, `twelvelabs`.
<!-- outbound-nodes:end -->

A listed node builds its clients through the helpers. Most take both the proxy and the CA. These take the CA only and connect directly, past the proxy:

- The database, graph and cache connectors `db_clickhouse`, `db_mysql`, `db_postgres`, `graph_falkordb`, `graph_neo4j`, `store_atlas`, `store_postgres` and `tool_redis`: their protocols do not go through an HTTP proxy.
- `store_milvus`: its gRPC channel takes no proxy.
- `store_elasticsearch`: its Elasticsearch and OpenSearch clients are given the trust roots, never a proxy.
- The HTTP Request tool, `tool_http_request`: its calls go through its own DNS-pinned session, which trusts the operator's CA (and an HTTP API connection's) but takes no proxy.

Two take part of the setting. `store_weaviate` sends its REST calls through the proxy, trusting its client's usual roots rather than the CA, and its gRPC calls directly, trusting the CA. `tool_google_workspace` sends its Google API calls through an `http://` proxy (when PySocks is installed) and directly past an `https://` one. Its broker token refresh takes both; a refresh with the account's own OAuth client or a service account goes the way of the API calls.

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
- libraries that build their own transport with no proxy setting, such as some gRPC clients (Milvus, Weaviate, Firestore) and the AWS SDK where a node does not pass its settings in. Their traffic goes direct, not through the proxy.

## Related

- [Self-hosting overview](/operate/self-hosting): install and run the engine.
- [Security](/operate/security): credentials, ports, and TLS before you expose anything.
- [Performance](/guides/performance): tuning levers inside the pipeline.
- [Take an Agent to Production](/guides/agent-to-production): deploy, roll back and observe an agent.
