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
so the connection must list every one of them. Include and exclude paths take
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

### Saved pipes

A pipe saved with the old fields converts when it is opened, validated,
started or published:

- `url`, `accessKey`, `secretKey`, `region` and `useSSL` (the `parameters`
  group) are dropped;
- the store (`objstore`'s URL) or the region (`aws`) the pipe used is named, so
  a connection can be chosen for it;
- the store's URL is named once more with a warning that the old node never
  checked its TLS certificate, so a private-CA or self-signed store worked
  unchecked. The node checks it now; the warning names the connection's
  **CA certificate (optional)** field.
  A store that fails the check says so when the node runs ("The S3 store could
  not be reached", with the cause and the same field);
- `buckets` is filled from the include paths' first segments, with a warning
  naming them.

A bucket written as a pattern (an include path such as `logs-*/archive/*`, or
one naming a variable) names no single bucket, so no connection could grant
it: the conversion refuses the pipe and leaves it as it was saved. Replace the
pattern with an include path per bucket (`logs-2024/archive/*`,
`logs-2025/archive/*`), then list those buckets in `buckets` and in the node's
S3 connection. A pattern after the bucket, in the key, stays as it is.

A target writes into the bucket its store path names, and `buckets` must list
it: the node's connection is asked for the buckets its saved `buckets` names, so
a store path outside them is refused when the node starts, before anything is
sent - and refused again at each operation, where the bucket is read out of the
path.

A new node's key store and endpoint URL are keyed by its buckets. A converted
node keeps the key the old node made, its old URL and access key, so it neither
scans everything again nor gives its objects new URLs. The conversion writes the
old URL into the node's hidden `stateKey`, and at each run the server completes
it with the access key ID of the node's S3 connection, a plain field of the
connection. It holds while that connection is for the store the pipe used and
holds the access key ID the pipe used. When the pipe set no URL, the store is any
endpoint under `amazonaws.com` or `amazonaws.com.cn` on port 443 or 80, either
of which counts as default whatever the scheme. An endpoint on another port, or in another AWS partition (such
as an ISO region's `s3.us-iso-west-1.c2s.ic.gov`), keys the node by its buckets.
A connection for another store keys the node by its buckets instead, and it
scans in full once, as changing the URL did before. A connection with another
access key ID (a rotated key) completes the key with that one: the node scans in
full once and its objects get new URLs, as rotating the key in the pipe did
before.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
