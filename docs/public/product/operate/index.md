---
title: Choose How to Run RocketRide
sidebar_label: Choose How to Run
description: "One engine, two ways to run it: point your clients at managed RocketRide Cloud, or run the engine yourself. The same .pipe file runs on either."
---

# Choose How to Run RocketRide

One engine, two ways to run it: point your clients at managed
[RocketRide Cloud](/operate/cloud), or [run the engine
yourself](/operate/self-hosting). The pipeline JSON is identical either way —
the same `.pipe` file runs unchanged against Cloud or your own engine, so the
choice is operational, not architectural, and you can switch later.

|                          | [Cloud](/operate/cloud)                                     | [Self-hosting](/operate/self-hosting)                                     |
| ------------------------ | ----------------------------------------------------------- | ------------------------------------------------------------------------- |
| Who runs the engine      | RocketRide                                                  | You (Docker / on-prem)                                                    |
| Engine address           | `https://api.rocketride.ai`                                 | `ws://localhost:5565` (or your host)                                      |
| Key                      | An `rr_` key from the API Keys page, or sign in with OAuth  | The key you set on the engine with `RR_APIKEY` (the examples use `rr_local`) |
| MCP server               | `https://api.rocketride.ai/mcp`                             | `http://localhost:5565/mcp`                                               |
| Start a server first     | No                                                          | Yes                                                                       |
| Web app and account pages | Yes                                                        | No                                                                        |
| Best for                 | Getting started, hosted workloads                           | Private data, full control, air-gapped                                    |

Clients read the address from `ROCKETRIDE_URI` and the key from
`ROCKETRIDE_APIKEY` on both. A self-hosted engine reads the same key from
`RR_APIKEY`: they are two sides of the same key.

While you build, there is a third option that is really the second in disguise:
the [VS Code extension](/clients/vscode) deploys and manages a **local engine**
for you — self-hosting without the setup, ideal for the inner loop.

## Start with either

**Cloud.** Create an `rr_` key on the **API Keys** page of the RocketRide web
app, then export `ROCKETRIDE_URI=https://api.rocketride.ai` and
`ROCKETRIDE_APIKEY=rr_...` for the SDKs and CLI (the CLI defaults to
localhost). To connect a coding agent, see
[Connect a coding agent](/quickstart/coding-agents). The
[SDK examples](/quickstart/sdk-integration) pass a local `uri` and key: leave
both out (`RocketRideClient()` in Python, `new RocketRideClient()` in
TypeScript) and the client uses the variables you exported.

**Self-hosted.** Start the engine, check it, and point your client at it:

```bash
docker run -d -i --name rocketride-engine --platform linux/amd64 \
  -p 127.0.0.1:5565:5565 \
  -v rocketride-data:/opt/data \
  -v rocketride-home:/home/rocketride \
  --restart unless-stopped \
  -e RR_APIKEY=rr_local \
  ghcr.io/rocketride-org/rocketride-engine:latest

curl http://localhost:5565/version

export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_local
```

The image is built for `linux/amd64`; on an Apple silicon Mac, Docker runs it
through emulation. [Run the Engine in Docker](/operate/self-hosting/docker) has
the health check, upgrades and production settings, and
[Hello Engine](/examples/hello-engine) is the smallest pipeline for checking a
new engine.

## Which steps need a server

- Installing the Python or TypeScript SDK needs nothing running. Connecting and
  running a pipeline needs an engine, so a self-hosted setup must start the
  container first.
- The `rocketride` CLI needs an engine to start, list or stop a pipeline.
- Some calls, such as `client.registerDeveloper()`, work on RocketRide Cloud
  only. The page for each call says so.

## Related

- [Do I need to run an engine?](/concepts/runtime-engine#do-i-need-to-run-an-engine): what runs in your app and what runs on the engine.
- [Cloud](/operate/cloud): connect a client to the managed endpoint.
- [Self-hosting](/operate/self-hosting): download, run, and secure your own engine.
- [Security](/operate/security): credentials, ports, and TLS.
- [Troubleshooting](/support/troubleshooting): connect failures and an engine that refuses connections just after it starts.
