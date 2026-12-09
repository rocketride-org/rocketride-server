---
title: Upgrade the Engine, SDKs and CLI
sidebar_label: Upgrade
description: Upgrade the RocketRide engine, the Python and TypeScript SDKs and the CLI, then use rocketride diff to review what changed in a .pipe file.
---

# Upgrade the engine, SDKs and CLI

The engine, the Python SDK and the TypeScript SDK are separate packages with their own version numbers. Upgrade each one the way you installed it, then check the result and re-validate your pipelines. This page covers each step, and ends with `rocketride diff`, which shows what changed in a `.pipe` file between two versions. If you are moving from engine 3.x, read [From 3.x to 4.0](#from-3x-to-40) first.

We aim to follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html); the [CHANGELOG](https://github.com/rocketride-org/rocketride-server/blob/develop/CHANGELOG.md), in the Keep a Changelog format, lists breaking changes. Read it, or the release notes on the [releases page](https://github.com/rocketride-org/rocketride-server/releases), before each upgrade.

## From 3.x to 4.0

Engine 4.0 changes how the engine reads its own settings and where model keys live. Check each point before you restart on 4.0:

- **The engine's settings are renamed.** The engine reads its key from `RR_APIKEY`. An engine that has `ROCKETRIDE_APIKEY` without `RR_APIKEY` refuses to start. The built-in MCP server reads `RR_MCP_ENGINE_URI` (it was `ROCKETRIDE_URI`) and `RR_MCP_ENGINE_AUTH` (it was `ROCKETRIDE_AUTH`), and without `RR_MCP_ENGINE_AUTH` it uses `RR_APIKEY`. Do not also pass the engine's key as `ROCKETRIDE_APIKEY`: every `ROCKETRIDE_*` variable in the engine's environment reaches pipeline tasks, and `RR_APIKEY` is kept out of them. Clients keep their names: the CLI and SDKs still read `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY`. [Run the Engine in Docker](/operate/self-hosting/docker#health-and-upgrades) lists the renames for the container.
- **Model keys move to Agent Connections.** The LLM nodes and most other nodes that took a key no longer hold one: a saved pipeline's `apikey` is dropped when the engine converts it, and a run whose node has no connection is refused. For each pipeline, run `rocketride validate` (the first run reports that the node needs a connection), add a connection in Settings > Agent Connections and choose it for the node, validate again, then run it. The choice is stored under the pipeline's `project_id`, so keep that id stable.
- **Component ids cannot contain dots.** An id must use only letters, digits, `_` and `-`. A pipeline with an id such as `llm.1` fails with an error naming the component; rename it in the `.pipe` file (for example to `llm_1`), since nothing renames it for you.
- **Upgrade the SDKs and the CLI with the engine.** Older clients still connect, but the task-token commands and the `pk_` and `tk_` keys they use no longer work on 4.0. Upgrade them in the same change, as sections 2 and 3 describe.
- **Keep the deploy store.** Deploy versions, their history and schedules are in the engine's file store, not in `/opt/data`. On Docker, mount a volume for it ([Persistence](/operate/self-hosting/docker#persistence)) and carry over the old records as section 4 describes.

## 1. See what you run now

```bash
# Engine (needs no key)
curl http://localhost:5565/version

# Python SDK and CLI
pip show rocketride

# TypeScript SDK and CLI, run in the project folder
npm ls rocketride
```

The engine answers `{"status":"OK","data":{"version":"<version>",...}}` with your build's number. `pip show` prints the installed `Version:` and `npm ls` prints `rocketride@<version>`.

## 2. Upgrade the Python SDK and CLI

Run this in the virtual environment that holds the package:

```bash
pip install --upgrade rocketride
pip show rocketride
```

`pip install rocketride==1.4.0` followed by `pip install --upgrade rocketride` moves an environment to the latest release. The CLI is part of the same package, so it upgrades with it. A new subcommand shows up right away. For example, `rocketride diff` is not in 1.4.0 (it answers `invalid choice: 'diff'`) and is in 1.5.0 and later.

The Python package needs Python 3.10 or newer. The `python3` that ships with macOS is 3.9; use a newer interpreter to create the environment.

## 3. Upgrade the TypeScript SDK and CLI

```bash
npm install rocketride@latest
npm ls rocketride
```

`npm install rocketride` does not put the `rocketride` command on your path; run it as `npx rocketride`. The TypeScript CLI does not include `diff`: that command is in the Python package only.

## 4. Upgrade the engine

How you upgrade depends on how you run it:

- **Docker:** pull the new image, remove the old container and start it again with the same command with the 4.0 renames ([From 3.x to 4.0](#from-3x-to-40)). Task data lives in the `/opt/data` volume. Deploy versions, their history and schedules live in the engine's file store, which needs its own volume: [Persistence](/operate/self-hosting/docker#persistence) has the mount and the one-time owner fix. If the old container has no store volume, stop it and copy its records out before you remove it (the `&&` keeps the container if the copy fails), then restore them into the new volume before you start the new container:

  ```bash
  docker stop <old-container> && \
    docker cp <old-container>:/home/rocketride/.rocketlib/store ./store-backup && \
    docker run --rm -v rocketride-store:/store -v "$PWD/store-backup":/backup alpine \
      sh -c 'cp -a /backup/. /store/ && chown -R 1000:1000 /store' && \
    docker rm <old-container>
  ```

  `./store-backup` must not exist yet, or `docker cp` puts the copy inside it. Each step runs only if the one before it worked, so a failed copy leaves the old container in place.

  Then start the new container with the store mount and check `rocketride deploy list`. Connections (Settings > Agent Connections) are in neither volume: a self-hosted engine keeps them in `credentials.json` and `credentials.key` in the engine's own directory, so add them again after the container is recreated, then validate each pipeline and choose them for its nodes again. A scheduled run that comes due before its connections are chosen again is refused and not retried; the next one runs as usual. To skip none, pause schedules with `rocketride deploy schedule pause <project> <source>` before you stop the old container, and resume them once the connections are chosen.
- **Native download:** extract the new release into a new, empty runtime directory and put its node archive beside it. Saved connections are in `credentials.json` and `credentials.key` in the old runtime directory: copy both into the new one before the first start, or add the connections again in Settings > Agent Connections. [Self-hosting](/operate/self-hosting) explains which nodes to carry over.
- **VS Code extension:** the extension manages its local engine. See [VS Code Extension](/clients/vscode).
- **RocketRide Cloud:** nothing to upgrade on your side. Upgrade the SDKs and the CLI you use against it.

After an upgrade, run `curl http://localhost:5565/version` again to confirm the new version, and re-run your pipelines. If the SDK and engine disagree about something, upgrade both to current releases before you debug further.

## 5. Re-validate your pipelines

`validate` checks pipeline files against the engine you are connected to, without running them. Use any `.pipe` file you have; section 6 has a complete `agent.pipe`:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_local   # the key your engine was started with
rocketride validate agent.pipe
```

```text
agent.pipe: valid

Summary: 1 file(s), 1 valid, 0 invalid
```

## 6. Review what changed with rocketride diff

When an upgrade, or a teammate, edits a `.pipe` file, a plain `git diff` is mostly canvas coordinates. `rocketride diff` compares nodes, wiring and config and leaves layout out. It runs locally and needs no engine or key.

This example changes the model and the loop cap of an agent, then diffs the working file against the last commit. Create a new, empty directory and save this in it as `agent.pipe`. It is a complete agent: a chat source, an agent, an Anthropic model, in-run memory and an answers response. The model key is not in it: to run it, validate it first, then choose an Anthropic connection for `llm_1` in Settings > Agent Connections.

```json
{
  "project_id": "agent",
  "components": [
    { "id": "chat_1", "provider": "chat", "config": { "hideForm": true, "mode": "Source", "parameters": {}, "type": "chat" } },
    {
      "id": "agent_1",
      "provider": "agent_rocketride",
      "config": { "instructions": ["Answer in one short sentence."], "max_waves": 5, "parameters": {} },
      "input": [{ "lane": "questions", "from": "chat_1" }]
    },
    {
      "id": "llm_1",
      "provider": "llm_anthropic",
      "config": { "model": "claude-haiku-4-5", "parameters": {} },
      "control": [{ "classType": "llm", "from": "agent_1" }]
    },
    {
      "id": "memory_1",
      "provider": "memory_internal",
      "config": { "type": "memory_internal" },
      "control": [{ "classType": "memory", "from": "agent_1" }]
    },
    {
      "id": "response_1",
      "provider": "response_answers",
      "config": { "laneName": "answers" },
      "input": [{ "lane": "answers", "from": "agent_1" }]
    }
  ],
  "source": "chat_1"
}
```

In that directory, commit it, change the model and `max_waves`, and diff against `HEAD`:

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

```text
Pipeline diff: 2 nodes changed

Config
  agent_1
    ~ config.max_waves: 5 -> 8
  llm_1
    ~ config.model: claude-haiku-4-5 -> claude-sonnet-4-6
exit code: 1
```

The exit code is `1` when the diff finds a behavior change, `0` when it finds none, and `2` for a usage error or an unreadable file. Add `--markdown` for a table you can paste into a pull request, `--json` for a document a script can read, `--exit-zero` to exit `0` on a successful run even when it finds changes (errors still exit `2`), and `--include-layout` to count canvas moves too. To compare two files on disk, pass both: `rocketride diff old.pipe new.pipe`.

The [Pipeline Diff](/clients/python/pipe-diff) page documents every flag, the Python API behind the command, and the GitHub Action that posts the diff on pull requests.

## Related

- [Run the Engine in Docker](/operate/self-hosting/docker): image, volume and upgrade commands.
- [Self-hosting](/operate/self-hosting): the native download and its upgrade steps.
- [CLI reference](/connect/cli): every command and flag.
- [Python SDK](/clients/python) and [TypeScript SDK](/clients/typescript).
