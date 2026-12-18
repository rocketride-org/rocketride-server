---
title: Cloud or self-hosted
sidebar_position: 5
description: "Which RocketRide setup you need: RocketRide Cloud or an engine you run yourself with Docker, what each step requires, and a copyable start for each."
---

# Cloud or self-hosted

Your code and your coding agent talk to a RocketRide engine. The engine is either
**RocketRide Cloud**, which RocketRide runs, or a **self-hosted engine**, a
Docker container you run. The SDKs, the CLI and the MCP server work with both.
This page says which one a step needs and gives a copyable start for each.

## Pick one

| | RocketRide Cloud | Self-hosted engine |
| --- | --- | --- |
| Who runs the engine | RocketRide | You, in Docker |
| Engine address | `https://api.rocketride.ai` | `ws://localhost:5565`, or your own host |
| Key | An `rr_` key from the API Keys page, or sign in with OAuth | The key you set on the container with `RR_APIKEY` (the examples use `rr_local`) |
| Client variables | `ROCKETRIDE_APIKEY` | `ROCKETRIDE_URI` for the address and `ROCKETRIDE_APIKEY` for the key |
| MCP server | `https://api.rocketride.ai/mcp` | `http://localhost:5565/mcp` |
| Needs a running server before you start | No | Yes: start the container first |
| Web app and account pages | Yes | No |

A self-hosted engine reads the key from `RR_APIKEY`. Your client reads it from
`ROCKETRIDE_APIKEY`. They are two sides of the same key.

## Cloud, in three steps

1. Create an `rr_` key on the **API Keys** page of the RocketRide web app.
2. For the SDKs and CLI, export it: `export ROCKETRIDE_APIKEY=rr_...`. Claude Code does not read this variable: sign in with `/mcp`, or pass the key in an `Authorization` header.
3. Connect your coding agent. For Claude Code:

```bash
claude mcp add --transport http rocketride --scope user https://api.rocketride.ai/mcp
```

Run `/mcp` in Claude Code to sign in, or pass the key in an `Authorization`
header as shown on the [coding agents start page](/quickstart/coding-agents).
For the SDKs, see [Integrate with an SDK](/quickstart/sdk-integration).

## Self-hosted, in three steps

1. Start the engine:

```bash
docker run -d --name rocketride-engine --platform linux/amd64 \
  -p 127.0.0.1:5565:5565 \
  -v rocketride-data:/opt/data \
  --restart unless-stopped \
  -e RR_APIKEY=rr_local \
  ghcr.io/rocketride-org/rocketride-engine:latest
```

2. Check that it is up: `curl http://localhost:5565/version`
3. Point your client at it:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_local
claude mcp add --transport http rocketride-local http://localhost:5565/mcp --header "Authorization: Bearer rr_local"
```

The image is built for `linux/amd64`. On an Apple silicon Mac, Docker runs it
through emulation. The full guide, with the health check, upgrades and
production settings, is [Self-host with Docker](/operate/self-hosting/docker).

## Which steps need a server

- Installing the Python or TypeScript SDK needs nothing running. Connecting and
  running a pipeline needs an engine, so a self-hosted setup must start the
  container first.
- The `rocketride` CLI needs an engine to start, list or stop a pipeline.
- Some calls, such as `client.registerDeveloper()`, work on RocketRide Cloud only. The page for each call says so.

## Next

- [Hello Engine](/examples/hello-engine): the smallest pipeline, for checking a new engine.
- [Troubleshooting](/support/troubleshooting): connect failures and an engine that refuses connections just after it starts.
