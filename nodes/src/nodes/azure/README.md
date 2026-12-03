# azure

A RocketRide source and target endpoint for Azure Blob Storage containers.

## What it does

The node scans blobs in one or more containers of a storage account and feeds
them into the pipeline on the `tags` lane, and can export, download or delete
blobs as a target. It is marked internal, so it is not offered on the canvas and
is reached through task or pipeline configuration only.

The node holds no account key and no endpoint. It reaches the storage account
through a **connection** (see Authentication below), and every request goes
out through the server's egress proxy, which signs it with the connection's key.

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
never sees it: its Blob client sends each request to the egress proxy with a
label naming the run and the node, and the proxy writes the date and the Shared
Key signature on the way out. The proxy forwards only blob requests in the
containers the connection allows, and reads of those containers themselves
(their blob listing, properties and access policy). Anything else is refused
before it leaves the server: the account's container list, creating or deleting
a container, a copy from another blob, and immutability or legal-hold changes.

The node ignores `HTTPS_PROXY` and `HTTP_PROXY` in the engine's environment
(they point at the proxy's open-egress listener) and keeps TLS verification on.
The Blob client retries a timeout, a throttle (429) or a server error (500,
502, 503, 504) up to three times; a proxy refusal (400 or 403) fails at once.

Only the storage account's own 404 for the blob reads as a blob that is gone:
error code `BlobNotFound`, or no code while the blob's container is there (asked
once per container). A missing container (`ContainerNotFound`: deleted, renamed
or mistyped), a refusal (the proxy's, which it marks with `x-rr-proxy: refused`,
or a 401 or 403), any other status and a transport failure are errors, never a
deletion, so nothing that syncs deletions acts on files that are still there.

Under Kubernetes the hop to the proxy is TLS, and the node trusts the proxy's CA
bundle. The Blob client can trust exactly one certificate, so a bundle of more
than one is refused when the node starts, naming why.

### Converting a saved pipe

A pipe saved with the account's name, key and endpoint suffix is converted when
it is opened, validated, started or published:

- the key and the suffix are dropped;
- the account name becomes the account label;
- the containers are filled from the first segment of each include path.

The conversion names the account, the suffix and the containers it found, so
the connection is chosen for them. A pipe whose include path starts with a
pattern, or with a container its listed containers leave out, is refused.

Two kinds of saved pipe need a change by hand, and the node says which when it
is validated or started:

- One that read an account's system container (`$root`, `$web`, `$logs`): a
  connection allows named containers only, so the proxy cannot serve it. Move
  its blobs to a named container and list that one.
- One that wrote (an export) with no include paths: the conversion finds no
  container, so `containers` is empty. The node names the container its store
  path writes into; list it in `containers` and in the node's connection.

The node's endpoint is now keyed by the account label and the node's id (it was
the account name and the endpoint suffix), so a converted pipe keys a new
endpoint, and anything keyed by the old one starts over: one full re-scan. The
node keeps no delta state of its own (it is not a sync source).

### Save-time validation

When the configuration is saved, the node checks the account label (3 to 24
lowercase letters and digits) and each container's name (3 to 63 lowercase
letters, digits and single hyphens), and checks both again when it starts. Nothing
is probed: the account is reached only through the connection, which a save
does not open. Access is checked when the pipeline runs.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
