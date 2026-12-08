---
title: Self-host Production Agents
sidebar_label: Production Agents
description: Run RocketRide agents on your own servers with Docker Compose. Keys, storage, models and upgrades, and where Dify is the better fit for self-hosting agents.
---

# Self-host production agents

This guide runs RocketRide agents on a machine you control: one engine container, a volume, your model keys and your clients. It ends with an honest comparison with Dify, which is also open source and self-hostable, and says when it is the better choice.

The steps were run with the engine image `ghcr.io/rocketride-org/rocketride-engine` (tag `3.6.0`, engine 3.6.0.38) and Python SDK and CLI 1.6.0, on one Docker host. The 4.0 settings and connection steps below follow the 4.0 engine's documentation and were not run. Deployment on Kubernetes is on its [own page](/operate/self-hosting/kubernetes).

## 1. Run the engine with Docker Compose

Save this as `compose.yaml` next to an `.env` file that holds `ROCKETRIDE_APIKEY` (a long random `rr_...` value) and any `ROCKETRIDE_...` values your pipelines reference. Pin a version tag instead of `latest`:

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
      RR_APIKEY: ${ROCKETRIDE_APIKEY:?set ROCKETRIDE_APIKEY in .env}
      ROCKETRIDE_APIKEY: ${ROCKETRIDE_APIKEY:?set ROCKETRIDE_APIKEY in .env}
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

The first command makes the new store volume writable by the engine's user (uid 1000); Docker creates it owned by root.

`docker compose ps` first shows `Up ... (health: starting)` and, after under a minute in this test, `Up ... (healthy)`. `/version` needs no key and answers `{"status":"OK","data":{"version":"<version>",...}}`. The image is `linux/amd64` only and runs as a non-root user (uid 1000); see [Run the Engine in Docker](/operate/self-hosting/docker) for the image details and signature check.

## 2. Keys and exposure

- **Engine key.** `ROCKETRIDE_APIKEY` is the key your clients must send. It must start with `rr_` for the built-in MCP server. Generate a long random value instead of `rr_local` for anything beyond your laptop. An engine started without a key accepts any non-empty one. The engine reads its key as `RR_APIKEY`, which the compose file sets to the same value; an engine that has `ROCKETRIDE_APIKEY` without `RR_APIKEY` refuses to start.
- **Model and database keys** for the LLM, embedding and vector store nodes, among others, are connections: add each in Settings > Agent Connections and choose it for the node. See [Security](/operate/security#credential-isolation). The few nodes that still have a key field reference a `${ROCKETRIDE_...}` variable from the engine's environment (`.env` above).
- **Pipeline parameter tokens.** Set `RR_PARAM_TOKEN_SECRET` to a random value of at least 32 bytes and keep the same value on every engine you run. See [Production](/operate/self-hosting/production#parameter-token-key).
- **Exposure.** The `127.0.0.1:` prefix keeps the port on the host. To reach the engine from other machines, put TLS and authentication in front of it first. [Security](/operate/security) covers ports, TLS and MCP authentication. For MCP clients on other machines, drop `RR_MCP_ENGINE_URI` from the compose file: it names `127.0.0.1`, so the file-drop page link points at the client's own machine. Instead set `MCP_RESOURCE_IDENTIFIER` to the public `https://` URL of the engine's `/mcp` endpoint and have the proxy forward WebSocket upgrades on that origin to the engine; see [MCP self-hosting](/connect/mcp/http/self-hosting).

## 3. Storage

The engine's data volume is `/opt/data`, and it must be writable by uid 1000. Back up that volume, the `rocketride-store` volume and your `.pipe` files, and restore both volumes together. Connections are in neither volume: the engine keeps them in `credentials.json` and `credentials.key` in its own directory, so add them again after the container is recreated.

Keep every `.pipe` file in git, with no key in it: keys belong in connections or `${ROCKETRIDE_...}` variables, and the [Security](/operate/security) page says not to commit a `.pipe` file that holds one. In a test on this image, a deploy version added with `rocketride deploy add` and published with `--deploy-to @me` was gone after `docker compose down` and `docker compose up -d`, even though the `rocketride-data` volume was kept: `rocketride deploy list` answered `No deployments found`. The cause: deploy versions, their history and schedules live in the engine's file store at `/home/rocketride/.rocketlib/store` inside the container, not on the `/opt/data` volume, so a recreated container loses them unless that path is also mounted. The `rocketride-store` mount in the Compose file above covers that path; this mount is not yet tested, so check `rocketride deploy list` after a restart. The [Take an agent to production](/guides/agent-to-production#6-deploy-it) guide shows the deploy commands.

## 4. Models

An agent's model is a node in the pipeline. Hosted providers take their key from a connection; Ollama needs none, and another OpenAI-compatible local server takes a connection with its URL and no key. [Run agents on local and open-weight models](/guides/local-models) covers Ollama and llama.cpp. Swapping the provider is a config change, and `rocketride diff` shows it in review.

## 5. Run and call an agent

With the engine up, run the agent from [the Upgrade page](/operate/upgrading#6-review-what-changed-with-rocketride-diff) on the engine host. From another machine, set `ROCKETRIDE_URI` to the engine's address behind the TLS proxy from step 2 (for example `wss://engine.example.com`):

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=<the key you set>
rocketride start --pipeline ./agent.pipe
```

`start` prints a token and does not send a question. To ask that run a question, call `chat()` from an SDK with the token. The script in [Take an Agent to Production](/guides/agent-to-production#3-call-it-from-code) starts its own run and asks it.

The SDKs and the MCP server at `http://localhost:5565/mcp` talk to the same engine. A run executes in its own process. A run that crashes stops; it is not resumed or retried for you, so start it again.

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
