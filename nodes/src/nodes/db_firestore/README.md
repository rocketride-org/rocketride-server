# db_firestore

A RocketRide database node that reads and writes documents in a Google Cloud Firestore (Native mode) database. Pick it when a pipeline's agent needs to fetch or persist individual JSON documents in Firestore.

## About Google Cloud Firestore

Firestore is Google Cloud's managed document database. It stores JSON-like
documents in named collections, addresses each document by an ID within its
collection, and is offered in a Native mode alongside a Datastore-compatible
mode. Applications on Google Cloud commonly use it for application state and
user-facing data.

## What it does

The node opens a Firestore client against one database, in its connection's project, when the pipeline starts and keeps it open for the run. It holds no key and no project: it fetches its Google connection when the pipeline starts (see Authentication). It has no data lanes and no invoke connections: its whole surface is two document operations offered to a connected agent. Reach for it when the work is document-at-a-time reads and writes against Firestore; it does not expose collection queries, listing, or deletes.

Configuration names a default collection, so an agent can be pointed at one collection and then call the tools without repeating it.

## As a tool

The registered tool names are the bare method names below; an agent catalog namespaces them by the pipeline component id, not by the services.json `prefix`.

| Function | Description |
| --- | --- |
| `get_document` | Fetch a single document by ID and return its fields. |
| `set_document` | Create or merge a document from a JSON object. |

`get_document` requires `document_id` and accepts an optional `collection`. It returns the document's fields as an object. A document that does not exist, an unconnected client, or a Firestore failure comes back as an object with a single `error` key rather than as a raised exception. A Firestore failure is one fixed sentence that names the cause and where to fix it ("Failed to get document: Firestore: the database does not exist: check the node's Database ID and the connection's project (its Project ID, else the one its service account key names)"; a refused key or sign-in, which points to the connection chosen for the node in Agent Connections; permission denied, with Google's words; could not reach Google), never the SDK's text; a 4xx that is none of those carries Google's own message, one line with no URL or key.

`set_document` requires `data`, a JSON object to store, and accepts optional `collection` and `document_id`. With a `document_id` it writes with merge semantics, so listed fields are updated and unlisted fields on an existing document are left alone. With no `document_id` Firestore generates one and the returned message names it. Both success and failure are returned as a plain sentence, so an agent should read the returned text to confirm the write.

For both functions, omitting `collection` falls back to the collection configured on the node. Leaving both empty targets an empty collection name and the call fails.

## Configuration

Choose the node's Google connection (see Authentication), then name the collection the agent should work in; the database ID only matters for projects with more than one Firestore database. Nothing else needs to be set for a single-database project. The project is not a node setting: it is the connection's (see Authentication).

### Collection

The collection the tools use when a call does not pass its own `collection`. It has no default, and configuration validation warns when it is left blank — leaving it blank is only reasonable when every tool call will name its own collection. Set it to the one collection this node instance is responsible for, for example `orders`; an agent then calls `get_document` with just a `document_id`.

The collection is also a per-call parameter: a pipeline may expose it in its `parameters` map, and each call may then send its own collection, which replaces the configured one for that call only. A tool call resolves its collection in this order: the tool's own `collection` argument, then the call's `collection` parameter, then the configured value.

### Database ID

The Firestore database this node connects to, defaulting to `(default)`, which is the name Google Cloud gives the first database created in a project. Change it only when the project holds several named Firestore databases and this node should target one of the others. Left out, it is `(default)`; an empty value is refused.

### Account variables

No field names an account variable any more. Before the node moved to a connection, the Database ID and the Project ID (since removed: the project is the connection's) carried hints to `ROCKETRIDE_DB_FIRESTORE_DATABASE` and `ROCKETRIDE_DB_FIRESTORE_PROJECTID`: the node's settings showed each as its field's environment variable, and the integrations catalog an agent reads listed the node by the two variables, counted it ready when both were set, and offered a pipe `${...}` references to them. Both hints are gone: the catalog lists the node by its Firestore connection, and nothing suggests or wires the variables. The engine never read them unasked: a field took a variable's value only when the pipe held its `${...}` reference, and nothing fills one now: the Database ID is written in its field.

## Authentication

The node holds no key. It reaches Firestore through a **Google connection**
(Settings > Agent Connections) whose credential is **Service account**, the one
way of the connection this node takes: a Google Cloud service account's JSON key
file, kept encrypted in the server's keyring, which the Cloud Storage, Vertex AI
Vector Search and Google Workspace nodes take too. Choose the connection for the
node (for yourself, your team or the workspace). The node fetches the key when
the pipeline starts and signs in with it, with the
`https://www.googleapis.com/auth/datastore` scope. A connection that signs in as
a person or holds a Gemini API key is refused for this node by the server.

The project is the connection's, so each caller's own connection decides it:
the node reads and writes the Firestore database of that project. It is the
connection's **Project ID** when it names one, else the one the key names (its
`project_id`), which Google Cloud writes into every key file it gives. Leave the
Project ID empty when the database is in the key's own project; set it when the
service account works in another project, for example a key made in project A
whose account holds its Firestore roles in project B: set the Project ID to B.
A Project ID that is not a Google Cloud project ID (6 to 30 lowercase letters,
digits and hyphens, starting with a letter and not ending with a hyphen) fails
the start with "Firestore: the Google connection's Project ID (projectId) is
not a Google Cloud project ID: ...", and a connection that names no project
either way fails with "Firestore: the Google connection names no Google Cloud
project: set its Project ID, or use the key file Google Cloud gave for the
service account, which names its project (project_id)". A pipeline started while the node names no connection is refused by the server before the engine
starts (`TASK_AUTH_REQUIRED`, "has no connection yet: pick one in its settings, or add one"), naming the node.

