---
title: Upgrade to Engine 4.0 and Clients 2.0
sidebar_label: Upgrade
description: Upgrade the RocketRide engine to 4.0 and the Python and TypeScript clients to 2.0, then review pipeline changes with rocketride diff.
---

# Upgrade to engine 4.0 and clients 2.0

RocketRide 4.0 is a major release: the engine (the server) is 4.0.0, and the Python, TypeScript and MCP clients are 2.0.0. This page lists what breaks when you move from engine 3.x and clients 1.x, then gives the upgrade steps for each package, and ends with `rocketride diff`, which shows what changed in a `.pipe` file.

The [CHANGELOG](https://github.com/rocketride-org/rocketride-server/blob/develop/CHANGELOG.md) is the full list. Read it, or the notes on the [releases page](https://github.com/rocketride-org/rocketride-server/releases), before each upgrade.

## What changes in 4.0 and 2.0

Check each point before you restart on 4.0.

### Pipelines

- **Every pipeline needs `"schema": 2`.** A whole pipeline must carry `"schema": 2` at its root, beside `components`, as the integer 2. Validate, start, restart and publish refuse a pipeline without it, with the message `This pipeline was saved without its format marker: add "schema": 2 to the pipeline`. The server no longer converts pipelines saved in the old format: add the marker and write the pipeline in the current format.
- **Nothing fills `${...}` any more.** A `${...}` in a pipeline is ordinary text: no server, engine or client replaces it with an environment value, and it reaches the node as written. Model and database keys come from a connection (next point); write any other value in the node's setting.
- **Model keys move to Agent Connections.** The LLM nodes and most other nodes that took a key no longer read one from the pipeline. Add a connection in Settings > Agent Connections and choose it for the node. A run whose node has no connection chosen is refused at start with `TASK_AUTH_REQUIRED`, naming the node.
- **Every node is named with its namespace.** Write `"provider": "rocketride.webhook"`, not `"provider": "webhook"`, and the same full name in a source's `config.type`. Validate and start refuse a bare name with `Pipeline component "<id>" names its node "<name>" without its namespace`. Nothing renames it for you.
- **Component ids cannot contain dots.** A component id must match `[A-Za-z0-9_-]+`. A pipeline with an id such as `llm.1` fails with an error naming the component. Rename it in the `.pipe` file (for example to `llm_1`); nothing renames it for you.

### Clients (Python and TypeScript 2.0)

- **`convert()` is removed.** The 2.0 clients drop `convert()` and its result type (`ConvertResult` in TypeScript, `CONVERT_RESULT` in Python), and the `converted` and `conversion` members of the validate result and the `conversion` member of the publish result. Write pipelines with `"schema": 2` instead of converting them.
- **`env` is ignored.** Neither client sends an environment with a run. Python `submit()` and `restart()` take no `env` (passing one raises `TypeError`), and TypeScript `submit()` and `restart()` have no `env` option. `use()` still accepts `env` in both clients but sends nothing; it is deprecated.
- **No more `tk_` and `pk_` keys.** `use()` no longer returns a `tk_` task token, and runs no longer get a `pk_` public key. The `token` in the `use()` result is now an opaque control id (`=control/<32 hex>`) that is valid only while the run lives, so never store it. The run's stable identity is its `address`, `developerId.pipelineId.source`, which comes back beside it. Every request authenticates with an `rr_` API key.
- **The per-call `team` option is removed** from `submit`, `send`, `pipe` and the SDK methods. Put the team in the address instead (`@<team>/developerId.pipelineId.source`).
- **1.x clients keep working for now.** A 1.x client still connects to engine 4.0, but the task-token commands, `pk_` and `tk_` keys, share links and database transactions do not work from it. Protocol 1 has a sunset: it is switched off once 4.0 has gone 30 days with no protocol-1 login. Move to the 2.0 clients.

### CLI and nodes

- **`rocketride node` is removed.** It had one verb, `convert`, which rewrote a node's `services.json`. Node definitions are read only in the `propertyDefinitions` and `properties` format, so authors of custom nodes rewrite their `services.json` by hand before they upgrade.
- **HTTP doors take an address.** The data endpoints are `POST /webhook/{address}` and `POST /task/data/{address}`. The old `/webhook/{project_id}/{source}` and `/task/data/{project_id}/{source}` paths are gone, and a key in the query string (`?auth=`) is refused: send `Authorization: Bearer rr_...`. [Run RocketRide with curl](/connect/curl) shows the calls.

### Engine settings

- **The engine's settings move to `RR_*`.** A self-hosted engine reads its key from `RR_APIKEY`. An engine that has `ROCKETRIDE_APIKEY` without `RR_APIKEY` refuses to start. Clients keep their names: the CLI and SDKs still read `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY`. [Run the Engine in Docker](/operate/self-hosting/docker#health-and-upgrades) lists the renames for the container.
- **No `ROCKETRIDE_*` variable reaches a pipeline.** Code in a node or a pipeline that reads a `ROCKETRIDE_*` name from its environment now reads nothing.

## 1. See what you run now

```bash
# Engine (needs no key)
curl http://localhost:5565/version

# Python SDK and CLI
pip show rocketride

# TypeScript SDK and CLI, run in the project folder
npm ls rocketride
```

The engine answers `{"status":"OK","data":{"version":"<version>",...}}`. `pip show` prints the installed `Version:`, and `npm ls` prints `rocketride@<version>`.

## 2. Upgrade the Python SDK and CLI

Run this in the virtual environment that holds the package:

```bash
pip install --upgrade "rocketride>=2.0.0"
pip show rocketride
```

The CLI is part of the same package, so it upgrades with it. The package needs Python 3.10 or newer. The `python3` that ships with macOS is 3.9, so create the environment with a newer interpreter.

## 3. Upgrade the TypeScript SDK and CLI

```bash
npm install rocketride@^2.0.0
npm ls rocketride
```

`npm install rocketride` does not put the `rocketride` command on your path; run it as `npx rocketride`. The TypeScript CLI does not include `diff`: that command is in the Python package only.

## 4. Upgrade the engine

- **Docker:** pull the new image, remove the old container and start it again with the 4.0 setting names (`RR_APIKEY`). Task data lives in the `/opt/data` volume. Deploy versions, their history and schedules live in the engine's file store at `/home/rocketride/.rocketlib/store` inside the container, which is not on that volume: mount a volume there too, or they are lost when the container is replaced. [Self-host production agents](/operate/self-hosting/agents#1-run-the-engine-with-docker-compose) has a compose file with both volumes.
- **Native download:** extract the new release into a new, empty runtime directory. Saved connections are in `credentials.json` and `credentials.key` in the old runtime directory: copy both into the new one before the first start, or add the connections again in Settings > Agent Connections. [Self-hosting](/operate/self-hosting) has the install steps.
- **VS Code extension:** the extension manages its own local engine. See [VS Code Extension](/clients/vscode).
- **RocketRide Cloud:** there is nothing to upgrade on your side. Upgrade the SDKs and the CLI you use with it.

Afterwards, run `curl http://localhost:5565/version` again to confirm the new version.

## 5. Re-validate your pipelines

`rocketride validate` checks pipeline files against the engine you are connected to, without running them. It prints one line per file (`agent.pipe: valid`, or `agent.pipe: invalid` followed by the error) and a summary. It exits `0` when every file is valid, `1` when any is invalid, and `2` when no file got a verdict from the engine, for example a single file without `"schema": 2`, which is refused before it is checked:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_your_key   # the RR_APIKEY value your engine was started with
rocketride validate agent.pipe
```

A pipeline without `"schema": 2`, with a dotted component id, or with a node that has no connection chosen fails here with a message that names the fix. On December 20, 2026, on a local engine built from the develop branch (version `4.0.0.11247`, commit `4787e237d7`), `agent.pipe` from step 6 printed this before an Anthropic connection existed (exit `1`). A bare node name is refused first, so with the namespaced names above you reach this message once the names are right. Re-run it on your engine before relying on the exact text:

```text
agent.pipe: invalid
    error: The pipeline needs a credential for "llm_1" (anthropic: no Anthropic connection yet: create one) (llm_1)

Summary: 1 file(s), 0 valid, 1 invalid
```

## 6. Review what changed with rocketride diff

When an upgrade or a teammate edits a `.pipe` file, a plain `git diff` is mostly canvas coordinates. `rocketride diff` compares nodes, wiring and config and leaves layout out. It runs locally and needs no engine or key.

This example changes the model and the loop cap of an agent, then compares the working file with the last commit. Create an empty directory and save this in it as `agent.pipe`. It is a complete agent: a chat source, a RocketRide agent, an Anthropic model, in-run memory and an answers response. The model key is not in the file: to run it, choose an Anthropic connection for `llm_1` in Settings > Agent Connections.

```json
{
  "schema": 2,
  "project_id": "agent",
  "source": "chat_1",
  "components": [
    { "id": "chat_1", "provider": "rocketride.chat", "config": { "hideForm": true, "mode": "Source", "type": "rocketride.chat" } },
    {
      "id": "agent_1",
      "provider": "rocketride.agent_rocketride",
      "config": { "instructions": ["Answer in one short sentence."], "max_waves": 5 },
      "input": [{ "lane": "questions", "from": "chat_1" }]
    },
    {
      "id": "llm_1",
      "provider": "rocketride.llm_anthropic",
      "config": { "model": "claude-haiku-4-5" },
      "control": [{ "classType": "llm", "from": "agent_1" }]
    },
    {
      "id": "memory_1",
      "provider": "rocketride.memory_internal",
      "config": {},
      "control": [{ "classType": "memory", "from": "agent_1" }]
    },
    {
      "id": "response_1",
      "provider": "rocketride.response_answers",
      "config": { "laneName": "answers" },
      "input": [{ "lane": "answers", "from": "agent_1" }]
    }
  ]
}
```

In that directory, commit the file, change the model and `max_waves`, and compare with `HEAD`:

```bash
git init && git add agent.pipe && git commit -m "agent v1"

python3 - <<'EOF'
text = open('agent.pipe').read()
text = text.replace('claude-haiku-4-5', 'claude-sonnet-4-6').replace('"max_waves": 5', '"max_waves": 8')
open('agent.pipe', 'w').write(text)
EOF

rocketride diff --git HEAD agent.pipe
echo "exit code: $?"
```

With the Python client 2.0.0 this prints:

```text
Pipeline diff: 2 nodes changed

Config
  agent_1
    ~ config.max_waves: 5 -> 8
  llm_1
    ~ config.model: claude-haiku-4-5 -> claude-sonnet-4-6
exit code: 1
```

The exit code is `1` when the diff finds a behavior change, `0` when it finds none (it prints `No semantic changes.`), and `2` for a usage error or a file it cannot read. To compare two files on disk, pass both: `rocketride diff old.pipe new.pipe`. [Run agents on local and open-weight models](/guides/local-models#review-the-swap-with-rocketride-diff) compares two agents that use different model nodes.

Other flags: `--markdown` prints a table you can paste into a pull request, `--json` prints a document a script can read, `--exit-zero` exits `0` on a successful run even when it finds changes (errors still exit `2`), and `--include-layout` counts canvas moves too. The [Pipeline Diff](/clients/python/pipe-diff) page documents every flag, the Python API behind the command, and the GitHub Action that posts the diff on pull requests.

## Related

- [Run the Engine in Docker](/operate/self-hosting/docker): image, volume and upgrade commands.
- [Self-hosting](/operate/self-hosting): the native download.
- [CLI reference](/connect/cli): every command and flag.
- [Python SDK](/clients/python) and [TypeScript SDK](/clients/typescript).
