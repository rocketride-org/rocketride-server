---
title: RocketRide for VS Code
description: "Install the RocketRide extension for VS Code, Cursor, Windsurf or VSCodium to build pipelines on a visual canvas, run and debug them, and deploy apps."
sidebar_label: Overview
sidebar_position: 1
---

<p align="center">
  <img src="https://raw.githubusercontent.com/rocketride-org/rocketride-server/develop/apps/vscode/assets/banner-vscode.png" alt="RocketRide for VS Code" width="900" height="300" />
</p>

<p align="center">
  Install the RocketRide extension to build pipelines on a visual canvas, run and debug them, and deploy apps, in VS Code, Cursor, Windsurf or VSCodium.
</p>

<p align="center">
  RocketRide is an open source AI meta-harness with an enterprise-grade runtime built on C++, for companies and pro-builders building durable AI at production scale.
</p>

> **Works in every VS Code-based editor.** The same build supports VS Code and
> forks such as **Cursor**, **Windsurf**, and **VSCodium** — the visual canvas,
> runtime management, and pipeline tooling behave identically everywhere. The
> extension also auto-detects your coding agent — GitHub Copilot, Claude Code,
> Cursor, or Windsurf — and writes **RocketRide agent rules** into your
> workspace so the editor's AI understands how to build RocketRide pipelines.

<p align="center">
  <a href="https://marketplace.visualstudio.com/items?itemName=RocketRide.rocketride"><img src="https://img.shields.io/visual-studio-marketplace/v/RocketRide.rocketride?color=222223&label=Marketplace" alt="VS Code Marketplace" width="162" height="20" /></a>
  <a href="https://github.com/rocketride-org/rocketride-server"><img src="https://img.shields.io/github/stars/rocketride-org/rocketride-server?style=flat&color=238636&label=GitHub&logo=github&logoColor=white" alt="GitHub" width="95" height="20" /></a>
  <a href="https://discord.gg/PMXrtenMsY"><img src="https://img.shields.io/badge/Discord-Join-370b7a?logo=discord&logoColor=white" alt="Discord" width="99" height="20" /></a>
  <a href="https://github.com/rocketride-org/rocketride-server/blob/develop/LICENSE"><img src="https://img.shields.io/badge/License-MIT-41b6e6" alt="MIT License" width="82" height="20" /></a>
</p>

## Quick Start

1. Install the **RocketRide** extension from the VS Code Marketplace
2. Click the **RocketRide** icon in the Activity Bar
3. Create a `.pipe` file - it opens automatically in the visual canvas builder
4. Wire up nodes by connecting input and output lanes, then hit **Play** to run

## What is RocketRide?

[RocketRide](https://rocketride.ai) is an open source AI meta-harness with an enterprise-grade runtime built on C++, for companies and pro-builders building durable AI at production scale.

You build your `.pipe` - and you run it against the fastest AI runtime available.

- **Ready-to-use nodes** - LLM providers, vector databases, OCR, NER, PII anonymization, and more
- **High-performance C++ engine** - production-grade speed and reliability
- **Deploy anywhere** - locally, on-premises, or self-hosted with Docker
- **MIT licensed** - fully open-source, OSI-compliant

## Features

- **Visual canvas builder** - Drag, drop, and wire up AI workflows directly in VS Code. Create `.pipe` files to get started.
- **Debugging & live traces** - Monitor running pipelines in real time with execution traces, token usage, and memory stats, see exactly what your agents are doing at every step.

- **App Builder** - Scaffold, live-preview, publish, and deploy [Shell Apps](/guides/apps) from a template, without leaving VS Code.
- **Connection manager** - Connect to a local engine (one click, no setup), Docker, a system service, your own server (Direct Connect) or RocketRide Cloud. [Connection Modes](/clients/vscode/usage#connection-modes) says what runs where in each mode.
- **SDKs for TypeScript, Python & MCP** - Embed pipelines in your apps or expose them as tools for AI assistants.

Need inspiration? Check out [awesome-rocketride](https://github.com/rocketride-org/awesome-rocketride#demos--examples), a collection of example projects built on RocketRide.

## Extension Settings

| Setting                              | Type       | Default                          | Description                                                                                                                               |
| ------------------------------------ | ---------- | -------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `rocketride.development.connectionMode` | `string` | `"local"`                        | Connection mode: `"local"` (your machine), `"docker"`, `"service"`, `"onprem"` (your own hosted server, shown as Direct Connect), or `"cloud"`. See [Connection Modes](/clients/vscode/usage#connection-modes) |
| `rocketride.development.hostUrl`     | `string`   | `""`                             | Host URL for Direct Connect (`onprem`); the other modes ignore it. Host and port will be parsed from this URL.                            |
| `rocketride.deployment.connectionMode` | `string \| null` | `null`                   | Deployment connection mode (`null` = same as development)                                                                                 |
| `rocketride.deployment.hostUrl`      | `string`   | `""`                             | Host URL for the deployment connection; used only by Direct Connect (`onprem`)                                                            |
| `rocketride.development.local.engineVersion` | `string` | `"latest"`                 | Engine version to download. `"latest"` for newest stable, `"prerelease"` for newest prerelease, or a specific tag like `"server-v3.1.1"`. |
| `rocketride.deployment.local.engineVersion` | `string` | `"latest"`                  | Engine version for the local deployment target                                                                                            |
| `rocketride.debug.busTrace`          | `boolean`  | `false`                          | Log every shell-bus message between the extension host and its webviews (very chatty — diagnostics only)                                  |

VS Code configuration holds **connection, local-engine, and diagnostic
settings only** — everything needed to reach (or run) a server, plus debug
switches. All other preferences (pipeline defaults such as TTL and
trace level, app paths, agent integrations) live in the **RocketRide Settings
page** (gear icon → *RocketRide: Settings*): they are workspace settings
stored on the connected server, so they follow you between VS Code and the
cloud workbench. The welcome page shows automatically until a connection is
configured; there is no setting for it.

## Commands

| Command                                    | Description                      |
| ------------------------------------------ | -------------------------------- |
| `RocketRide: Settings`                     | Open extension settings          |
| `RocketRide: Server Monitor`               | View server and pipeline status  |
| `RocketRide: Update API Key`               | Update the stored API key        |
| `RocketRide: Refresh All`                  | Refresh all views                |
| `RocketRide Pipeline: Refresh`             | Refresh the pipeline list        |
| `RocketRide: New App`                      | Create a new app project         |
| `RocketRide: Welcome`                      | Open the welcome page            |

Connect, disconnect, and reconnect are buttons in the sidebar connection panel, not command-palette commands. Creating a pipeline is the **+** button in the sidebar's pipeline list, running and stopping one are the inline buttons on its row, and **Open as Text** is on the pipeline's context menu.

## Links

- [Documentation](https://docs.rocketride.ai/)
- [Discord](https://discord.gg/PMXrtenMsY)
- [GitHub](https://github.com/rocketride-org/rocketride-server)
- [Contributing](https://github.com/rocketride-org/rocketride-server/blob/develop/CONTRIBUTING.md)
- [Security](https://github.com/rocketride-org/rocketride-server/blob/develop/SECURITY.md)

## License

MIT - see [LICENSE](https://github.com/rocketride-org/rocketride-server/blob/develop/LICENSE).
