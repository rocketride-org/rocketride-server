---
title: RocketRide for coding agents
sidebar_label: Use from a coding agent
description: Start page for coding agents. Connect to the hosted MCP server with browser sign-in or an rr_ API key, or run the engine locally and use it from the CLI, SDK or MCP.
---

# RocketRide for coding agents

This page is the shortest path for a coding agent (or the person driving one) to start using RocketRide. Each section is a few lines of copy-paste commands with a link to the page that has the detail.

## Connect to the hosted MCP server

The quickest start installs nothing. RocketRide Cloud serves MCP at:

```text
https://api.rocketride.ai/mcp
```

Add that URL to your MCP client and sign in through your browser when it prompts you. No key is needed. In Claude Code, run `/mcp` first: if your claude.ai account already has the RocketRide connector, it is listed there, so use it. Otherwise run this command, then run `/mcp` to sign in ([Connect a Client](/connect/mcp/http/connect) covers other clients):

```bash
claude mcp add --transport http rocketride --scope user https://api.rocketride.ai/mcp
```

If your client cannot sign in through a browser, or for CI and scripts, send a RocketRide API key as a bearer token instead:

```text
Authorization: Bearer rr_...
```

Create the key on the **API Keys** page of your account in the RocketRide web app, then export it in your shell:

```bash
export ROCKETRIDE_APIKEY=rr_...
```

Claude Code with a key (your shell fills in the key, so Claude Code saves the key itself in its settings):

```bash
claude mcp add --transport http rocketride https://api.rocketride.ai/mcp \
  --header "Authorization: Bearer $ROCKETRIDE_APIKEY"
```

Cursor, in `~/.cursor/mcp.json` (Cursor reads the variable from the environment it starts with: set it in your shell profile and restart Cursor, or start Cursor from the terminal where you exported it):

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

Codex, in `~/.codex/config.toml` (Codex sends the value of the named variable as the bearer token):

```toml
[mcp_servers.rocketride]
url = "https://api.rocketride.ai/mcp"
bearer_token_env_var = "ROCKETRIDE_APIKEY"
```

To check the connection, ask the agent "Which RocketRide components can I use?" It should call `search`, then `execute_read` with the `list_components` function, and list them.

Every tool is listed on [Tools](/connect/mcp/http/tools). A pipeline that calls a model provider takes the provider key from a connection: the model node names it in its config (`"connection": "Anthropic"`), and you add a connection by that name in Settings > Agent Connections, as in [Build your first agent](/quickstart/first-agent). The `credentials.types` function gives each kind's standard connection name, and `credentials.list` shows whether your runs find a connection by it.

## Give a pipeline a model key

A pipeline that calls a model provider holds no provider key, and neither does
your shell. The key is a field of a connection in Settings > Agent Connections,
stored encrypted. The model node names the connection in its config, and a run
looks that name up as your own connection, then your home team's, then the
workspace's. The steps are the same for Anthropic and OpenAI; only the model
node differs:

```json
{ "id": "llm", "provider": "rocketride.llm_anthropic", "config": { "connection": "Anthropic", "model": "claude-sonnet-5-5" } }
```

```json
{ "id": "llm", "provider": "rocketride.llm_openai", "config": { "connection": "OpenAI", "model": "gpt-6.1-terra" } }
```

- **RocketRide Cloud**: open Settings > Agent Connections in the web app at
  `cloud.rocketride.ai` and add an Anthropic or OpenAI connection. Keep the
  name the screen offers (`Anthropic` or `OpenAI`), so it matches the name the
  node gives.
- **Over MCP** (hosted or local): keys never travel over MCP. You add the
  connection in Settings > Agent Connections, and the agent calls `search`,
  then `execute_read` with the `validate` function before it runs the pipeline.
  The `credentials.types` function gives each kind's standard connection name,
  and `credentials.list` shows whether your runs find a connection by it.
- **From code**: `client.credentials.create()` in the Python SDK adds a
  connection, as the Settings screen does (see
  [Connections](/clients/python/credentials)).

A node that takes a connection and names none is refused. When no level has a
connection by the name the node gives, `validate` prints
`connection: llm: no Anthropic connection called "Anthropic" is available to you`
and a run is refused with `TASK_AUTH_REQUIRED`. The full walk-through, with both
providers side by side, is [Build your first agent](/quickstart/first-agent).

## What RocketRide is

