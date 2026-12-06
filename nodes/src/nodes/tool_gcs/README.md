# tool_gcs

A RocketRide tool node that gives an agent read access to a Google Cloud
Storage bucket. Pick it when an agent needs to discover object names in a
bucket and pull one down to the engine host for further processing.

## About Google Cloud Storage

Google Cloud Storage is Google Cloud's object storage service. Data is kept as
objects inside buckets, addressed by a key that usually reads like a directory
path, and access is governed by Google Cloud IAM. It is commonly used for data
lakes, backups, media, and as the staging area between systems in a cloud
pipeline.

## What it does

The node has no data lanes and no control-plane connections; it exists purely
as an agent tool. It exposes two read-only operations against one configured
bucket: listing object names and downloading a single object into the
caller's node storage. Pick it over a generic HTTP client when the agent
should stay scoped to one bucket per call (one of the buckets its connection
lists) and optionally one prefix within it, with the credential held by a
connection, never by the node or the agent, and a download size cap.
It reads objects only; it cannot upload, delete, or otherwise modify a bucket.

## As a tool

The server-name prefix is `gcs`, producing these registered functions.

| Function | Description |
|---|---|
| `gcs.list_files` | List object names in the configured bucket. |
| `gcs.download_file` | Download one object into the caller's node storage and return its path there. |

`list_files` takes no required arguments. Optional `prefix` narrows the listing
and is appended to the node's configured **Path Prefix**; optional
`max_results` caps the number of names returned and defaults to 10. It returns
a list of object names. On failure it returns a single-element list whose entry
is an error string rather than raising.

`download_file` requires `file_name`, the object's name or path inside the
bucket, which is likewise resolved beneath the configured **Path Prefix**. On
success it returns `success`, `path` (the file's path in the caller's node
storage, under `tool_gcs/` with the object's folders and its file name led by
the download's id, such as `tool_gcs/reports/3f9c2a1b7d4e6f80-q1.csv`, readable
with the filesystem tool), and `size` in bytes. Every failure — client not
connected, bucket not configured, object over the size cap, or any GCS error —
comes back as a dictionary with a single `error` key, so an agent should check
for `error` before reading `path`.

Only the most recent download from one bucket and **Path Prefix** is kept: its
path is recorded in the node's state, under the key
`tool_gcs.last_download:<bucket>/<prefix>/`, and a new download from the same
bucket and prefix (on whichever engine replica serves it, concurrent calls
included) deletes the previous file. That deletion is best effort: if it fails,
the node logs a warning and the older file stays in the node storage. An agent
that needs a downloaded file must consume it before requesting the next one.
Every download gets a path of its own, so two downloads never overwrite each
other, even of objects with the same name. The record belongs to the caller,
not to one node: two `tool_gcs` nodes of one caller reading the same bucket and
prefix, in one pipeline or two, keep one most recent download between them,
while nodes reading another bucket or prefix never delete each other's files.

The files land in the caller's node storage: the `.node-storage` folder of the
caller's own files for a call with a caller, or of the rung the run was started
from (the person, the team or the organization) for a run with no caller. The
folder is visible in the file browser, so a person can open a download there.

## Configuration

Choose the node's Google Cloud Storage connection (see Authentication) and set
the bucket per call; the rest has working defaults. **Bucket Name** is what
makes the tool functions usable: without it both functions return a "Bucket
name not configured" error. The bucket is a per-call parameter and is not
checked at startup: a bucket the connection does not list, a missing bucket or
insufficient permission comes back as an `error` from the agent's first call
that reaches it.

### Bucket Name

The Google Cloud Storage bucket a call reads, set per call by the caller (a
pipeline parameter); the agent cannot supply it. It must be one of the buckets
the node's connection lists: a call naming another is refused by the egress
proxy with "The google_storage connection does not list "<name>": name one it
lists, or ask its owner to add it", and nothing is sent to Google.

### Path Prefix

An optional path inside the bucket that scopes every operation. When set, the
node normalizes it to end with `/` before use, so `reports` matches objects
under `reports/` and not a sibling key such as `reports-archive/2024.csv`.
Object names the agent passes are resolved beneath it: with a prefix of
`reports`, `download_file` called with `q1.csv` reads `reports/q1.csv`, and a
`prefix` argument to `list_files` is appended rather than replacing it. Leave
it blank to expose the whole bucket. Note that this scopes what the tool
functions address, not what the credentials are permitted to read — use IAM for
an enforced boundary.

