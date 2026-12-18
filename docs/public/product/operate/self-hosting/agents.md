---
title: Self-host Production Agents
sidebar_label: Production Agents
description: Run RocketRide agents on your own servers with Docker Compose. Keys, storage, models and upgrades, and where Dify is the better fit for self-hosting agents.
---

# Self-host production agents

This guide runs RocketRide agents on a machine you control: one engine container, two volumes, your connections and your clients. It ends with a comparison with Dify, which is also open source and self-hostable, and says when Dify is the better choice.

> **What was tested.** The steps on this page were checked against the engine 4.0 code. The `/version` check, `rocketride validate` and `rocketride start` were run on December 20, 2026 against a local engine built from the develop branch (version `4.0.0.11247`, commit `4787e237d7`), run natively rather than in a container. No 4.0 image was available, so the Docker Compose steps and the volume behavior were not run. Kubernetes has its [own page](/operate/self-hosting/kubernetes).

## 1. Run the engine with Docker Compose

Save this as `compose.yaml` next to an `.env` file that holds `RR_APIKEY`, the engine's key (a long random value that starts with `rr_`). Do not put the engine's key in `.env` as `ROCKETRIDE_APIKEY`: that name belongs to clients, and an engine that has it without `RR_APIKEY` refuses to start. Pin the version tag you run instead of `latest`:

```yaml
services:
  engine:
    image: ghcr.io/rocketride-org/rocketride-engine:<version>
    platform: linux/amd64
    ports:
      - '127.0.0.1:5565:5565'
    volumes:
      - rocketride-data:/opt/data
      - rocketride-store:/home/rocketride/.rocketlib/store
    env_file: .env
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

The two volumes hold different things:

- `/opt/data` holds the engine's runtime data. The engine checks at start that uid 1000 can write to it and refuses to start if it cannot.
- `/home/rocketride/.rocketlib/store` is the engine's file store. Deploy versions, their history and schedules are kept here, not in `/opt/data`. Without this volume they are lost when the container is recreated. The first command above gives the new volume to the engine's user (uid 1000), because Docker creates it owned by root.

`/version` needs no key and answers `{"status":"OK","data":{"version":"<version>","hash":"...","stamp":"..."}}`. The image is `linux/amd64` only and runs as a non-root user (uid 1000); see [Run the Engine in Docker](/operate/self-hosting/docker) for the image details.

## 2. Keys and exposure

- **Engine key.** The engine reads its key from `RR_APIKEY`. Clients send the same value as their own `ROCKETRIDE_APIKEY` (step 5). The built-in MCP server at `/mcp` accepts only keys that start with `rr_`. An engine without `RR_APIKEY` starts only when it listens on `127.0.0.1` or `localhost`, and then accepts any non-empty key; the image listens on all interfaces, so the container needs `RR_APIKEY`.
- **Model and database keys** are connections. Add each one in Settings > Agent Connections and choose it for the node. A self-hosted engine keeps connections in `credentials.json` and `credentials.key` in the engine's own directory inside the container, which is on neither volume, so add them again after the container is recreated. See [Security](/operate/security).
- **No secrets in pipeline files or the engine's environment.** Nothing fills a `${...}` in a pipeline, and no `ROCKETRIDE_*` variable from the engine's environment reaches a pipeline.
- **Exposure.** The `127.0.0.1:` prefix keeps the port on the host. To reach the engine from other machines, put TLS and authentication in front of it first. [Security](/operate/security) covers ports and TLS, and [MCP self-hosting](/connect/mcp/http/self-hosting) covers MCP clients on other machines.

## 3. Storage

Back up the `rocketride-data` and `rocketride-store` volumes and your `.pipe` files, and restore both volumes together.

Keep every `.pipe` file in git. A pipeline file holds no key: keys belong in connections. `docker compose down` followed by `docker compose up -d` keeps named volumes, so deploy versions survive it; `docker compose down -v` deletes the volumes and everything in them. The [Take an Agent to Production](/guides/agent-to-production#6-deploy-it) guide shows the deploy commands.

## 4. Models

An agent's model is a node in the pipeline. Hosted providers take their key from a connection. `llm_ollama` reaches an Ollama server by its address and needs no key, and another OpenAI-compatible local server takes a connection with its URL. [Run agents on local and open-weight models](/guides/local-models) covers Ollama and llama.cpp. Swapping the provider is a config change, and `rocketride diff` shows it in review.

## 5. Run and call an agent

With the engine up, start the agent from [the Upgrade page](/operate/upgrading#6-review-what-changed-with-rocketride-diff) on the engine host. From another machine, set `ROCKETRIDE_URI` to the engine's address behind the TLS proxy from step 2 (for example `wss://engine.example.com`):

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_your_key   # the RR_APIKEY value from .env
rocketride validate agent.pipe
rocketride start --pipeline ./agent.pipe
```

`start` prints `Pipeline started.` and the run's control id after `Token:`. It sends no question. To ask the run a question, call `chat()` from an SDK, as the script in [Take an Agent to Production](/guides/agent-to-production#3-call-it-from-code) does, or send data over HTTP as [Run RocketRide with curl](/connect/curl) shows.

The SDKs, the CLI, the HTTP API and the MCP server at `http://localhost:5565/mcp` talk to the same engine. A run that crashes stops: it is not resumed or retried for you, so start it again.

