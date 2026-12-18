---
name: rocketride-agent-onboarding
description: Use when a coding agent needs to start using RocketRide, the open source AI meta-harness. Connects to the hosted MCP server with an rr_ API key, signs in with the rocketride CLI, or runs a local engine, and checks each path works.
---

# RocketRide agent onboarding

RocketRide is an open source AI meta-harness with an enterprise-grade runtime built on C++. You build agents and AI workflows with it from MCP, the CLI, the Python or TypeScript SDK, or VS Code. This file gets a coding agent connected. Pick the first path that fits and stop when its check passes.

1. Hosted MCP server with an `rr_` API key. Installs nothing.
2. The `rocketride` CLI, signed in to RocketRide Cloud.
3. A local engine in Docker, with no account.

The human page with the same steps is https://docs.rocketride.ai/quickstart/coding-agents/ (markdown: https://docs.rocketride.ai/quickstart/coding-agents.md).

## What the human has to do

Paths 1 and 2 need a RocketRide account. An agent cannot create the account or the key. Ask the person to:

1. Sign in to RocketRide Cloud at https://cloud.rocketride.ai.
2. Create a key on the **API Keys** page. Keys start with `rr_`.
3. Export it in the shell the agent runs in:

```bash
export ROCKETRIDE_APIKEY=rr_...
```

Never print the key, write it into a file you commit, or paste it into a chat log. Path 3 needs no account.

## Path 1: hosted MCP server

RocketRide Cloud serves MCP over streamable HTTP at `https://api.rocketride.ai/mcp`. Send the key as a bearer token: `Authorization: Bearer rr_...`. Clients that can open a browser (Claude, Cursor, VS Code) can sign in with OAuth instead and skip the key.

Claude Code:

```bash
claude mcp add --transport http rocketride https://api.rocketride.ai/mcp \
  --header "Authorization: Bearer $ROCKETRIDE_APIKEY"
```

Cursor, in `~/.cursor/mcp.json` (Cursor reads the variable from the environment it was started in):

```json
{
  "mcpServers": {
    "rocketride": {
      "url": "https://api.rocketride.ai/mcp",
      "headers": {
        "Authorization": "Bearer ${env:ROCKETRIDE_APIKEY}"
      }
    }
  }
}
```

Codex, in `~/.codex/config.toml`:

```toml
[mcp_servers.rocketride]
url = "https://api.rocketride.ai/mcp"
bearer_token_env_var = "ROCKETRIDE_APIKEY"
```

Check: call the `list_components` tool. It returns the components you can use. If the client reports a 401, the header is missing or the key is not valid.

A pipeline that calls a model provider takes the provider key from a connection. The person adds one in Settings > Agent Connections in the web app.

## Path 2: the rocketride CLI

Install the Python package (Python 3.10 or newer) in a virtual environment:

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install rocketride
```

Node users can run every command below as `npx rocketride`.

Sign in to RocketRide Cloud:

```bash
rocketride login --uri https://api.rocketride.ai
```

On a machine with a browser, `login` opens the RocketRide sign-in page, the person signs in, and the CLI receives a new `rr_` API key. It saves `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` (and, unless you pass `--no-deploy`, the `ROCKETRIDE_DEPLOY_URI` and `ROCKETRIDE_DEPLOY_APIKEY` pair) to `.env` in the current folder and adds `.rocketride/` and the `.env` files to `.gitignore`. The browser must run on the same machine as the CLI.

Without a browser, use the key the person created:

```bash
rocketride login --uri https://api.rocketride.ai --apikey "$ROCKETRIDE_APIKEY"
```

A value exported in the shell wins over the one in `.env`. If `ROCKETRIDE_URI` points at a local engine, run `unset ROCKETRIDE_URI` first.

Check: `login` prints `Validating credentials...`, then `Saved ROCKETRIDE_URI, ...` with the path of the `.env` file. A key that does not work prints `Error: Invalid API key`, exits 1 and saves nothing. Then run:

```bash
rocketride list
```

It prints `No active tasks found` or lists your running tasks.

## Path 3: a local engine

Run the engine in Docker. `RR_APIKEY` is the key the engine expects from clients. Give it a value that starts with `rr_`: `/mcp` treats only `rr_` values as API keys. If a container named `rocketride-engine` already exists, use it or pick another name and host port.

```bash
docker run -d --name rocketride-engine --platform linux/amd64 \
  -p 127.0.0.1:5565:5565 \
  -v rocketride-data:/opt/data \
  --restart unless-stopped \
  -e RR_APIKEY=rr_local \
  -e RR_MCP_ENGINE_URI=ws://127.0.0.1:5565 \
  ghcr.io/rocketride-org/rocketride-engine:latest
```

The image is amd64 only. On Apple Silicon the port can take 15 seconds or more to answer.

Check the engine is up (no key needed):

```bash
curl http://localhost:5565/version
```

It answers 200 with `{"status":"OK","data":{"version":"...","hash":"","stamp":""}}`, the version being the engine's.

Point the CLI and SDK at it. The key must match `RR_APIKEY`:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_local
```

Use it over MCP from Claude Code:

```bash
claude mcp add --transport http rocketride-local http://localhost:5565/mcp \
  --header "Authorization: Bearer rr_local"
```

Check: call `list_components` on `rocketride-local`; it returns `{"ok": true, "components": [...]}`. Or run `rocketride list`, which prints `No active tasks found` on a fresh engine. A missing or wrong key gets HTTP 401 with `Access denied`.

## Next

- Build a first agent: https://docs.rocketride.ai/quickstart/first-agent.md
- Every MCP tool: https://docs.rocketride.ai/connect/mcp/http/tools.md
- Component names: take `provider` values from `list_components` or https://docs.rocketride.ai/nodes.md, not from memory.
- Index of every docs page: https://docs.rocketride.ai/llms.txt
- Five skills that build, design, configure, run and debug pipelines ship as a plugin for Claude Code and Codex: https://github.com/rocketride-org/rocketride-server/tree/develop/docs/agents
