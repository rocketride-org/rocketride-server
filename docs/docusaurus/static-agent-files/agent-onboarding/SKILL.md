---
name: rocketride-agent-onboarding
description: Use when a coding agent needs to start using RocketRide, the open source AI meta-harness. Connects to the hosted MCP server with browser sign-in or an rr_ API key, signs in with the rocketride CLI, or runs a local engine, and checks each path works.
---

# RocketRide agent onboarding

RocketRide is an open source AI meta-harness with an enterprise-grade runtime built on C++. This file gets a coding agent connected. Pick the first path that fits and stop when its check passes. Cursor, Codex, the CLI, SDK setup and the details behind each step are on https://docs.rocketride.ai/quickstart/coding-agents.

## The key

Hosted RocketRide Cloud needs an account. If your MCP client can open a browser, skip this section: the person signs in there, or creates the account there, and no key is needed. If it cannot, or in CI and scripts, use an `rr_` API key. An agent cannot create one. Ask the person to sign in at https://cloud.rocketride.ai, create a key on the **API Keys** page, and export it in the shell the agent runs in:

```bash
export ROCKETRIDE_APIKEY=rr_...
```

Never print the key, commit it, or paste it into a chat log. A local engine needs no account.

## Connect to RocketRide Cloud

Install nothing. In Claude Code, ask the person to run `/mcp` first: if their claude.ai account already has the RocketRide connector, it is listed there, so use it and skip the command below. Otherwise add the hosted MCP server (`https://api.rocketride.ai/mcp`), then ask the person to run `/mcp` and sign in through the browser:

```bash
claude mcp add --transport http rocketride --scope user https://api.rocketride.ai/mcp
```

If there is no browser, send the key instead:

```bash
claude mcp add --transport http rocketride https://api.rocketride.ai/mcp \
  --header "Authorization: Bearer $ROCKETRIDE_APIKEY"
```

Verify: call `search`, then `execute_read` with the `list_components` function. It returns the components you can use. A 401 means nobody has signed in yet, or the key is missing or not valid.

## Or run a local engine

`RR_APIKEY` is the key the engine expects from clients. Give it a value that starts with `rr_`. If a container named `rocketride-engine` already exists, use it or pick another name and host port.

```bash
docker run -d -i --name rocketride-engine --platform linux/amd64 \
  -p 127.0.0.1:5565:5565 \
  -v rocketride-data:/opt/data \
  -v rocketride-home:/home/rocketride \
  --restart unless-stopped \
  -e RR_APIKEY=rr_local \
  -e RR_MCP_ENGINE_URI=ws://127.0.0.1:5565 \
  ghcr.io/rocketride-org/rocketride-engine:latest
```

Connect Claude Code to it:

```bash
claude mcp add --transport http rocketride-local http://localhost:5565/mcp \
  --header "Authorization: Bearer rr_local"
```

Verify: `curl http://localhost:5565/version` answers 200 (no key needed), and `search`, then `execute_read` with the `list_components` function, on `rocketride-local` returns the components you can use. A missing or wrong key gets HTTP 401.

## Next

- Build a first agent: https://docs.rocketride.ai/quickstart/first-agent.md
- Every MCP tool: https://docs.rocketride.ai/connect/mcp/http/tools.md
- Index of every docs page: https://docs.rocketride.ai/llms.txt