RocketRide is an open source AI meta-harness with an enterprise-grade runtime built on C++, for companies and pro-builders building durable AI at production scale. Designed for professional software developers and technical builders, whether solo or teams or organizations, to enable them to easily build, stage, test, publish and maintain agents and AI-enabled applications that scale in production. Leverage directly from an IDE with the VS Code extension, from the terminal with the CLI, from code with the Python or TypeScript SDK, or dynamically using the MCP server.

You build agents with it: an agent is a pipeline with an agent node (`agent_rocketride`, or a CrewAI,
LangChain, LlamaIndex or Deep Agents node) wired to a model and tools, and one agent can call another
agent as a tool.

Open source, MIT licensed. Nodes cover LLM providers, vector stores, OCR, NER, PII anonymization and more.

## Official identifiers

RocketRide is sometimes written "Rocket Ride". These are the real ones; look-alikes exist.

- GitHub: [rocketride-org/rocketride-server](https://github.com/rocketride-org/rocketride-server). The organization is `rocketride-org` and the default branch is `develop`.
- Packages: `pip install rocketride` on PyPI (needs Python 3.10 or newer; on Python 3.8 and 3.9 pip installs an outdated 1.0 release, and older Pythons find no release) and `npm install rocketride` on npm.
- Domains: `rocketride.ai` (site), `docs.rocketride.ai` (docs), `cloud.rocketride.ai` (RocketRide Cloud) and `api.rocketride.ai/mcp` (hosted MCP server).
- The open source code lives only in `rocketride-org`. Older releases (for example PyPI 1.6.0) link `github.com/rocketride-ai/rocketride-server`, an old repository URL that redirects to `rocketride-org/rocketride-server`. The separate `github.com/rocketride-ai` organization page does not redirect and is not the official one. The domain `rocketride.io` is not ours.

## Run the engine locally

There are four ways to run the engine. Pick one:

- [VS Code extension](/clients/vscode): for people working in an editor. It downloads and manages a local engine for you. See [Build in your IDE](/quickstart/ide-walkthrough).
- [Native download](/operate/self-hosting): for machines without Docker. Download the engine archive for Linux, macOS or Windows and run it directly.
- [RocketRide Cloud](#connect-to-the-hosted-mcp-server): for when you do not want to run anything locally. See the hosted MCP section above, and [Use the CLI with RocketRide Cloud](#use-the-cli-with-rocketride-cloud) below.
- [Docker](/operate/self-hosting/docker): for any machine that runs Docker. The rest of this page uses it, because the command is the same everywhere.

The engine ships as a container image. If a container named `rocketride-engine` already exists (the VS Code extension creates one with this name), do not remove it. Either use that engine and skip this step, or give this one another name and host port. Then run:

```bash
docker run -d -i --name rocketride-engine --platform linux/amd64 \
  -p 127.0.0.1:5565:5565 \
  -v rocketride-data:/opt/data \
  --restart unless-stopped \
  --stop-timeout 30 \
  -e RR_APIKEY=rr_local \
  -e RR_MCP_ENGINE_URI=ws://127.0.0.1:5565 \
  ghcr.io/rocketride-org/rocketride-engine:latest
```

To run it next to an existing engine, change only `--name` and the host side of `-p` (for example `127.0.0.1:5566:5565`). Leave `-e RR_MCP_ENGINE_URI=ws://127.0.0.1:5565` in the Docker command as it is: that address is inside the container. Add `-e MCP_RESOURCE_IDENTIFIER=http://localhost:5566/mcp` (with your host port): the links the MCP server returns for uploads name the port inside the container otherwise, which on your machine is the other engine. The file-drop page link the same tools return keeps the port inside the container; open it on your host port. Then use the new host port everywhere below that shows `localhost:5565`: the health check, the `ROCKETRIDE_URI` you export in your shell, and the MCP address.

- The command is the same on every machine. The image is amd64 only: `--platform linux/amd64` is required on Apple Silicon (Docker runs it under emulation, and the port can take 15 seconds or more to answer there) and has no effect on Intel or AMD machines.
- `RR_APIKEY=rr_local` sets the key clients must send. It is the engine's own setting: `ROCKETRIDE_APIKEY` is what a client sends, and an engine that has `ROCKETRIDE_APIKEY` without `RR_APIKEY` refuses to start. The value can be any string that starts with `rr_`: the built-in MCP server refuses other values, and the CLI and SDK must send the same one.
- `RR_MCP_ENGINE_URI=ws://127.0.0.1:5565` tells the engine's MCP server to run tool calls against this engine. Setting it is always safe (see [Use it over MCP locally](#use-it-over-mcp-locally)).
- Engine images before 4.0 read these two settings as `ROCKETRIDE_APIKEY` and `ROCKETRIDE_URI`. On image 3.6.0 and earlier, an engine that is not bound to localhost and has neither that address nor `MCP_RESOURCE_IDENTIFIER` connects tool calls to RocketRide Cloud instead.

More: [Run the Engine in Docker](/operate/self-hosting/docker).

## Check it is up

```bash
curl http://localhost:5565/version
```

It answers 200 with `{"status":"OK","data":{"version":"..."}}` and needs no key. Every other unknown path, such as `/ping`, answers 401.

## Use it from the CLI or SDK

Install the Python package (Python 3.10 or newer) in a virtual environment. It installs the `rocketride` command while the environment is active. The commands are joined with `&&`, so the block stops at the first line with a clear message if `python3` is too old (the `python3` that ships with macOS is 3.9); if it stops, use a newer interpreter in both places, for example `python3.12`:

```bash
python3 -c "import sys; sys.exit(None if sys.version_info >= (3, 10) else 'RocketRide needs Python 3.10 or newer')" &&
python3 -m venv .venv &&
source .venv/bin/activate &&
pip install rocketride
```

For Node, use `npx rocketride`. `npm install rocketride` does not put the command on your path. Node users run every `rocketride` command on this page as `npx rocketride`.

Point the client at the engine. The key must match the one the engine was started with:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_local
```

Save this pipeline as `code.pipe`. Its `project_id` names the pipeline; the engine refuses a pipeline without one. It reads a source file, splits it into its functions and classes, and fingerprints it, all in two branches from one input. It needs no model provider key and no account:

```bash
cat > code.pipe <<'EOF'
{
  "components": [
    { "id": "in", "provider": "rocketride.webhook", "config": {} },
    { "id": "parse", "provider": "rocketride.parse", "config": {}, "input": [{ "lane": "tags", "from": "in" }] },
    { "id": "code", "provider": "rocketride.preprocessor_code", "config": {}, "input": [{ "lane": "text", "from": "parse" }] },
    { "id": "parts", "provider": "rocketride.response_documents", "config": {}, "input": [{ "lane": "documents", "from": "code" }] },
    { "id": "text", "provider": "rocketride.response_text", "config": {}, "input": [{ "lane": "text", "from": "parse" }] },
    { "id": "hash", "provider": "rocketride.hash", "config": {}, "input": [{ "lane": "tags", "from": "in" }] },
    { "id": "sum", "provider": "rocketride.response_hash", "config": {}, "input": [{ "lane": "tags", "from": "hash" }] }
  ],
  "source": "in",
  "schema": 2,
  "project_id": "code-example"
}
EOF
```

Validate it and start it:

```bash
rocketride validate code.pipe
rocketride start --pipeline ./code.pipe
```

`start` prints a task token and exits; the pipeline keeps running on the engine. Stop it before the next step with `rocketride stop --token <token>`. It does not print an address. The token is what you pass to `rocketride stop --token <token>`, `rocketride upload --token <token>`, and `client.send(token, ...)` in the SDK. Keep `"source": "in"`: this example's webhook has an empty config, so the engine cannot work out the source by itself. Without it, `start` fails even though `validate` passes. The error is `Pipeline has no source. Select a source component or add a node configured as a source.` (on engine 3.6.0 and earlier: `Pipeline does not have a source component defined`). Engines newer than 3.6.0 also warn at `validate`: `Pipeline has no source component: ...`.

### Send code and read the reply

This script starts `code.pipe`, sends a short Python file, prints each result, checks all three and stops the task. It reads `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` from the environment, so run it in the same shell and folder:

```python
import asyncio
import hashlib
from rocketride import RocketRideClient

SOURCE = b"""import os


class Greeter:
    def hello(self, name):
        return "hi " + name


def add(a, b):
    return a + b
"""


async def main():
    async with RocketRideClient() as client:
        result = await client.use(filepath='code.pipe')
        token = result['token']
        out = await client.send(token, SOURCE, objinfo={'name': 'greeter.py'})
        await client.terminate(token)

    parts = [doc['page_content'] for doc in out['documents']]
    for part in parts:
        print(repr(part))
    print(repr(out['text'][0]))
    print(out['hash'][0][:16] + '...')

    assert len(parts) == 4
    assert any(part.startswith('def add') for part in parts)
    assert SOURCE.decode() in out['text'][0]
    assert out['hash'][0] == hashlib.sha512(SOURCE).hexdigest()
    print('ok')


asyncio.run(main())
```

It prints:

```text
'import os'
'class Greeter:\n    def hello(self, name):\n        return "hi " + name'
'def hello(self, name):\n        return "hi " + name'
'def add(a, b):\n    return a + b'
'import os\n\n\nclass Greeter:\n    def hello(self, name):\n        return "hi " + name\n\n\ndef add(a, b):\n    return a + b\n\n\n\n'
9b3ea02fd87ae7bd...
ok
```

The reply has three results, each from its own node:

- `documents` (`response_documents`, after `preprocessor_code`): one document for the import, the class, the method and the function. The method shows up twice, once inside the class and once on its own. The check is 4 documents and one starts with `def add`.
- `text` (`response_text`, after `parse`): the text the parser read from the file, which holds the source you sent (with a few extra newlines at the end). The check is that the source is inside it.
- `hash` (`response_hash`, after `hash`): the SHA-512 fingerprint of the bytes you sent. The check recomputes it with `hashlib` and compares.

Both branches start from the `tags` lane of the webhook. A branch that reads another lane of the same source can return nothing for the other branch, with no error.

The pipeline needs no model provider key and no account. A first run on a fresh engine took about 13 seconds on a laptop, and later runs took 5 to 9 seconds. Starting the engine is separate and not counted.

More: [Run from the CLI](/quickstart/cli), [CLI Reference](/connect/cli), [Python SDK](/clients/python), [TypeScript SDK](/clients/typescript).

## Use it over MCP locally

A running engine serves MCP at `http://localhost:5565/mcp`. Send the key you started the engine with as a bearer token:

```text
Authorization: Bearer rr_local
```

Claude Code:

```bash
claude mcp add --transport http rocketride-local http://localhost:5565/mcp --header "Authorization: Bearer rr_local"
```

On engine image 3.6.0 and earlier, when neither `ROCKETRIDE_URI` (the name those images read; it is `RR_MCP_ENGINE_URI` from 4.0) nor `MCP_RESOURCE_IDENTIFIER` is set on a Docker engine (or any engine not bound to localhost), `initialize` and `tools/list` still work, but every tool call connects to RocketRide Cloud and fails with `Invalid or revoked API key`. Start the engine with the command above to avoid this. A local Docker engine lists the same five tools; the `send_files` function needs a loopback bind.

## Build an agent with Claude Code

Claude Code can write an agent as a `.pipe` file, validate it against the engine and run it. This section uses the local engine, the virtual environment and the `rocketride-local` MCP server from the sections above, with the key `rr_local`.

### Give Claude Code the docs

In your project folder, with the virtual environment active:

```bash
rocketride init --uri ws://localhost:5565 --apikey rr_local --no-deploy
```

`init` signs in and saves `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` to `.env`, syncs the component catalog, installs the RocketRide agent docs into `.rocketride/docs/`, writes a `CLAUDE.md` stub that points Claude Code at them, and adds its entries to `.gitignore`. See the [CLI reference](/connect/cli#init-and-login).

### Ask for an agent, then check it

A prompt such as this is enough:

> Create `agent.pipe`: a chat source that feeds a RocketRide agent with an Anthropic model on the connection called Anthropic and in-run memory, answering in one short sentence. Validate it with the rocketride MCP server.

Claude Code looks up the components, writes the file and calls `search`, then `execute_read` with the `validate` function. The file it should produce is like the [example agent](/guides/agent-to-production#the-agent), with `"schema": 2` at its root and `"connection": "Anthropic"` in the model node's config. To see the verdict on its own, first add `mcp.json` to `.gitignore` (`echo mcp.json >> .gitignore`), because the file holds the engine key, then save the server definition as `mcp.json` (`{"mcpServers":{"rocketride-local":{"type":"http","url":"http://localhost:5565/mcp","headers":{"Authorization":"Bearer rr_local"}}}}`) and run:

```bash
claude -p "Use the rocketride-local MCP server: call search, then execute_read with the validate function, passing the contents of agent.pipe as the pipeline. Reply with only the verdict." \
  --mcp-config mcp.json --strict-mcp-config \
  --allowedTools "mcp__rocketride-local__search,mcp__rocketride-local__execute_read,Read"
```

The `validate` function returns `errors` and `warnings`, both empty for a clean pipeline. Until you, your home team or your workspace has an Anthropic connection called `Anthropic`, it reports that `llm_1` finds no connection: add one by that name in Settings > Agent Connections. That page is in the [VS Code extension](/clients/vscode): to use this Docker engine from it, choose Direct Connect, set Host URL to `http://localhost:5565` and API Key to `rr_local`. Without Claude Code, `rocketride validate agent.pipe` gives the same verdict.

### Run the agent

The model's API key is not in the file or your shell: it is the `Anthropic` connection that `llm_1` names.

```python
import asyncio
from rocketride import RocketRideClient
from rocketride.schema import Question


async def main():
    async with RocketRideClient() as client:
        result = await client.use(filepath='agent.pipe')
        token = result['token']
        question = Question()
        question.addQuestion('What does an agent runtime do, in one sentence?')
        try:
            response = await client.chat(token=token, question=question)
        finally:
            await client.terminate(token)
    print(response['answers'][0])


asyncio.run(main())
```

Save it as `run.py` and run `python run.py` in the shell where you exported `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY`. It prints the model's one-sentence answer. Claude Code can write and run this script for you.

The same `agent.pipe` runs on RocketRide Cloud by changing `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY`. Your local connection stays on the local engine, so on Cloud add an Anthropic connection called `Anthropic` in Settings > Agent Connections (unless your team or workspace has one) and validate the file before you run it; without one the run is refused with `TASK_AUTH_REQUIRED`, naming the node. When you change the file later, `rocketride diff --git HEAD agent.pipe` shows what changed; see [Upgrade from 3.6](/operate/self-hosting/upgrade-from-3-6#6-review-what-changed-with-rocketride-diff). To take the agent further (deploy, roll back, read its runs), follow [Take an Agent to Production](/guides/agent-to-production).

## Use the CLI with RocketRide Cloud

The hosted MCP server is covered in [Connect to the hosted MCP server](#connect-to-the-hosted-mcp-server) at the top of this page. For the CLI against RocketRide Cloud, `rocketride login --uri https://api.rocketride.ai` signs in through the browser and saves `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` (and the `ROCKETRIDE_DEPLOY_*` pair) to `.env`. Without a browser, create a key in the web app and run `rocketride login --uri https://api.rocketride.ai --apikey <key>`. Run `unset ROCKETRIDE_URI ROCKETRIDE_APIKEY` first if you exported them in the steps above: a value exported in the shell wins over the one `login` saves to `.env`, so the CLI would keep talking to the local engine.

More: [Connect a Client](/connect/mcp/http/connect) and [HTTP MCP Server](/connect/mcp/http). For a walkthrough that builds, validates and runs an agent from Claude Code, see [Build an agent with Claude Code](#build-an-agent-with-claude-code).

## Environment variables

The SDKs and the CLI read the same two variables.

| Variable | Local engine | RocketRide Cloud |
| --- | --- | --- |
| `ROCKETRIDE_URI` | `ws://localhost:5565` | `wss://api.rocketride.ai` |
| `ROCKETRIDE_APIKEY` | the same value the engine was started with (any non-empty value if the engine has none) | your `rr_` API key |

## Component names

Take a pipeline's `provider` values from the MCP `list_components` function (`search`, then `execute_read`) or from the [component reference](/nodes), not from memory. For example, the MCP `validate` function accepts `response_text` as the response component.

## Machine-readable docs

- [`/llms.txt`](https://docs.rocketride.ai/llms.txt): an index of every page with a one-line description.
- [`/llms-start.txt`](https://docs.rocketride.ai/llms-start.txt): a smaller bundle of the pages needed to get started (quickstart, coding agents, concepts, MCP, clients and the CLI).
- [`/llms-full.txt`](https://docs.rocketride.ai/llms-full.txt): the full text of every page in one file.
- Any page as markdown: drop the trailing slash from its URL and add `.md`, for example `https://docs.rocketride.ai/quickstart.md`.

## Go deeper

- [Quickstart](/quickstart): pick the IDE, SDK or CLI path.
- [Pipelines](/concepts/pipelines) and [Nodes](/concepts/nodes): the core concepts.
- [Agents & Tools](/concepts/agents-tools-skills): how agents are wired.
- [Build your first agent](/quickstart/first-agent) and [Agent Templates](/examples/agent-templates): an agent built as a pipeline, from a short Python program or a tested template.
- [Pipeline JSON Reference](/reference/pipeline-reference): the `.pipe` format.
