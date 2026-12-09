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
only: the storage account itself is the connection's. A converted pipe keeps its
old account name here.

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
belongs to one level: a person, a team or the workspace. Each level chooses, per
node of an agent, one of its own connections; a run uses the person's own
choice, else their home team's, else the workspace's. A run with no choice for
this node, or whose connection does not allow the node's containers, does not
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
connection's two fields that settle it: **CA certificate (optional)**, for an
account behind a private CA, and **Verify the storage account's certificate**,
to turn off only for a self-signed one whose CA cannot be given.

A connection that names **no** CA is verified against whatever its SDK's
transport trusts by default - the platform's own roots - and the engine's
bundle is not involved at all. The rules below are about a connection that
names one.

A connection's CA is trusted **beside** the usual roots, never instead of them:
the node writes the engine's roots plus that certificate to one file of its own
and points the SDK at it. Where the engine ships no roots file and the platform
has none to read - a Windows engine, whose system trust is a certificate store
that cannot be read into a PEM - the connection's certificate is what is
trusted, which is what the SDK would do with it in any case. With verification
turned off, a CA named beside it is ignored; on Windows the issuer and the host
name go unchecked but the certificate's validity dates still apply, so an
expired certificate still fails, and on Linux the host name is still checked.
Each client owns its trust file for as long as the client lives.

Only the storage account's own 404 for the blob reads as a blob that is gone:
error code `BlobNotFound`, or no code while the blob's container is there (asked
once per container). A missing container (`ContainerNotFound`: deleted, renamed
or mistyped), a refusal (401 or 403), any other status and a transport failure
are errors, never a deletion, so nothing that syncs deletions acts on files that
are still there. A refusal whose answer carries no body to explain it - a HEAD's
does not - says what its status means and what to check, rather than handing on
a bare number.

### Converting a saved pipe

A pipe saved with the account's name, key and endpoint suffix is converted when
it is opened, validated, started or published:

- the key and the suffix are dropped;
- the account name becomes the account label;
- the containers are filled from the first segment of each include path.

The conversion names the account, the suffix and the containers it found, so
the connection is chosen for them. A pipe whose include path starts with a
pattern, or with a container its listed containers leave out, is refused.

An account's system containers (`$root`, `$web`, `$logs`) are containers like
any other: list them in `containers` and in the node's connection by those
names.

One kind of saved pipe needs a change by hand, and the node says so when it is
validated or started: one that wrote (an export) with no include paths. The
conversion finds no container, so `containers` is empty. The node names the
container its store path writes into; list it in `containers` and in the
node's connection.

A new node's endpoint is keyed by the account label and the node's id. A
converted node keeps the key the old node made, the account name and the
endpoint suffix, which the conversion writes into its hidden `stateKey`, so its
objects keep their URLs and nothing keyed by them starts over. It holds while the
node's connection is for that account at that suffix; a connection for another
account or suffix keys the node anew. The node keeps no delta state of its own
(it is not a sync source).

### Save-time validation

When the configuration is saved, the node checks the account label (3 to 24
lowercase letters and digits) and each container's name (3 to 63 lowercase
letters, digits and single hyphens), and checks both again when it starts. Nothing
is probed: the account is reached only through the connection, which a save
does not open. Access is checked when the pipeline runs.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
