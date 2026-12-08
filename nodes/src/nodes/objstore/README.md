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
- for a store behind a private CA, that CA's certificate (PEM), trusted beside
  the usual roots; and, only for a self-signed store whose CA cannot be given,
  **Verify the store's certificate** turned off.

Choose a connection for the node at any level (you, a team, the workspace). The
node never sees the key. Every request goes through the egress proxy, which
checks that the connection grants it and signs it with the key. The server does
not check a connection's address: whether a store on a private address
(`localhost`, a LAN host) can be reached is the operator's network policy.

### Buckets

`buckets` lists the buckets the node reads. It is the node's credential scope,
so the connection must list every one of them. Include and exclude paths take
the form `bucket/folder/*`, and the first segment of every include path must be
one of `buckets`: a path in any other bucket is refused, and so is a pattern in
the bucket's place (`*/folder/*`). Scanning the root lists the node's own
buckets. The node never asks for the account's bucket listing.

## Notes

### One library, two services

Both services name the same `objstore` library, which the engine loads once,
on the first lookup of either. That load registers both services' factories
and initializes the AWS SDK, which is shut down again when the engine unloads
its nodes.

### Through the egress proxy

The node sends each request to its connection's proxy URL, `<proxy>/h/s3`, in
path style (`/h/s3/<bucket>/<key>`). It carries the node's label in
`x-rr-credential` and the engine's token in `x-rr-engine`, and no signature:
the node signs nothing, and sends each body unhashed (`UNSIGNED-PAYLOAD`).
The SDK computes a checksum only where an operation requires one (it is sent
as a header, never as an aws-chunked trailer), and no redirect is followed.
The proxy's TLS is verified, under k8s against the CA the task names. The AWS
SDK reads no region, profile or instance metadata from its environment, and
ignores the engine's system proxy. Its own log stops at Warn, because its
request headers carry the engine's token. The node drops a key's leading `/`
(so `/x` is the key `x`); any other key S3 takes reaches the store: the proxy
sends it on byte for byte, whatever it holds (`/`, `%`, `\`, empty or `.`
segments, spaces, UTF-8). It refuses only a key that climbs above its
bucket with `..` (such as `../x`), one that reads back to its bucket and names
no object (such as `a/..`), one holding NUL, or a `%` that starts no escape,
and the node reports the proxy's reason as it gave it.

### Saved pipes

A pipe saved with the old fields converts when it is opened, validated,
started or published:

- `url`, `accessKey`, `secretKey`, `region` and `useSSL` (the `parameters`
  group) are dropped;
- the store (`objstore`'s URL) or the region (`aws`) the pipe used is named, so
  a connection can be chosen for it;
- the store's URL is named once more with a warning that the old node never
  checked its TLS certificate, so a private-CA or self-signed store worked
  unchecked. The proxy checks it now; the warning names the connection's
  **CA certificate (optional)** field and **Verify the store's certificate**.
  A store that fails the check says so when the node runs ("could not be
  reached through the egress proxy", with the cause and the same two fields);
- `buckets` is filled from the include paths' first segments, with a warning
  naming them.

A bucket written as a pattern (an include path such as `logs-*/archive/*`, or
one naming a variable) names no single bucket, so no connection could grant
it: the conversion refuses the pipe and leaves it as it was saved. Replace the
pattern with an include path per bucket (`logs-2024/archive/*`,
`logs-2025/archive/*`), then list those buckets in `buckets` and in the node's
S3 connection. A pattern after the bucket, in the key, stays as it is.

A target writes into the bucket its store path names, and `buckets` must list
it: the proxy grants the buckets the node's saved `buckets` names, so a store
path outside them is refused when the node starts, before anything is sent.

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
