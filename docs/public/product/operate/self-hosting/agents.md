---
title: Self-host Production Agents
sidebar_label: Production Agents
description: Run RocketRide agents on your own servers with Docker Compose. Keys, storage, models and upgrades, and where Dify is the better fit for self-hosting agents.
---

# Self-host production agents

This guide runs RocketRide agents on a machine you control: one engine container, a volume, your model keys and your clients. It ends with an honest comparison with Dify, which is also open source and self-hostable, and says when it is the better choice.

The outputs shown were recorded on engine 3.6 (image tag `3.6.0`) with Python SDK and CLI 1.6.0, on one Docker host. Deployment on Kubernetes is on its [own page](/operate/self-hosting/kubernetes).

## 1. Run the engine with Docker Compose

Save this as `compose.yaml` next to an `.env` file that holds `RR_APIKEY` (a long random `rr_...` value) and any `ROCKETRIDE_...` values your pipelines reference. Do not put the engine's key in `.env` as `ROCKETRIDE_APIKEY`: every `ROCKETRIDE_*` variable in the engine's environment reaches pipeline tasks, and `RR_APIKEY` is kept out of them. Pin a version tag instead of `latest`:

```yaml
services:
  engine:
    image: ghcr.io/rocketride-org/rocketride-engine:4.0.0
    platform: linux/amd64
    ports:
      - '127.0.0.1:5565:5565'
    volumes:
      - rocketride-data:/opt/data
      - rocketride-store:/home/rocketride/.rocketlib/store
    env_file: .env
    environment:
      RR_MCP_ENGINE_URI: ws://127.0.0.1:5565
    restart: unless-stopped

volumes:
  rocketride-data:
  rocketride-store:
```

```bash
docker compose run --rm --no-deps --user root --entrypoint chown engine 1000:1000 /home/rocketride/.rocketlib/store
docker compose up -d
docker compose ps
curl http://localhost:5565/version
```

The first command makes the store volume writable by the engine's user (uid 1000). [Persistence](/operate/self-hosting/docker#persistence) explains the two volumes.

`docker compose ps` first shows `Up ... (health: starting)` and, after under a minute, `Up ... (healthy)`. `/version` needs no key and answers `{"status":"OK","data":{"version":"<version>",...}}`. The image is `linux/amd64` only and runs as a non-root user (uid 1000); see [Run the Engine in Docker](/operate/self-hosting/docker) for the image details and signature check.

## 2. Keys and exposure