### Max Download Bytes

The ceiling, in bytes, on a single `download_file` call; the default is
52,428,800 (50 MiB). The node checks the object's reported size before
downloading and re-checks the file's actual size afterwards, in case the object
changed in between, so an oversized object cannot land on disk. Both checks
return an `error` naming the object's size and the configured limit. Raise it
when the agent legitimately needs larger objects and the engine host has the
disk for them; lower it to keep an agent from consuming host disk on a bucket
of large files.

## Authentication

The node holds no key. It reads Cloud Storage through a **Google Cloud Storage
connection** (Settings > Agent Connections): a service account's JSON key file,
kept encrypted in the server's keyring, and the buckets the connection may read.
Choose the connection for the node (for yourself, your team or the workspace).
The egress proxy trades the key for a short-lived token with the read-only Cloud
Storage scope (`https://www.googleapis.com/auth/devstorage.read_only`) on each
request; neither the key nor the token ever reaches the node. A pipeline
started with no connection chosen for the node is refused with
`TASK_AUTH_REQUIRED` naming the node, and one whose connection lists no bucket
is refused at start too.

The service account needs permission to read the buckets the connection lists
and to list their objects; without it, each tool call returns an `error`. A
request the egress proxy refuses itself (a bucket the connection does not
list) fails with the proxy's own sentence, which never names the key.

**Application Default Credentials are not supported.** The engine host's own
Google identity is not a connection, and a node no longer holds credentials. A
pipe saved with `authType: adc` is refused when it is converted, saying so;
create a Google Cloud Storage connection with a service account key instead.
Application Default Credentials were also the Authentication Type's default,
which was never written to the pipe, so a pipe saved before the change that
stores no `authType` is refused the same way: an old profile, or a service
account key stored with no `authType` (the old node ignored that key and ran on
Application Default Credentials). A pipe that shows no sign of its age (no
`authType`, no key, a current shape) cannot be told from a pipe saved after the
change: it converts with no message and is refused at start for having no
connection chosen for the node, naming the node. Only a pipe saved with
`authType: service_account` and a service account key in the node's settings
converts, with a notice saying to make the connection from that key file; the
key is dropped from the node.

**An emulator or a private endpoint** is the connection's **Custom endpoint**,
which may carry a base path. `STORAGE_EMULATOR_HOST` and `API_ENDPOINT_OVERRIDE`
no longer reroute the node: the client is always built on the connection's
address, so nothing goes around the proxy. When either variable is set, the
node writes a warning at start naming it and its value. A private address is
reached only where the server's network rules allow one, and a public one over
TLS.

**Project ID** is optional and kept: it is passed to the storage client as
before. None of the node's calls sends it, since a bucket's name is global.

## Limitations

The node declares the `noremote` capability, so it runs on the local engine
host and is not available for remote execution. Its requests go through the
server's egress proxy, never directly to Google, and the engine needs enough
memory for the largest download **Max Download Bytes** allows. Downloaded objects are written to the caller's node storage, not
to the engine host. The bucket, the prefix and the download cap are per-call
parameters a caller may set and an LLM may not. Access to the bucket is read-only:
there is no write, upload, or delete path in this node.

## Upstream docs

- [Google Cloud Storage documentation](https://cloud.google.com/storage/docs)
- [`google-cloud-storage` Python client](https://cloud.google.com/python/docs/reference/storage/latest)
- [Service account keys](https://cloud.google.com/iam/docs/keys-create-delete)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `gcs.bucketName` | `string` | **Bucket Name**<br/>The Google Cloud Storage bucket name. |  |
| `gcs.maxDownloadBytes` | `integer` | **Max Download Bytes**<br/>Reject downloads larger than this many bytes (default 50 MiB). Protects server disk from oversized objects. | `52428800` |
| `gcs.prefix` | `string` | **Path Prefix**<br/>Optional path prefix inside the bucket. |  |
| `gcs.profile` | `string` |  | `"default"` |

## Dependencies

- `google-auth` `>=2.23.3`
- `google-cloud-storage` `>=2.13.0`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_gcs)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
