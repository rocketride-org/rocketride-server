# objstore

A RocketRide source and target endpoint for S3 buckets: Amazon S3 itself, or any S3-compatible object store such as MinIO.

## What it does

The node scans objects in one or more buckets and feeds them into the pipeline
on the `tags` lane, and can export, download, or delete objects as a target.
It registers two services backed by the same implementation: `aws` for Amazon
S3 and `objstore` for S3-compatible stores. Both reach their store the same
way, through an S3 connection; the two differ only in the URLs of the objects
they name.

## Lanes

| Input | Output | Description |
| ----- | ------ | ----------- |
| `_source` | `tags` | Emits the scanned objects to be processed. |

## Configuration

### The S3 connection

The store, its region and its access key are not the node's. They belong to an
**S3** connection in Settings > Agent Connections, which holds:

- the endpoint: `https://s3.<region>.amazonaws.com` on AWS, or an S3-compatible
  store's URL, such as `http://127.0.0.1:9000` for a local MinIO;
- the region requests are signed for;
- the access key ID and secret, and a session token for temporary credentials;
- the buckets the connection may reach;
- for a store behind a private CA, or a self-signed one, that CA's certificate
  (PEM; a self-signed certificate is its own CA), trusted beside the usual
  roots. The store's certificate is always verified: there is no switch to
  turn the check off.

Choose a connection for the node at any level (you, a team, the workspace). The
node asks the server for the connection when it opens an endpoint, builds its
own S3 client from that connection's keys and endpoint, and talks to the store
directly, signing each request itself. The key lives only in that client, and
never in a log, an error message or the pipeline's data.

### Buckets

`buckets` lists the buckets the node reads. It is the node's credential scope,
so the connection must allow every one of them. Include and exclude paths take
the form `bucket/folder/*`, and the first segment of every include path must be
one of `buckets`: a path in any other bucket is refused, and so is a pattern in
the bucket's place (`*/folder/*`). Scanning the root lists the node's own
buckets. The node never asks for the account's bucket listing.

The list is checked on **every operation that names a bucket** - a scan, a read,
a write (single or multipart), a stat, a change check, a delete, the tagging
pair and a permissions read - where the bucket name is read out of the path, so
no request is built for a bucket the node does not list, whatever named it.

## Notes

### One library, two services

Both services name the same `objstore` library, which the engine loads once,
on the first lookup of either. That load registers both services' factories
and initializes the AWS SDK, which is shut down again when the engine unloads
its nodes.

### Straight to the store

The node sends each request to its connection's own endpoint, in path style
(`/<bucket>/<key>`), signed by the SDK with the connection's access key, secret
and region - the region matters, because the store checks a signature against
it. No redirect is followed, and the AWS SDK reads no region, profile or
instance metadata from its environment and ignores the engine's system proxy.
Its own log stops at Warn. The node drops a key's leading `/` (so `/x` is the
key `x`); any other key S3 takes reaches the store as it is.

A connection that names **no** CA is verified against whatever the SDK's
transport trusts by default - the platform's own roots - and nothing the engine
writes is involved.

A connection may name its own CA, trusted **beside** the usual roots rather
than instead of them. On Windows this SDK build ships only the WinHTTP client,
which verifies against the Windows certificate store and ignores a CA file, so
a Windows engine cannot apply the connection's **CA certificate (optional)**
field: the node says so once when it starts, and a store behind a private CA
needs that CA installed in the Windows certificate store for the engine. The
connection is not refused for naming one, because a connection shared with
Linux engines may name a CA the Windows store already trusts.

A store that could not be reached, or that answered nothing, says so and names
the field that settles the commonest cause: **CA certificate (optional)**,
where the store's own authority belongs (on Windows, the Windows certificate
store), and ends "Certificate verification can no longer be turned off". A CA
field holding no certificate that can be read fails the start, naming the
field. A refusal whose answer carries no body
to explain it - a HEAD's does not - says what its status means and what to
check, rather than handing on a bare number.

### Targets and scan state

A target writes into the bucket its store path names, and `buckets` must list
it: the node's connection is asked for the buckets its saved `buckets` names, so
a store path outside them is refused when the node starts, before anything is
sent - and refused again at each operation, where the bucket is read out of the
path.

The node's key store and endpoint URL are keyed by its buckets. A node that
already holds an endpoint key in its hidden `stateKey` keeps it, with its scan
state and its objects' URLs, while its S3 connection is for the store that key
belongs to: the key is completed at each run with the connection's access key
ID. A connection for another store keys the node by its buckets, and a
connection with another access key ID (a rotated key) completes the key with
that one; either way the node scans in full once and its objects get new URLs.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### AWS S3 (`services.aws.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `buckets` | `array<string>` | **Buckets**<br/>The buckets this node reads. Each include path starts with one of them, and the node's S3 connection must allow each one. |  |
| `include` | `array` | Example path: [bucket_name]/[folder_name]/* or [bucket_name]/* |  |
| `exclude` | `array` | Example path: [bucket_name]/[folder_name]/* or [bucket_name]/* |  |

### Object Storage (`services.objstore.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `buckets` | `array<string>` | **Buckets**<br/>The buckets this node reads. Each include path starts with one of them, and the node's S3 connection must allow each one. |  |
| `include` | `array` | Example path: [bucket_name]/[folder]/* |  |
| `exclude` | `array` | Example path: [bucket_name]/[folder]/* |  |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/objstore)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
