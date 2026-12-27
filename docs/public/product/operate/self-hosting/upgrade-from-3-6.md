---
title: Upgrade from 3.6
description: What a pipeline saved on RocketRide 3.6 needs before the 4.0 server runs it. Nothing converts it for you, and three kinds of saved values are not carried over.
---

# Upgrade from 3.6

The 4.0 server reads one pipeline format. A pipeline saved on 3.6 is in the
older format, and nothing converts it: not the server, the engine, an editor or
a client. Rewrite each pipeline you keep, as this page describes, before you
validate, run or publish it on 4.0.

For the engine's own settings, which were renamed (`ROCKETRIDE_APIKEY` is now
`RR_APIKEY` on the engine), see
[Upgrading from an image before 4.0](/operate/self-hosting/docker#health-and-upgrades).
The 2.0 TypeScript and Python clients no longer have `convert()`, and their
validate and publish results no longer carry `converted` or `conversion`.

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

## Related

- [Self-hosting](/operate/self-hosting): install and upgrade the engine.
- [Security](/operate/security): connections and what a pipeline holds.
- [Pipelines](/concepts/pipelines): the pipeline format.