The node makes only these calls: the start's collection listing, a document
written or added, and a document read. The service account's IAM is what
bounds the projects and databases it reaches: grant it only the projects and
the databases it needs, with enough to read and write the documents the agent
will touch. Listing collections is not required; see the startup probe under
Notes.

A key Google refuses fails the start, or the call, in one sentence, by
Google's error code. A refusal with `invalid_grant` is said as
"Firestore: Google refused the service account's sign-in (invalid_grant):
check the key of the connection chosen for this node in Agent Connections, and
that the RocketRide server's clock is right". Any other (`invalid_client`, a
deleted or disabled key) is said as "Firestore: Google refused the service
account key: check the connection chosen for this node in Agent Connections".

To troubleshoot `invalid_grant`: Google answers it both for a revoked or wrong
key and for a sign-in dated wrong. The node signs the sign-in with the
connection's key, dated by the RocketRide server's clock, so when the key is
right, check that the server host's clock is synchronised.

**Application Default Credentials are no longer supported**: the engine host's
own Google identity is not a connection, and a node no longer holds
credentials: create a Google connection with a service account key instead.
A run while the node names no connection is refused by the server before
the engine starts, naming the node: choose a Google connection for it. Once
one is chosen, the node's own start fetches the connection and takes its
project before it opens a client.

**The Firestore emulator is not reachable through a connection yet.** A
Firestore node on a Google connection reaches `firestore.googleapis.com` only, and
`FIRESTORE_EMULATOR_HOST` no longer reroutes the node: when it is set in the
engine's environment the node names the variable at start (never its value)
and still sends every call to Firestore with its connection. This is a stated loss,
accepted by Rod (2026-12-05); reaching the emulator through a connection is
plan row R483.

Saving the node never contacts Google, opens a connection or reads a key; it
checks the configuration's shape, warns when the collection is blank, and
leaves the rest to the start (the connection's project included).

## Limitations

Declared `noremote`: this node runs on the local engine host only and is not
available for remote execution. It reaches Firestore directly, so the engine
host needs network access to Google Cloud APIs. The Firestore
emulator and private endpoints are not reachable through a connection yet: a
Firestore node on a Google connection reaches `firestore.googleapis.com` only.

## Notes

### Startup probe

After connecting, the node tries to read one entry from the project's collection listing as a connectivity check. Listing collections needs broader IAM than document reads and writes, so a refusal of access (or an unreachable service) here is logged as a warning and startup continues — a narrowly scoped service account that can only touch documents is a supported setup. A warning from this probe is therefore not by itself proof that the tools will fail. What no IAM role explains fails startup in one sentence: a key or a sign-in Google refuses (see Authentication), or a database that does not exist ("Firestore: the database does not exist: check the node's Database ID and the connection's project (its Project ID, else the one its service account key names)").

### Missing dependency

The node imports `google-cloud-firestore` at load time and raises an explicit `ImportError` when the package is unavailable, rather than failing later on the first tool call.

## Upstream docs

- [Firestore documentation](https://cloud.google.com/firestore/docs)
- [google-cloud-firestore Python client](https://cloud.google.com/python/docs/reference/firestore/latest)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `database` | `string` | **Database ID**<br/>The Firestore database ID. Usually '(default)'. | `"(default)"` |
| `collection` | `string` | **Collection**<br/>The Firestore collection to query or insert into. | `""` |

## Dependencies

- `google-auth` `>=2.23.3`
- `google-cloud-firestore` `>=2.13.0`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/db_firestore)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
