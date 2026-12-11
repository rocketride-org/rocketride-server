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

## Download link signing key

On the default filesystem store, the engine signs the download and streaming
links it hands out (`/task/fetch` URLs) with `RR_SIGNING_KEY`:

- Without the variable, or with it empty, the engine signs with a random key
  it makes at startup. A link works until it expires (at most an hour) or
  the engine restarts, whichever comes first.
- To keep links working across restarts, set a random value of at least
  32 bytes, for example
  `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Store it the
  way you store provider credentials.
- A value that is shorter, only spaces or not valid UTF-8 stops the engine
  at startup with an error that names the variable. A set key does not make
  a link last longer than its expiry.
- Every engine that shares a store needs the same key, or a link one engine
  signed fails on the others.
- An S3 store, and an Azure store whose credentials include the account key,
  presign their own links and do not sign with it. A value that is set is
  still checked at startup on every store.
- Pipeline tasks never receive it.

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

> **Coverage is partial in this release.** The setting reaches only the nodes listed under *Nodes covered today*. Every other node still connects directly, without the proxy or the operator's CA, until it is moved onto the setting. Do not rely on the setting to keep traffic inside the proxy yet.

| Variable              | Meaning |
| --------------------- | ------- |
| `RR_OUTBOUND_PROXY`   | The proxy a covered node's own client sends through: `http://host:port` or `https://host:port`. Put `user:password@` before the host when the proxy asks for a login, and write a password's reserved characters percent-encoded (`!` as `%21`). For an `https://` proxy, the hop to the proxy is verified with the usual roots plus `RR_OUTBOUND_CA_FILE`. |
| `RR_OUTBOUND_CA_FILE` | A PEM file holding one or more CA certificates that clients trust **beside** their usual roots, never in their place: a TLS-inspecting gateway's certificate, or a private CA. Only its certificate blocks are used. A file that also holds a private key is refused. |

Both are optional. Unset, the nodes connect exactly as before.

**Nodes covered today.** These nodes build their clients through the shared helpers that apply the setting:

- **Fully covered:** authoritative_overlay, graph_arango, store_astra, store_chroma, tool_github, tool_gohighlevel, tool_masky, tool_mem0, tool_n8n and tool_pipedrive.
- **Proxy only:** aparavi_aql and tool_guild take the proxy, but not yet the CA bundle for every request.
- **Everyone else:** the LLM, embedding, vector store, database and other tool nodes follow in later releases.

**The pipelines' environment.** The server passes these variables from its own environment to pipeline processes: `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`, `FTP_PROXY`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE`.

- A node's own HTTP client ignores them: it is built not to read the environment.
- A library that reads the environment itself can still follow them. Examples are the AWS SDK, gRPC's default roots, and Python's `urllib`.
- To steer the nodes' own clients, use `RR_OUTBOUND_PROXY` and `RR_OUTBOUND_CA_FILE`.

**What stops the start.** The server checks both variables when it starts, and refuses to start, naming the variable, when:

- the proxy is not an `http` or `https` URL with a host and a port from 1 to 65535, or has a path;
- the CA file cannot be read, holds a private key, holds no PEM certificate, holds one that does not load, or holds more than 256 KiB of certificates (the setting rides every pipeline's launch data, which is capped);
- either variable is set while the egress service is turned off (`"egress": {"enabled": false}`), because the setting reaches the pipelines on the egress service's launch data alone.

The message never repeats the value. The proxy's password is never written to a log line, an error, a status reply or a task file. It travels to each pipeline process on its launch line only.

**Not covered yet:**

- the nodes outside the list above;
- the server's own outbound calls: OAuth token exchange, the cloud database provisioner and model downloads;
- the C++ connectors: Azure Blob and the S3-compatible object store;
- libraries that build their own transport with no proxy setting, such as some gRPC clients (Milvus, Weaviate, Firestore) and the AWS SDK where a node does not pass its settings in. Their traffic goes direct, not through the proxy.

## Related

- [Self-hosting overview](/operate/self-hosting): install and run the engine.
- [Security](/operate/security): credentials, ports, and TLS before you expose anything.
- [Performance](/guides/performance): tuning levers inside the pipeline.