## 6. Upgrades

Change the `image` tag in `compose.yaml` to the new version, then pull it and replace the container. The volumes stay:

```bash
docker compose pull
docker compose up -d
curl http://localhost:5565/version
```

Read the [CHANGELOG](https://github.com/rocketride-org/rocketride-server/blob/develop/CHANGELOG.md) first and re-validate your pipelines afterwards. [Upgrade](/operate/upgrading) lists the 4.0 changes and the SDK and CLI steps.

## RocketRide or Dify

[Dify](https://docs.dify.ai/en/introduction) is an open-source platform for building AI applications: agents, agentic workflows and chatbots that use your own data, published as web apps or through APIs. It has a marketplace of community integrations and app templates, a CLI (`difyctl`), and an Enterprise edition that adds multiple workspaces, SSO, access control and audit logs. Its self-hosted edition runs from Docker Compose and needs at least 2 CPU cores and 4 GiB of RAM; its stack includes PostgreSQL, Weaviate, Redis, a code sandbox, a plugin daemon and Nginx ([Dify Docker Compose guide](https://docs.dify.ai/en/self-host/quick-start/docker-compose)).

| | RocketRide | Dify |
| --- | --- | --- |
| What you run | One engine container with two volumes. Your code, coding agents and CI talk to it over the SDKs, CLI, HTTP, WebSocket or MCP. | A multi-service Compose stack with its own web console and database. |
| How an agent is defined | A `.pipe` JSON file in your repository, built in VS Code or by a coding agent. `rocketride diff` reviews changes in a pull request. | Built in Dify's web studio and published from there. |
| Models | A node per provider; local servers work too. | Model providers and plugins from the marketplace. |
| Frameworks | CrewAI, LangChain, LlamaIndex and Deep Agents agents run as nodes next to RocketRide's own agent. | Dify's own agents and workflows. |
| Ready-made end-user app | You build your own UI or use a RocketRide app. | Publish an app as a web app or API from the studio. |
| Team features | Teams and deploy versions, as the engine provides them. | The Enterprise edition adds workspaces, SSO, access control and audit logs. |

Dify is the better fit when non-developers build and publish chatbots and workflows in a point-and-click studio, when you want a marketplace of plugins and templates, or when you need Enterprise SSO and audit logs out of the box. RocketRide is the better fit when agents are code in a repository that developers and coding agents change, when you want one process to operate, when you need to mix agent frameworks, or when you want to review each change as a diff before it ships.

## Related

- [Run the Engine in Docker](/operate/self-hosting/docker)
- [Production](/operate/self-hosting/production)
- [Security](/operate/security)
- [Take an Agent to Production](/guides/agent-to-production)
