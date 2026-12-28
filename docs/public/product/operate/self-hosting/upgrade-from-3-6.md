---
title: Upgrade from 3.6
description: Move from engine 3.x and clients 1.x to engine 4.0 and clients 2.0. What a 3.6 pipeline needs before 4.0 runs it, what the clients and CLI drop, the upgrade steps, and rocketride diff.
---

# Upgrade from 3.6

RocketRide 4.0 is a major release: the engine (the server) is 4.0.0, and the
Python, TypeScript and MCP clients are 2.0.0. This page lists what breaks when
you move from engine 3.x and clients 1.x, then gives the
[upgrade steps](#upgrade-steps) for each package. The
[CHANGELOG](https://github.com/rocketride-org/rocketride-server/blob/develop/CHANGELOG.md)
is the full list; read it, or the notes on the
[releases page](https://github.com/rocketride-org/rocketride-server/releases),
before each upgrade.

The 4.0 server reads one pipeline format. A pipeline saved on 3.6 is in the
older format, and nothing converts it: not the server, the engine, an editor or
a client. Rewrite each pipeline you keep, as the next sections describe, before
you validate, run or publish it on 4.0.

## The format marker

Every whole pipeline carries `"schema": 2` at its root, beside `components`.
It must be a number with an integer value of at least 2 (write `2`; `2.0` is the same marker):
a fraction, a number below 2, a boolean, a string and `null` do not count.

```json
{
	"schema": 2,
	"components": []
}
```

A pipeline without it is refused at validate, start, restart and publish with:

```text
This pipeline was saved without its format marker: add "schema": 2 to the pipeline
```

Starting a published version without it says:

```text
This pipeline version was saved without its format marker: add "schema": 2 to the pipeline and publish it again
```

So a version you published on 3.6 has to be rewritten and published again.
Validating a single component needs no marker. A `version` member a 3.6
pipeline carries is ignored.

Adding the marker is not enough on its own: also name each node in full and
rewrite each component's configuration, as below.

## Name each node in full

A component's `provider` is the node's full name: the namespace of whoever
publishes the node, a dot, and the node's name. Every node RocketRide ships is
in the `rocketride` namespace, so `webhook` is now `rocketride.webhook` and
`llm_openai` is `rocketride.llm_openai`. A node your own organization uploaded
already has its full name (`acme.my_node`).

```json
// 3.6
{ "id": "webhook_1", "provider": "webhook", "config": { "mode": "Source", "type": "webhook" } }

// 4.0
{ "id": "webhook_1", "provider": "rocketride.webhook", "config": { "mode": "Source", "type": "rocketride.webhook" } }
```

The component's own `id` (`webhook_1`) does not change, and neither does
anything that refers to it (`input`, `control`, `source`).

A provider without its namespace is refused at validate, start, restart and
publish, naming the component and the name to write:

```text
Pipeline component "webhook_1" names its node "webhook" without its namespace: write the node's full name, "rocketride.webhook" for a node the platform ships
```

A component marked as a source (`"mode": "Source"` in its configuration) that
stores a `type` there must hold the same full name, or leave `type` out, because
the engine loads a source by that value:

```text
Pipeline component "webhook_1" is a source whose "type" is "webhook": write the node's full name there too, "rocketride.webhook"
```

Starting a published version adds `, and publish the pipeline again` to either
sentence.

Two things follow from the name on a self-hosted engine that scans or syncs a
store (the file system, S3, Azure Blob, SharePoint):

- An object's URL begins with the node's full name:
  `rocketride.filesys://...` where 3.6 wrote `filesys://...`.
- The state a sync keeps between runs is stored under the node's name, and the
  state stored under the old name is not read. The first sync after the upgrade
  is a full one.

### Rebuild the indexes filled before the upgrade

An object that arrives with no ID of its own is given one made from its URL, and
that URL now begins with the full name. So a document indexed by 3.6 gets a
different object ID the first time it is processed after the upgrade. A vector
store replaces a document by its object ID: it finds no rows under the new ID,
keeps the rows written under the old one, and every search then returns that
document twice. An object ID an application saved before the upgrade no longer
matches what is written after it.

This holds for what comes from a file system scan, Azure Blob, the file store
source, the scraper source, Discord, Telegram files, and files sent to a
webhook, chat, dropper or tools source under a file name (an SDK upload names
its file). It does not hold for S3 and S3-compatible stores, whose object ID is
the object's ETag.

Nothing converts the old IDs. After the upgrade, empty each vector store
collection, index or table that one of these sources fills (or point the
pipeline at a new one) and fill it again. A source that reads a store (a file
system scan, Azure Blob, the file store source, the scraper source) fills it
when the pipeline runs again. A webhook, chat, dropper or tools source holds
no files of its own: running its pipeline again sends nothing, so keep the
original files and send each one again. Do not empty a collection whose files
you no longer have; it stays searchable as it is, and only a file sent again
after the upgrade appears in it twice.

To keep a way back to 3.6, fill a new collection and leave the old one
untouched until you no longer need it. 3.6 makes the old IDs again, so it
cannot replace rows written after the upgrade, and a collection emptied in
place is not restored by going back. The old collection also lacks every file
a webhook, chat, dropper or tools source received after the upgrade: keep
those files and send each one again to 3.6 after going back.

## Component ids cannot contain dots

A component id must match `[A-Za-z0-9_-]+`. A pipeline with an id such as
`llm.1` fails with an error naming the component. Rename it in the `.pipe` file
(for example to `llm_1`); nothing renames it for you.

## Rewrite each component's configuration

A 3.6 pipeline stored a `profile` key, a block named after the profile, and a
`"parameters": {}` stub on each component. The current format writes each
setting at its path in the node's schema and the node's own selector value in
place of the profile:

```json
// 3.6
"config": { "profile": "openai-4o", "openai-4o": { "apikey": "${ROCKETRIDE_OPENAI_KEY}" } },
"parameters": {}

// 4.0
"config": { "connection": "OpenAI", "model": "gpt-4o" }
```

The key leaves the pipeline: the node names its connection (`"connection"`,
the first key of its config), and the key is a field of that connection (see
[Where secrets and settings went](#where-secrets-and-settings-went)).

A key the node does not declare is refused at validate, start and publish,
naming it (`unknown config key "<key>"`). The editor's node panel points at
each one, so validate after the rewrite and fix what it names. The one met most
often is `type`, which an older validate wrote onto every component: remove it,
except on a source node, where `type` is a setting of its own and holds the
node's full name.

A provider name that was renamed or removed is not renamed for you either: a
component naming `rocketride.tool_falkordb` or `rocketride.db_neo4j` fails like
any unknown provider. Write `rocketride.graph_falkordb` or
`rocketride.graph_neo4j`, and check that component's settings against the node
it now names.

## Where secrets and settings went

**A provider key is a field of the node's connection.** A node whose service
declares a connection (the LLM and embedding nodes, the vector stores, the
databases and the other connected providers) holds no key in its configuration.
It names its connection instead, as the first key of its config:
`"connection": "OpenAI"`. A run looks the name up as the runner's own connection
of the node's type, else their home team's, else the workspace's; a node that
names none, or whose name finds none, is refused at start, naming the node. The
key the 3.6 pipeline stored is no setting of the node, so it is refused by name:
remove it, add `"connection": "<name>"`, and make a connection by that name with
that key in Settings > Agent Connections (the screen offers the type's standard
name, such as `OpenAI`). A self-hosted server keeps its connections in the
home folder of the user it runs as (`~/.rocketlib/credentials.json` and
`credentials.key`), not in the engine's folder, so a later engine upgrade keeps
them: see
[Where the engine keeps its state](/operate/self-hosting#where-the-engine-keeps-its-state).

**A `${...}` placeholder is text.** Nothing fills a `${...}` in a pipeline from
an environment any more, on any engine: validate, publish and start accept it,
and it reaches the node exactly as written: a setting written as
`${MY_SETTING}` holds those 13 characters, not the variable's value. Put each
secret in the node's connection, and write any other value in the node's
setting itself. No pipeline reads the organization's, team's or user's stored
variables.

**An `$ENV[...]` macro is refused.** A pipeline value that the engine would
expand from its own environment is refused at validate, publish and start,
naming the component and the field.

## What is not carried over

- **Sealed settings.** A 3.6 engine moved every setting a node marks secret
  into an encrypted `secureParameters` block in the pipeline. Nothing opens that
  block now. One at a component's configuration root is passed over unread, and
  one anywhere else is refused as an unknown key. A value held only there is
  gone: a secret goes in a connection the node names, and any other value is
  entered again in the node. A required setting that is missing refuses the
  start with the node's own "is required".
- **The Microsoft 365 app's credentials.** App mode is now the **Microsoft 365**
  connection's **App registration** mode: the connection holds the tenant ID,
  client ID and client secret and the user the app acts for (**Act as user**,
  `userPrincipalName`). The OneDrive, Outlook Calendar, Outlook Mail and Word
  nodes take a connection in either mode; Excel takes the sign-in mode alone,
  since Microsoft Graph refuses app-only Excel access. None of these is a
  setting of the node, so a pipeline that still stores `tenantId`,
  `clientId`, `clientSecret` or `userPrincipalName` is refused at validate:
  remove them, make a Microsoft 365 connection in its App registration mode from
  their values, with the user in Act as user, and name it in the node. The
  sign-in mode is the same connection's **Sign in as a user** mode, which you
  sign in to on the connection screen.
- **The GitHub token stored in the node.** A GitHub node reaches GitHub on its
  **GitHub** connection, which holds the personal access token or the GitHub App's
  fields; the node holds no token. Make a GitHub connection with that token and
  name it in the node (`"connection": "GitHub"`).

## Clients (Python and TypeScript 2.0)

- **`convert()` is removed.** The 2.0 clients drop `convert()` and its result
  type (`ConvertResult` in TypeScript, `CONVERT_RESULT` in Python), the
  `converted` and `conversion` members of the validate result, and the
  `conversion` member of the publish result. Write pipelines with
  `"schema": 2` instead of converting them.
- **`env` is ignored.** Neither client sends an environment with a run. Python
  `submit()` and `restart()` take no `env` (passing one raises `TypeError`),
  and TypeScript `submit()` and `restart()` have no `env` option. `use()` still
  accepts `env` in both clients but sends nothing; it is deprecated.
- **No more `tk_` and `pk_` keys.** `use()` no longer returns a `tk_` task
  token, and runs no longer get a `pk_` public key. The `token` in the `use()`
  result is now an opaque control id (`=control/<32 hex>`) that is valid only
  while the run lives, so never store it. The run's stable identity is its
  `address`, `developerId.pipelineId.source`, which comes back beside it. Every
  request authenticates with an `rr_` API key.
- **The per-call `team` option is removed** from `submit`, `send`, `pipe` and
  the SDK methods. Put the team in the address instead
  (`@<team>/developerId.pipelineId.source`).
- **1.x clients keep working for now.** A 1.x client still connects to engine
  4.0, but the task-token commands, `pk_` and `tk_` keys, share links and
  database transactions do not work from it. Protocol 1 has a sunset: it is
  switched off once 4.0 has gone 30 days with no protocol-1 login. Move to the
  2.0 clients.

## CLI and HTTP

- **`rocketride node` is removed.** It had one verb, `convert`, which rewrote a
  node's `services.json`. Node definitions are read only in the
  `propertyDefinitions` and `properties` format, so authors of custom nodes
  rewrite their `services.json` by hand before they upgrade.
- **HTTP doors take an address.** The data endpoints are
  `POST /webhook/{address}` and `POST /task/data/{address}`. The old
  `/webhook/{project_id}/{source}` and `/task/data/{project_id}/{source}` paths
  are gone, and a key in the query string (`?auth=`) is refused: send
  `Authorization: Bearer rr_...`. [Run RocketRide with curl](/connect/curl)
  shows the calls.
- **A refused HTTP call answers 400.** On `/webhook` and `/task/data`, a call
  the server refuses (no such pipeline, no access, no subscription or credits)
  answers `400` with the code in `error.code`; it used to answer `200` with the
  error inside `data`. A body with a `Content-Encoding` other than `gzip` is
  refused with `400`. See
  [Webhook Pipeline](/examples/webhook-pipeline#when-a-call-is-refused).

## Engine settings

- **The engine's settings move to `RR_*`.** A self-hosted engine reads its key
  from `RR_APIKEY`. An engine that has `ROCKETRIDE_APIKEY` without `RR_APIKEY`
  refuses to start. Clients keep their names: the CLI and SDKs still read
  `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY`.
  [Upgrading from an image before 4.0](/operate/self-hosting/docker#health-and-upgrades)
  lists the renames for the container.
- **No `ROCKETRIDE_*` variable reaches a pipeline.** Code in a node or a
  pipeline that reads a `ROCKETRIDE_*` name from its environment now reads
  nothing.

## Upgrade steps

Engine 4.0.0 and the 2.0.0 clients are not published yet: PyPI and npm have
`rocketride` 1.7.0, and the newest engine image is 3.7.0. The commands below
work once the 4.0 release is out; until then they fail to find a matching
version.

### 1. See what you run now

```bash
# Engine (needs no key)
curl http://localhost:5565/version

# Python SDK and CLI
pip show rocketride

# TypeScript SDK and CLI, run in the project folder
npm ls rocketride
```

The engine answers `{"status":"OK","data":{"version":"<version>",...}}`.
`pip show` prints the installed `Version:`, and `npm ls` prints
`rocketride@<version>`.

### 2. Upgrade the Python SDK and CLI

Run this in the virtual environment that holds the package:

```bash
pip install --upgrade "rocketride>=2.0.0"
pip show rocketride
```

The CLI is part of the same package, so it upgrades with it. The package needs
Python 3.10 or newer. The `python3` that ships with macOS is 3.9, so create the
environment with a newer interpreter.

### 3. Upgrade the TypeScript SDK and CLI

```bash
npm install rocketride@^2.0.0
npm ls rocketride
```

`npm install rocketride` does not put the `rocketride` command on your path;
run it as `npx rocketride`. The TypeScript CLI does not include `diff`: that
command is in the Python package only.

### 4. Upgrade the engine

- **Docker:** pull the new image, remove the old container and start it again
  with the 4.0 setting names (`RR_APIKEY`). Task data lives in the `/opt/data`
  volume. The file store (deploy versions, their history and schedules) and the
  saved connections live under `/home/rocketride/.rocketlib` inside the
  container, which is not on that volume. If the old container has no volume on
  `/home/rocketride`, copy `/home/rocketride/.rocketlib` out with `docker cp`
  before you remove it, then start the new container with
  `-v rocketride-home:/home/rocketride` and copy it back, as
  [Run the Engine in Docker](/operate/self-hosting/docker#persistence) shows.
  An image older than 4.0 kept `credentials.json` and `credentials.key` in
  `/opt/rocketride`, which no volume holds and the new engine does not read:
  before you remove the old container, copy them into
  `/home/rocketride/.rocketlib` inside it
  (`docker exec rocketride-engine sh -c 'mkdir -p -m 700 /home/rocketride/.rocketlib && cp -p /opt/rocketride/credentials.json /opt/rocketride/credentials.key /home/rocketride/.rocketlib/'`),
  then carry `.rocketlib` over as above.
  [Production](/operate/self-hosting/production#run-agents-with-docker-compose)
  has a compose file with both volumes.
- **Native download:** extract the new release into a new, empty runtime
  directory. An engine older than 4.0 kept the saved connections
  (`credentials.json` and `credentials.key`) in its runtime directory; the new
  engine does not read them from there. Copy both into the `.rocketlib` folder
  in the home folder of the user the engine runs as (`mkdir -m 700 ~/.rocketlib`,
  then copy them there) before the first start, or add the connections again in
  Settings > Agent Connections.
- **VS Code extension:** the extension manages its own local engine and empties
  that engine's folder when it installs a new version. Before you update, copy
  `credentials.json` and `credentials.key` into `~/.rocketlib` as for a native
  download, or add the connections again afterwards. See
  [VS Code Extension](/clients/vscode).
- **RocketRide Cloud:** there is nothing to upgrade on your side. Upgrade the
  SDKs and the CLI you use with it.

Afterwards, run `curl http://localhost:5565/version` again to confirm the new
version.

### 5. Re-validate your pipelines

`rocketride validate` checks your pipeline files against the engine you are
connected to, without running them. It prints one line per file
(`agent.pipe: valid`, or `agent.pipe: invalid` followed by the error) and a
summary. It exits `0` when every file is valid, `1` when any is invalid, and
`2` when no file got a verdict from the engine, for example a single file
without `"schema": 2`, which is refused before it is checked:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_your_key   # the RR_APIKEY value your engine was started with
rocketride validate agent.pipe
```

Each of the changes above that a pipeline can carry fails here with a message
that names the fix; a bare node name is refused first. The
[example agent](/guides/agent-to-production#the-agent) is reported
`agent.pipe: invalid` with
`connection: llm_1: no Anthropic connection called "Anthropic" is available to you`,
and `validate` exits `1`, until you, your home team or your workspace has an
Anthropic connection called `Anthropic`.

### 6. Review what changed with rocketride diff

When an upgrade or a teammate edits a `.pipe` file, a plain `git diff` is
mostly canvas coordinates. `rocketride diff` compares nodes, wiring and config
and leaves layout out. It runs locally and needs no engine or key.

This example changes the model and the loop cap of the
[example agent](/guides/agent-to-production#the-agent). Save it as `agent.pipe`
in an empty directory, commit it, change the model and `max_waves`, and compare
with `HEAD`:

```bash
git init && git add agent.pipe && git commit -m "agent v1"

python3 - <<'EOF'
text = open('agent.pipe').read()
text = text.replace('claude-haiku-5-5', 'claude-sonnet-5-5').replace('"max_waves": 5', '"max_waves": 8')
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
    ~ config.model: claude-haiku-5-5 -> claude-sonnet-5-5
exit code: 1
```

The exit code is `1` when the diff finds a behavior change, `0` when it finds
none (it prints `No semantic changes.`), and `2` for a usage error or a file it
cannot read. To compare two files on disk, pass both:
`rocketride diff old.pipe new.pipe`.
[Run agents on local models](/guides/local-models#review-the-swap-with-rocketride-diff)
compares two agents that use different model nodes. The
[Pipeline Diff](/clients/python/pipe-diff) page documents every flag
(`--markdown`, `--json`, `--exit-zero`, `--include-layout`), the Python API
behind the command, and the GitHub Action that posts the diff on pull requests.

## Related

- [Self-hosting](/operate/self-hosting): install and upgrade the engine.
- [Run the Engine in Docker](/operate/self-hosting/docker): image, volume and upgrade commands.
- [Security](/operate/security): connections and what a pipeline holds.
- [Pipelines](/concepts/pipelines): the pipeline format.
- [CLI reference](/connect/cli), [Python SDK](/clients/python) and [TypeScript SDK](/clients/typescript).
