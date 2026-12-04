# Egress proxy: your own outbound proxy

A deployment that reaches the internet only through its own proxy (a corporate gateway) sets the usual
proxy variables on the server. The egress proxy, which sends every request a pipeline's nodes make to an
outside service, then goes through it, as the nodes' own libraries did before.

## The variables

| Variable                                  | What it does                                                             |
| ----------------------------------------- | ------------------------------------------------------------------------ |
| `HTTPS_PROXY` (or `https_proxy`)          | The proxy every TLS connection to a service goes through                |
| `HTTP_PROXY` (or `http_proxy`)            | A node's own plain `http://` request on the open web (open egress)      |
| `ALL_PROXY` (or `all_proxy`)              | Used when `HTTPS_PROXY` (or, for `http://`, `HTTP_PROXY`) is not set   |
| `NO_PROXY` (or `no_proxy`)                | Services that go direct, never through the proxy                         |
| `RR_EGRESS_PROXY_RESOLVES`                | `true` only on a network where the proxy alone resolves public names: see below |

The lower-case name wins when both are set, as requests reads them. A connection's key never travels in
cleartext through a proxy: `HTTP_PROXY` is read only for a node's own `http://` request with no key on the
open web, as its library read it before.

A proxy URL is `http://host:port` or `https://host:port`, with optional credentials:
`http://user:password@proxy.corp:3128`. The credentials are sent to the proxy only, never to the service, and
no log line or error ever shows them: the proxy is named as `http://proxy.corp:3128`. An `https://` proxy is
verified with the usual trusted roots and the deployment's own CA bundle (see
[what the egress proxy trusts](egress-tls.md)).

A `socks://` proxy is not supported. The server logs an error naming the variable and starts, and every
request that would have gone through that proxy is refused, saying so: it is never sent around the proxy you
asked for.

## How a connection goes through it

This holds for every service a connection's key reaches and for a node's own requests on the open web (open
egress): a tunnel through `HTTPS_PROXY`, a plain `http://` request sent to `HTTP_PROXY` naming the address.

The egress proxy looks up the service's name and checks every address it resolves to, as it always does
(public addresses only, unless the workspace allows its own network). It then asks your proxy for a tunnel
**to the address it checked**, not to the name. Your proxy therefore connects to an address the egress proxy
already judged: a name your proxy's DNS would resolve somewhere else is never reached. TLS to the service runs
inside the tunnel and still checks the service's own certificate against its name.

A proxy that refuses a tunnel is named with its answer, for example
`the proxy at http://proxy.corp:3128 refused the tunnel: 407 Proxy Authentication Required`. Nothing then
falls back to a direct connection.

### Where only the proxy resolves public names

Some networks give the server no DNS for public names: only the proxy can resolve them. There the egress
proxy cannot look up and check an address itself. Setting `RR_EGRESS_PROXY_RESOLVES=true` makes it ask the
proxy for a tunnel **by name** instead. What it can still tell, it still refuses: a cloud metadata service's
name (`metadata.google.internal`, `instance-data` and the like); where the server does not reach its own
network, a name that is never public (`localhost`, names under `.internal`, `.local`, `.home.arpa` or a
cluster's `.svc`); and a name that does resolve on the server to an address it refuses. A name that resolves on
the server to an address `NO_PROXY` names goes direct. A name only your proxy can resolve is not checked: your
proxy, not the egress proxy, decides which address a connection's key goes to. Leave it off anywhere the server
can resolve public names.

## What goes direct

- **Your own network.** A service at a private or loopback address (a Milvus or a Qdrant on your LAN,
  reached where the workspace allows its own network) always goes direct: a key for a host on your network
  does not leave it. This differs from before, when a node's library sent such a request through the proxy
  unless `NO_PROXY` named it.
- **`NO_PROXY`.** Comma-separated, case-insensitive: `*` sends everything direct; a name matches itself and
  every name under it (`example.com` and `.example.com` both cover `api.example.com`); `host:port` matches that
  port only; an address or a CIDR block (`10.0.0.0/8`, `2001:db8::/32`) matches the address a name resolves to.
- **Database logins** (PostgreSQL, MySQL) never went through an HTTP proxy, and still do not. The clients the
  database nodes used before (libpq, PyMySQL, mysql-connector) read no proxy variable, so a login went straight
  to the database; sending it through the proxy would refuse logins that work today (many proxies allow
  `CONNECT` to port 443 only, and an `ALL_PROXY` of `socks5://` set for other tools would stop every login).
  The bundle in [what the proxy trusts](egress-tls.md) does apply to them.
