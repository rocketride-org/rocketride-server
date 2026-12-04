# Egress proxy: what it trusts over TLS

Every request a pipeline's nodes make to an outside service goes through the egress proxy, which adds the
connection's key and sends the request on. When the service is reached over TLS, the proxy checks its
certificate. This page says what the proxy trusts, and how to make it trust a private CA.

## The usual roots

- **HTTP services** (model providers, S3, Azure Blob, Google Cloud Storage and the rest): the
  [certifi](https://pypi.org/project/certifi/) bundle of public roots.
- **gRPC services** (Milvus): the operating system's trusted roots.
- **Database logins** (PostgreSQL, MySQL) with `sslmode` `verify-ca` or `verify-full`: the operating system's
  trusted roots, and a connection's own `sslrootcert` beside them.

The operating system's roots are read where the system installs them. `SSL_CERT_FILE` and `SSL_CERT_DIR` never
replace them (as they would for a program using OpenSSL's defaults on Linux): they are read as bundles of yours,
added beside them (see below).

## A private CA for the whole deployment

A deployment whose services sit behind a private CA sets one variable on the server, and every connection
trusts that CA:

| Variable              | Value                                                                    |
| --------------------- | ------------------------------------------------------------------------ |
| `RR_EGRESS_CA_BUNDLE` | A PEM file holding one or more CA certificates, or a directory of hashed certificates |

The bundle is trusted **beside** the usual roots, never instead of them, so a public service keeps
verifying.

If the path does not exist or holds no certificate (a file, or a directory with none in it), the server does
not start, and its log names the variable and the path. The bundle is read once, when the server starts: a
bundle you replace later takes effect at the next restart, and removing it meanwhile breaks nothing.

### Names honoured from before

Before the nodes reached services through the proxy, each node's own library read its own variable. The
proxy reads all of them too, so a deployment that set one keeps working with no change:

| Variable                           | Read before by                     |
| ---------------------------------- | ---------------------------------- |
| `SSL_CERT_FILE`, `SSL_CERT_DIR`    | OpenSSL and httpx                  |
| `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` | requests (the Azure SDK, many HTTP nodes) |
| `AWS_CA_BUNDLE`                    | botocore (S3)                      |
| `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` | grpcio (Milvus)                    |

Every bundle set is trusted by every connection, HTTP and gRPC alike. A path in one of these names that does
not load is logged as an error naming the variable and the path, and the server starts without it: a
variable left over from a service the deployment no longer uses must not stop the server.

## A private CA for one connection

Some connection types have their own **CA certificate (optional)** field: S3, Azure Blob Storage and Milvus.
Paste the PEM certificate of the CA that issued that service's certificate. It is trusted, beside the usual
roots and the deployment's bundle, for that connection's requests only. It is checked as it is saved: a
certificate that does not load, or one over 64 KB, is refused.

S3 and Azure Blob Storage connections can also turn the certificate check off, for a self-signed store. Only
a connection whose requests are signed has that switch (its key never travels, only a signature), and the
proxy logs it once per connection. A Milvus connection has no such switch: its key travels in each call.

## When a certificate is refused

The request fails with the reason named: `502 upstream_unreachable` over HTTP, `UNAVAILABLE` over gRPC. The
message says the certificate is not trusted, has expired, or names another host. It never names the key.
