---
title: RocketRide Client Libraries
sidebar_label: Overview
description: Official client libraries for the RocketRide Engine. The TypeScript and Python clients talk to the engine the same way and share one core API.
---

# RocketRide Client Libraries

Official client libraries for the RocketRide Engine. The TypeScript and Python clients communicate with the server over DAP (Debug Adapter Protocol) on WebSocket and offer the same capabilities. The engine's built-in MCP server lets AI assistants build, run and observe pipelines over the Model Context Protocol. A pipeline's chat and dropper sources are fronted by the Playground, a platform app (`rocketride.playground`), not an embeddable widget.

---

## Overview

- **Connect** with an API key; optional automatic reconnection (persist mode).
- **Pipelines**: start with `use()`, get a token, then send data via `send()`, `sendFiles()` / `send_files()`, or `pipe()`.
- **Chat** with AI via `chat()` and a `Question` object.
- **Lifecycle**: `onConnected` / `on_connected`, `onDisconnected` / `on_disconnected`, `onConnectError` / `on_connect_error`, `onEvent` / `on_event`.
- **Timeouts**: per-request timeout; optional max retry time for reconnects.

URIs: clients accept `http`/`https` or `ws`/`wss` and convert to WebSocket (`http` to `ws`, `https` to `wss`) when needed.

### Which API key is used

What you pass in code beats what the machine has. Both clients pick the first key that is set and not empty:

1. The credential passed to `login()` / `connect()`.
2. A `ROCKETRIDE_APIKEY` given later with `set_env()` / `setEnv()`.
3. The `auth` passed to the client constructor.
4. `ROCKETRIDE_APIKEY` from the environment.

An empty `auth` counts as not given, so the client falls through to `ROCKETRIDE_APIKEY`. After a login the client keeps the session it got, so a later `login()` with no credential stays on that session, unless `set_env()` / `setEnv()` gave a key, which still goes first.

---

## Client SDK Documentation

| Client         | Package          | Document                                    |
| -------------- | ---------------- | ------------------------------------------- |
| **TypeScript** | `rocketride`     | [TypeScript SDK](/clients/typescript)       |
| **Python**     | `rocketride`     | [Python SDK](/clients/python)               |
| **VS Code**    | `rocketride` (extension) | [VS Code Extension](/clients/vscode) |
| **MCP**        | built into the engine (`/mcp`) | [MCP server](/connect/mcp/http) |

Each document lists every constructor option, method, type, and usage example for that client.

Both SDK packages also install the [`rocketride` CLI](/connect/cli) — the same
operations from a terminal. The Python package additionally ships the
[OpenTelemetry bridge](/clients/python/otel-bridge) (`rocketride otel`), which
exports live pipeline traces and metrics over OTLP, and the
[pipeline diff](/clients/python/pipe-diff) (`rocketride diff`), which reviews what
changed between two `.pipe` revisions.

---

## Installation

### From PyPI / npm (public registry)

```bash
# TypeScript
npm install rocketride

# Python (Python 3.10 or newer)
pip install rocketride
```

The `rocketride-mcp` package is deprecated. Use the built-in server instead; see [HTTP MCP Server](/connect/mcp/http). Existing users can still find the old package on the [stdio MCP page](/connect/mcp/stdio).

There is no embeddable chat widget: a pipeline's chat and dropper sources are fronted by the Playground, the platform app `rocketride.playground`, opened from the pipe's node in the Builder or by a signed-in deep link (`?appid=rocketride.playground&pipe=<address>`).

### From the Engine (self-hosted download)

The engine serves the latest client packages via HTTP endpoints. Once the server is running, download them directly:

| Endpoint                        | Package                | Response                                |
| ------------------------------- | ---------------------- | --------------------------------------- |
| `GET /client/python/{filename}` | Python SDK wheel (`latest` for the newest; pip needs the real file name) | `rocketride-{version}-py3-none-any.whl` |
| `GET /client/typescript`        | TypeScript SDK tarball | `rocketride-{version}.tgz`              |
| `GET /client/vscode`            | VSCode extension       | `rocketride-{version}.vsix`             |
| `GET /client/shell`             | Shell platform package | `shell.tgz`                             |
| `GET /client/docs`              | Agent docs bundle      | `docs.zip` (docs + stubs + manifest)    |

```bash
# Download and install Python client. -J keeps the file name the server
# gives (rocketride-{version}-py3-none-any.whl); pip reads the version from it
curl -fOJ http://localhost:5565/client/python/latest
pip install ./rocketride-*-py3-none-any.whl

# Download and install TypeScript client
curl -fOJ http://localhost:5565/client/typescript
npm install rocketride-*.tgz

# Download and install VSCode extension
curl -fOJ http://localhost:5565/client/vscode
code --install-extension rocketride-*.vsix
```

These endpoints are public (no authentication required) and automatically serve the latest version. Returns 404 with a JSON error if packages are not found.

All `/client/*` responses carry `Cache-Control: no-cache` so HTTP caches
revalidate instead of serving stale artifacts after a server upgrade.

The agent docs bundle is what `rocketride init` and the VS Code extension
install into a workspace's `.rocketride/docs/` — its `manifest.json` carries a
content hash consumers use as their change stamp, so an unchanged bundle is a
no-op to re-install.

The recommended workspace bootstrap, per language:

```bash
# TypeScript — the init shim, served by the server itself. No arguments
# needed: the shim reads the server from its own install URL, downloads
# that server's client into .rocketride/client/rocketride.tgz, installs
# it as a content-hashed file: dependency, and runs `rocketride init`.
pnpm install http://localhost:5565/client/typescript-init
pnpm exec typescript-init

# Python — install the server's wheel by its concrete filename (pip
# requires the .whl name in the URL), then init:
pip install http://localhost:5565/client/python/rocketride-1.3.0-py3-none-any.whl
rocketride init
```

Once the `rocketride` package is published to npmjs/PyPI, the public
bootstrap is simply `pnpm add rocketride` / `pip install rocketride`
followed by `rocketride init`; the forms above remain the self-hosted
path. Re-running `typescript-init` / `rocketride init` is the update
path — the client and workspace refresh against the connected server.

Two direct-URL forms to avoid, both verified broken:

- `pnpm add http://.../client/typescript` — pnpm caches URL tarballs by
  URL and NEVER refetches, so after a server upgrade it silently
  reinstalls the old cached build. The shim's `file:` dependency is
  hashed by content, so a rebuilt server package always installs. (The
  shim itself is safe to cache — it is tiny, stable, and carries no
  server-versioned content.)
- `pip install http://.../client/python/latest` — pip rejects URLs
  without a recognizable archive filename ("neither 'setup.py' nor
  'pyproject.toml' found"). The `/latest` route is for curl/scripting
  only; pip installs use the concrete wheel filename.

---

## License

MIT License -- see [LICENSE](https://github.com/rocketride-org/rocketride-server/blob/develop/LICENSE).