- **Engine key.** The engine reads its key from `RR_APIKEY` in `.env`. Clients send the same value as their own `ROCKETRIDE_APIKEY` (step 5). It must start with `rr_` for the built-in MCP server. Generate a long random value instead of `rr_local` for anything beyond your laptop. An engine started without a key accepts any non-empty one, and an engine that has `ROCKETRIDE_APIKEY` without `RR_APIKEY` refuses to start.
- **Model and database keys** for the LLM, embedding and vector store nodes, among others, are connections: add each in Settings > Agent Connections and choose it for the node. See [Security](/operate/security#credential-isolation). Most LLM nodes have no key field. The few nodes that still have one, such as `llm_bedrock`, reference a `${ROCKETRIDE_...}` variable from the engine's environment (`.env` above).
- **Pipeline parameter tokens.** Set `RR_PARAM_TOKEN_SECRET` to a random value of at least 32 bytes and keep the same value on every engine you run. See [Production](/operate/self-hosting/production#parameter-token-key).
- **Exposure.** The `127.0.0.1:` prefix keeps the port on the host. To reach the engine from other machines, put TLS and authentication in front of it first. [Security](/operate/security) covers ports, TLS and MCP authentication. For MCP clients on other machines, drop `RR_MCP_ENGINE_URI` from the compose file: it names `127.0.0.1`, so the file-drop page link points at the client's own machine. Instead set `MCP_RESOURCE_IDENTIFIER` to the public `https://` URL of the engine's `/mcp` endpoint and have the proxy forward WebSocket upgrades on that origin to the engine; see [MCP self-hosting](/connect/mcp/http/self-hosting).

## 3. Storage

Back up the `rocketride-data` and `rocketride-store` volumes and your `.pipe` files, and restore both volumes together. [Persistence](/operate/self-hosting/docker#persistence) says what each volume holds, and that connections are in neither.

Keep every `.pipe` file in git, with no key in it: keys belong in connections or `${ROCKETRIDE_...}` variables, and the [Security](/operate/security) page says not to commit a `.pipe` file that holds one. Deploy versions, their history and schedules are in the `rocketride-store` volume; without it, `rocketride deploy list` answers `No deployments found` after the container is recreated. The [Take an agent to production](/guides/agent-to-production#6-deploy-it) guide shows the deploy commands.

## 4. Models

An agent's model is a node in the pipeline. Hosted providers take their key from a connection; Ollama needs none, and another OpenAI-compatible local server takes a connection with its URL and no key. [Run agents on local and open-weight models](/guides/local-models) covers Ollama and llama.cpp. Swapping the provider is a config change, and `rocketride diff` shows it in review.

## 5. Run and call an agent

With the engine up, run the agent from [the Upgrade page](/operate/upgrading#6-review-what-changed-with-rocketride-diff) on the engine host. From another machine, set `ROCKETRIDE_URI` to the engine's address behind the TLS proxy from step 2 (for example `wss://engine.example.com`):

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=your-rr-apikey  # the RR_APIKEY value from .env
rocketride start --pipeline ./agent.pipe
```

`start` prints a token and does not send a question. To ask that run a question, call `chat()` from an SDK with the token. The script in [Take an Agent to Production](/guides/agent-to-production#3-call-it-from-code) starts its own run and asks it.

The SDKs and the MCP server at `http://localhost:5565/mcp` talk to the same engine. Pipelines with the same shape (the same nodes, wiring and source, whatever their settings) share one engine process. Unpublished runs share it only with the same user's runs; published pipelines share it with every caller, whoever owns them. Each run keeps its own settings and connections, but a crash stops the requests in progress on all of them. A pipeline whose source runs by itself, such as Telegram, Discord or a scan, gets a process of its own. A run that crashes stops; it is not resumed or retried for you, so start it again.

## 6. Upgrades

Change the `image` tag in `compose.yaml` to the new version, then pull it, replace the container and keep the volumes:

```bash
docker compose pull
docker compose up -d
curl http://localhost:5565/version
```

Read the [CHANGELOG](https://github.com/rocketride-org/rocketride-server/blob/develop/CHANGELOG.md) first and re-validate your pipelines afterwards. [Upgrade](/operate/upgrading) has the SDK and CLI steps.

## RocketRide or Dify

[Dify](https://docs.dify.ai/en/introduction) is an open-source platform for building AI applications: agents, agentic workflows and chatbots that use your own data, published as web apps or through a REST API. It has a plugin marketplace, a CLI (`difyctl`), and an Enterprise edition that adds multiple workspaces, SSO, access control and audit logs. Its self-hosted Community Edition runs from Docker Compose and needs at least 2 CPU cores and 4 GiB of RAM; its default stack includes PostgreSQL, Weaviate, Redis, a code sandbox, a plugin daemon and Nginx ([Dify Docker Compose guide](https://docs.dify.ai/en/self-host/quick-start/docker-compose)).

| | RocketRide | Dify |
| --- | --- | --- |
| What you run | One engine container with a data volume. Your code, coding agents and CI talk to it over SDK, CLI, WebSocket or MCP. | A multi-service Compose stack with its own web console and database. |
| How an agent is defined | A `.pipe` JSON file in your repository, built in VS Code or by a coding agent. `rocketride diff` reviews changes in a pull request. | Built in Dify's web studio and published from there. |
| Models | A node per provider; local servers work too. | Model providers and plugins from the marketplace. |
| Frameworks | CrewAI, LangChain, LlamaIndex and Deep Agents agents run as nodes next to RocketRide's own agent. | Dify's own agents and workflows. |
| Ready-made end-user app | You build your own UI or use RocketRide apps. | Publish an app as a web app or API from the studio. |
| Team features | Teams and deploy versions, as the engine provides them. | The Enterprise edition adds workspaces, SSO, access control and audit logs. |

Dify is the better fit when you want a point-and-click studio that non-developers use to build and publish chatbots and workflows, a marketplace of plugins and templates, or Enterprise SSO and audit logs out of the box. RocketRide is the better fit when agents are code in a repository that developers and coding agents change, when you want one process to operate, when you need to mix agent frameworks, or when you want to review each change as a diff before it ships.

## Related

- [Run the Engine in Docker](/operate/self-hosting/docker)
- [Production](/operate/self-hosting/production)
- [Security](/operate/security)
- [Take an Agent to Production](/guides/agent-to-production)
