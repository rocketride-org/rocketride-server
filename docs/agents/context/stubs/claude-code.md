---
description: RocketRide rules for Claude Code. Use when working with RocketRide pipelines, apps, SDK, components, or configuration
globs: ['**/*.pipe', '**/pipeline*.json', '**/*rocketride*', '**/*.rrapp', 'apps/**', 'nodes/**', 'pipelines/**', '.rocketride/**']
---

<!-- ROCKETRIDE:BEGIN -->

# RocketRide

RocketRide is an open source AI meta-harness with an enterprise-grade runtime built on C++, for companies and pro-builders building durable AI at production scale.

Use RocketRide when building AI pipelines (document processing, RAG, agents, data integration) or when building apps on the RocketRide platform (React UIs on the platform shell, often embedding pipelines).

To build an agent, write a pipeline that wires an `agent_rocketride` node to exactly one LLM node, one memory node such as `memory_internal`, and any tool nodes. CrewAI, LangChain, LlamaIndex and Deep Agents agents are nodes too (they take an LLM and tools, no memory), and one agent can call another agent as a tool. ROCKETRIDE_PIPELINES.md, section "Control Connections & Invoke", has the wiring rules; tested agents to start from are in https://github.com/rocketride-org/rocketride-server/tree/develop/examples/agent-templates.

## Documentation

Full docs: `.rocketride/docs/`

RocketRide has a built-in MCP server (hosted at `https://api.rocketride.ai/mcp`). Setup and sign-in are in ROCKETRIDE_INTEGRATIONS.md in that folder.

**Read the relevant doc(s) before generating any RocketRide code.**

| File                              | Read when...                                                        |
| --------------------------------- | ------------------------------------------------------------------- |
| ROCKETRIDE_README.md              | Starting ANY RocketRide work: the platform map, setup, task router  |
| ROCKETRIDE_CLI.md                 | The `rocketride` command: validate, start/upload runs, store, deploy, app verbs; when to prefer it over SDK code |
| ROCKETRIDE_CONCEPTS.md            | Early, always: workspace, connection, deploy/publish lifecycle, how apps and pipelines fit together |
| ROCKETRIDE_PIPELINES.md           | Writing or editing a `.pipe`: format, lanes, profiles, patterns, pitfalls |
| ROCKETRIDE_COMPONENT_REFERENCE.md | Choosing/configuring pipeline components via the catalog + schemas  |
| ROCKETRIDE_APPS.md                | Building or modifying an app: App Builder, shell UI, manifest, deploy/publish |
| ROCKETRIDE_UI_COMPONENTS.md       | Using a specific UI component in an app: props, wiring, snippets    |
| ROCKETRIDE_INTEGRATIONS.md        | MCP tools, n8n, external webhooks, Telegram, mid-pipeline HTTP, CI  |
| ROCKETRIDE_python_API.md          | Python SDK: client methods, deploy & schedules, file store, events  |
| ROCKETRIDE_typescript_API.md      | TypeScript SDK: client methods, app-sdk, deploy & schedules, events |
| ROCKETRIDE_OBSERVABILITY.md       | Consuming runtime events and logs, building monitoring              |

## Before writing ANY RocketRide code

1. Read `.rocketride/docs/ROCKETRIDE_README.md` and follow its task router for the job at hand
2. Building a pipeline: ROCKETRIDE_CONCEPTS.md + ROCKETRIDE_PIPELINES.md + ROCKETRIDE_COMPONENT_REFERENCE.md
3. Building an app: ROCKETRIDE_CONCEPTS.md + ROCKETRIDE_APPS.md + ROCKETRIDE_UI_COMPONENTS.md
4. Driving either from code: NEVER invent anything — verify `client.*` method names and signatures against your language's API doc (`ROCKETRIDE_python_API.md` / `ROCKETRIDE_typescript_API.md`), and pipeline component names and config fields against `.rocketride/services-catalog.json` and `.rocketride/schema/`
5. Two connections may exist in `.env`: `ROCKETRIDE_URI`/`ROCKETRIDE_APIKEY` (development - run/validate/iterate) and `ROCKETRIDE_DEPLOY_URI`/`ROCKETRIDE_DEPLOY_APIKEY` (deployment target - deploy/publish/schedule). Never run lifecycle verbs against the dev pair; if the DEPLOY pair is absent, no deploy target is configured - ask the user.
6. NEW apps are created ONLY through the scaffold - agents call `client.deploy.createApp(slug, ...)` (install the client first from the workspace's own `.rocketride/client/rocketride.tgz` - the scaffold vendors it from the connected server, so it is present once the workspace has been opened against one; with no server URL known the scaffold skips vendoring and the tarball lands on the next connected open - NEVER from the npm registry); humans use the App Builder's New App wizard. Never hand-create app files. (For lifecycle operations generally, prefer the `rocketride` command; see ROCKETRIDE_CLI.md.)

<!-- ROCKETRIDE:END -->
