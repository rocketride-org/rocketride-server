# azure

A RocketRide source and target endpoint for Azure Blob Storage containers.

## What it does

The node scans blobs in one or more containers of a storage account and feeds
them into the pipeline on the `tags` lane, and can export, download or delete
blobs as a target. It is marked internal, so it is not offered on the canvas and
is reached through task or pipeline configuration only.

The node's saved configuration holds no account key and no endpoint: what it
keeps is an account label, the containers it may read, and which connection to
ask for. When it opens, it asks the server for that **connection** (see
Authentication below), builds its Blob client from the connection's own key and
endpoint, and talks to the storage account directly. The key lives in that
client for as long as the client does, and nowhere else.

## Lanes

| Input | Output | Description |
| ----- | ------ | ----------- |
| `_source` | `tags` | Emits the scanned blobs to be processed. |

## Configuration

Paths take the form `container/folder/*`. The first path component is always
the container, and it must be one of the node's containers.

### Account label

The name the node's object paths start with (`/<account>/<container>/...`), in
a storage account's form: 3 to 24 lowercase letters and digits. It is a label
only: the storage account itself is the connection's.

### Containers

The containers the node reads. Each include path starts with one of them, and
the node's connection must allow each. A pattern (`*`) is not a container: list
each container by name. The account's root, which used to list every container
in the account, scans the listed containers instead.

## Authentication

The node uses a connection of the **Azure Blob Storage** type (`azure_blob`),
which holds the account's Blob endpoint (`https://<account>.blob.core.windows.net`,
or a sovereign cloud's), its name, one of its access keys, and the containers
the connection may reach.

Connections are added under **Settings › Agent Connections**. A connection
belongs to one level: a person, a team or the workspace. The node names its
connection in its config (`"connection": "<name>"`), and a run finds that name as
the person's own connection, else their home team's, else the workspace's. A run
whose name finds no connection of this type, or whose connection does not allow the node's containers, does not
start: the refusal names the node and what is missing.

The key is the connection's, kept encrypted in the server's keyring. The node
asks the server for it over the engine's own channel when it opens an endpoint,
and the server answers with the connection's fields; the request names the node,
from the record the server put in the node's configuration, so the server
decides which connection answers it. The key lives only in the client the node
builds from it, and never in a log, an error message or the pipeline's data.

**The containers the node may reach are its own `containers`**, and that is
checked on every operation that names one - a scan, a read, a write, a stat, a
change check, a delete and a permissions read - before any request is built. A
container the node does not list never leaves it, whatever named it. The
account's own container list is not read either: the account's root scans the
listed containers instead.

The node ignores `HTTPS_PROXY` and `HTTP_PROXY` in the engine's environment and
keeps TLS verification on. The Blob client retries a timeout, a throttle (429)
or a server error (500, 502, 503, 504) up to three times; the account's own
refusal (401 or 403) fails at once. An account that could not be reached, or
that did not answer, is said so, and because the commonest cause a person can
act on is a certificate the engine does not trust, that error names the
connection's field that settles it: **CA certificate (optional)**, for an
account behind a private CA or a self-signed one (a self-signed certificate is
its own CA). The account's certificate is always verified: there is no switch
to turn the check off, and the error ends "Certificate verification can no
longer be turned off". A CA field holding no certificate that can be read fails
the start, naming the field.

A connection that names **no** CA is verified against whatever its SDK's
transport trusts by default - the platform's own roots - and the engine's
bundle is not involved at all. The rules below are about a connection that
names one.

A connection's CA is trusted **beside** the usual roots, never instead of them:
the node writes the engine's roots plus that certificate to one file of its own
and points the SDK at it. Where the engine ships no roots file and the platform
has none to read - a Windows engine, whose system trust is a certificate store
that cannot be read into a PEM - the connection's certificate is what is
trusted, which is what the SDK would do with it in any case.
Each client owns its trust file for as long as the client lives.

Only the storage account's own 404 for the blob reads as a blob that is gone:
error code `BlobNotFound`, or no code while the blob's container is there (asked
once per container). A missing container (`ContainerNotFound`: deleted, renamed
or mistyped), a refusal (401 or 403), any other status and a transport failure
are errors, never a deletion, so nothing that syncs deletions acts on files that
are still there. A refusal whose answer carries no body to explain it - a HEAD's
does not - says what its status means and what to check, rather than handing on
a bare number.

### Paths, targets and endpoint keys

A node whose include path starts with a pattern, or with a container its listed
containers leave out, is refused.

An account's system containers (`$root`, `$web`, `$logs`) are containers like
any other: list them in `containers` and in the node's connection by those
names.

A target (an export) whose `containers` is empty is refused when it is
validated or started, and the node names the container its store path writes
into; list it in `containers` and in the node's connection.

A new node's endpoint is keyed by the account label and the node's id. A node
that already holds an endpoint key in its hidden `stateKey` keeps it, and its
objects keep their URLs, while the node's connection is for the account and
endpoint suffix that key names; a connection for another account or suffix keys
the node anew, and its objects get new URLs. The node keeps no delta state of
its own (it is not a sync source).

### Save-time validation

When the configuration is saved, the node checks the account label (3 to 24
lowercase letters and digits) and each container's name (3 to 63 lowercase
letters, digits and single hyphens), and checks both again when it starts. Nothing
is probed: the account is reached only through the connection, which a save
does not open. Access is checked when the pipeline runs.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `parameters.account` | `string` | **Account label**<br/>The name this node's object paths start with (/&lt;account&gt;/&lt;container&gt;/...), in a storage account's form: 3 to 24 lowercase letters and digits. A label only: the storage account itself, its endpoint and its key are the Azure Blob Storage connection's. |  |
| `containers` | `array<string>` | **Containers**<br/>The containers this node reads. Each include path starts with one of them, and the node's Azure Blob Storage connection must allow each. |  |
| `include` | `array` | Example path: container/path/to/your/blobs/* |  |
| `exclude` | `array` | Example path: container/path/to/your/blobs/* |  |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/azure)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
