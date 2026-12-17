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

Adding the marker is not enough on its own: also rewrite each component's
configuration, as below.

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
"config": { "model": "gpt-4o" }
```

A key the node does not declare is refused at validate, start and publish,
naming it (`unknown config key "<key>"`). The editor's node panel points at
each one, so validate after the rewrite and fix what it names. The one met most
often is `type`, which an older validate wrote onto every component: remove it,
except on a source node, where `type` is a setting of its own.

A provider name that was renamed or removed is not renamed for you either: a
component naming `tool_falkordb` or `db_neo4j` fails like any unknown provider.
Write `graph_falkordb` or `graph_neo4j`, and check that component's settings
against the node it now names.

## Where secrets and settings went

**A provider key is the node's connection.** A node whose service declares a
connection (the LLM and embedding nodes, the vector stores, the databases and
the other connected providers) holds no key in its configuration. Choose its
connection in Settings > Agent Connections; a run whose node has no connection
chosen is refused at start, naming the node. The key the 3.6 pipeline stored is
no setting of the node, so it is refused by name: remove it, and make a
connection with that key. A self-hosted server keeps its connections in the
home folder of the user it runs as (`~/.rocketlib/credentials.json` and
`credentials.key`), not in the engine's folder, so a later engine upgrade keeps
them: see
[Where the engine keeps its state](/operate/self-hosting#where-the-engine-keeps-its-state).

**A `${...}` placeholder is text.** Nothing fills a `${...}` in a pipeline from
an environment any more, on any engine: validate, publish and start accept it,
and it reaches the node exactly as written: a setting written as
`${MY_SETTING}` holds those 13 characters, not the variable's value. Put each
secret in the node's connection, and write any other value in the node's
setting itself. The
organization's, team's and user's stored variables are kept, but no pipeline
reads them.

**An `$ENV[...]` macro is refused.** A pipeline value that the engine would
expand from its own environment is refused at validate, publish and start,
naming the component and the field.

## What is not carried over

- **Sealed settings.** A 3.6 engine moved every setting a node marks secret
  into an encrypted `secureParameters` block in the pipeline. Nothing opens that
  block now. One at a component's configuration root is passed over unread, and
  one anywhere else is refused as an unknown key. A value held only there is
  gone: enter it again in the node, or choose a connection that holds it. A
  required setting that is missing refuses the start with the node's own
  "is required".
- **The Microsoft 365 app's credentials.** The Excel, OneDrive, Outlook
  Calendar, Outlook Mail and Word nodes in app mode keep only the Acting User
  (`userPrincipalName`). The tenant ID, client ID and client secret are no
  settings of the node, so a pipeline that still stores them is refused at
  validate: remove them, make a **Microsoft 365 users (app)** connection from
  their values, list the Acting User in it spelled exactly as in the node, and
  choose it. The user (OAuth) mode needs no connection.
- **The GitHub token stored in the node.** A GitHub node on a personal access
  token with no credential map no longer reads the `token` it stores: it reaches
  GitHub on its **GitHub** connection. Make one with that token and choose it.
  A node with a credential map still reads its rows and its own token.

## Related

- [Self-hosting](/operate/self-hosting): install and upgrade the engine.
- [Security](/operate/security): connections and what a pipeline holds.
- [Pipelines](/concepts/pipelines): the pipeline format.
