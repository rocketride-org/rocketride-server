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

## Parameter token key

When the engine validates or saves a pipeline, it encrypts each node's secure
parameters into a token (`secureParameters.token` in the node's config). Set
`RR_PARAM_TOKEN_SECRET` in the engine's environment to give your deployment its
own key for these tokens:

- New tokens are encrypted with AES-256-GCM under a key the engine derives
  from the value (HKDF-SHA256), and are marked with a format version. A token
  that was changed after it was written fails to load with an error; it never
  decrypts into other values.
- Tokens saved before you set it still load. They move to the new key the
  next time the engine encrypts that pipeline's parameters, for example when
  the pipeline is validated and saved again.
- Use a random value of at least 32 bytes, for example
  `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Store it the
  way you store provider credentials.
- Give every engine replica the same value and keep it. A token written with
  one value cannot be read without it, so pipelines saved under a lost or
  changed value need their secure parameters entered again.
- Pipeline tasks never receive it. The engine decodes a pipeline's tokens
  before it starts the task.

Without the variable, tokens use the original format, which every engine
reads.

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
