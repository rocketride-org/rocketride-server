---
title: Self-hosting
sidebar_position: 4
description: Every RocketRide engine serves the MCP endpoint automatically, with nothing extra to install or start. Find the URL for a self-hosted engine.
---

# Self-hosting

Every RocketRide engine serves the MCP endpoint automatically; there is
nothing extra to install or start:

```text
http://<host>:5565/mcp
```

The engine binds `localhost` by default, so the endpoint is only reachable
from the machine itself until you configure a wider bind host. The moment you
do, OAuth requires `MCP_EXPECTED_AUDIENCE` (below). API-key auth
(`Authorization: Bearer rr_...`) is the simplest sign-in for a self-hosted
engine. On an engine not bound to localhost (this includes the Docker image, even
with a `127.0.0.1` port mapping), the key must start with `rr_`; other API
keys are refused with 401. An engine started with `RR_APIKEY` (the
open-source account) accepts only that one key, so an OAuth bearer token is
refused there; OAuth tokens are accepted only by an engine running the hosted
account.

> **Note:** when neither `RR_MCP_ENGINE_URI` nor `MCP_RESOURCE_IDENTIFIER` is set,
> the engine runs MCP tool calls against itself (`ws://127.0.0.1:<port>`; `ws://[::1]:<port>`
> for a `::` bind, `ws://<bind address>:<port>` for a bind to one specific IP address, and
> `ws://127.0.0.1:<port>` for a bind host that is a name, which also logs a warning).
> Upload links name the same address, so they work only for clients that can reach it.
> For clients on other machines, run the engine on a bind host that is not localhost
> and set `MCP_RESOURCE_IDENTIFIER` to the public URL of its `/mcp` endpoint (an
> `https://` address they can reach): upload links and the engine address then follow
> it. An engine bound to localhost names `http://127.0.0.1:<port>` in upload links
> whatever `MCP_RESOURCE_IDENTIFIER` says, so setting the variable alone, on a
> localhost-bound engine behind a TLS proxy, does not move them.
>
> With `MCP_RESOURCE_IDENTIFIER` set and `RR_MCP_ENGINE_URI` not, the engine address is
> the identifier's origin (`wss://<public host>`, no path): each tool call leaves the
> engine and comes back through your proxy as a WebSocket connection. A proxy that
> forwards only `/mcp` does not carry it, and tool calls fail. Either forward WebSocket
> upgrades on that origin to the engine, or also set `RR_MCP_ENGINE_URI` to an address
> of the engine itself (`ws://127.0.0.1:<port>` for an engine that listens on all
> interfaces), which keeps tool calls off the proxy.
>
> Engine image 3.6.0 and earlier read `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` where
> this version reads `RR_MCP_ENGINE_URI` and `RR_APIKEY`, and with nothing set they
> connect tool calls to `wss://api.rocketride.ai` (RocketRide Cloud), not to your
> engine: `initialize` and `tools/list` succeed, then every tool call fails with
> `Invalid or revoked API key`. On those versions, set
> `ROCKETRIDE_URI=ws://127.0.0.1:<port>`.

A Docker command that works end to end (MCP calls then use
`Authorization: Bearer rr_local`):

```bash
docker run -d --name rocketride-engine --platform linux/amd64 \
  -p 127.0.0.1:5565:5565 \
  -v rocketride-data:/opt/data \
  --restart unless-stopped \
  -e RR_APIKEY=rr_local \
  ghcr.io/rocketride-org/rocketride-engine:latest
```

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `MCP_RESOURCE_IDENTIFIER` | `https://api.rocketride.ai/mcp` | Public URL of your `/mcp` endpoint (the OAuth resource identifier). Must match the deployed URL exactly. |
| `MCP_AUTHORIZATION_SERVER` | `https://auth.rocketride.ai` | OAuth authorization server advertised in discovery metadata. |
| `MCP_EXPECTED_AUDIENCE` | _(unset)_ | Audience OAuth tokens must carry. For the default Zitadel setup this is a **project id**, not a URL. When unset, OAuth tokens are accepted only on loopback binds. |
| `MCP_JWKS_URL` | `<issuer>/oauth/v2/keys` | Where token signing keys are fetched from. |
| `RR_MCP_ENGINE_URI` | _(derived)_ | Engine address MCP tools connect back to; also the origin the widget CSP allows. Upload links never use it: they name this MCP server's own origin, which differs whenever the engine is another host. The engine config key `rocketride_uri` wins over it. When neither is set: `ws://127.0.0.1:<port>` (or `ws://[::1]:<port>`) on a loopback bind, otherwise, when `MCP_RESOURCE_IDENTIFIER` is set, its origin with `https`→`wss` / `http`→`ws`; on a non-loopback bind with neither set (for example the Docker image), `ws://127.0.0.1:<port>`, so tool calls stay on this engine (`ws://[::1]:<port>` for a `::` bind, `ws://<bind address>:<port>` for a bind to one specific IP address, and `ws://127.0.0.1:<port>` for a bind host that is a name, which logs a warning). This server's own origin takes the same defaults: `http://127.0.0.1:<port>` on a loopback bind, the origin of `MCP_RESOURCE_IDENTIFIER` when it is set, and otherwise the `http://` form of the address above, never RocketRide Cloud. When either address is such a default on a non-loopback bind, the engine logs one warning: set `MCP_RESOURCE_IDENTIFIER` to the engine's public address for clients on other machines. The engine logs both resolved values at startup. `ROCKETRIDE_URI` is the address a client connects to and is never read here. |
| `RR_MCP_ENGINE_AUTH` | `RR_APIKEY` | Credential of the module's shared engine client (the engine config key `rocketride_auth` wins over it). Unset, the engine's own key `RR_APIKEY` is used. `ROCKETRIDE_AUTH` and `ROCKETRIDE_APIKEY` are what a client sends and are never read here. |
| `MCP_UI_DOMAIN` | _(unset)_ | ChatGPT's widget domain: an origin such as `https://widgets.example.com`, unique to your app, which ChatGPT requires when you submit an app with widgets. It is sent on every widget resource as `_meta["openai/widgetDomain"]`, ChatGPT's own key, and never as `_meta.ui.domain`: each host has its own domain format, and Claude shows an error instead of the widget when `ui.domain` is not its own hash of the connector URL. Other hosts get no domain and use their default sandbox origin. Unset: no domain is sent. A value that is not an `https` origin (or `http` on a loopback host) is ignored with a warning. Give an internationalized host name in its ASCII (`xn--`) form. |
| `RR_CORS_WIDGET_ORIGINS` | _(unset)_ | The MCP Apps widget origins allowed to upload, comma-separated, such as `https://*.claudemcpcontent.com,https://*.web-sandbox.oaiusercontent.com`. `*` stands for one host label. They apply to the upload route (`/mcp/upload/...`) only, without credentials, since the link authorizes itself. Unset: no widget origin may upload unless `RR_CORS_ORIGINS` lists it. |
| `MCP_UPLOAD_LINK_SECONDS` | `3600` | How long an upload link from `upload_file` lives, in seconds. It can only shorten the hour. |
| `RR_MCP_RATE_LIMIT_REQUESTS_PER_MINUTE` | `3000`, or `0` on a loopback bind | Requests to `/mcp` one signed-in account may send per minute. A request over the limit gets 429 with `Retry-After` in seconds. All of an account's API keys and OAuth tokens share one count, kept in the engine process's memory. `0` turns the limit off. A value that is not a whole number of 0 or more is ignored with a warning that names the variable, and the default applies. |
| `RR_MCP_RATE_LIMIT_CALLS_PER_MINUTE` | `600`, or `0` on a loopback bind | Tool calls one signed-in account may make per minute, counted the same way. A call over the limit does not run and returns `error_type: "RateLimited"` with the seconds to wait in `retry_after`. `0` turns the limit off. |
| `MCP_OPENAI_APPS_CHALLENGE_TOKEN` | _(unset)_ | Served as the plain-text body of `GET /.well-known/openai-apps-challenge` for OpenAI's plugin domain verification. Unset: the route answers 404. |

Three related guards to know about:

- The engine address must be encrypted when it points at a **remote** engine: a
  cleartext value addressing a non-loopback host fails boot (any scheme other
  than `wss://` / `https://`, in any letter case, and a value with no scheme,
  which the client connects as `http://`), because the caller's own credential is sent to the engine in the first DAP
  `auth` message. The check keys on the engine's target host, not on the bind:
  a loopback-bound MCP server pointed at a remote engine is refused just the
  same, while `ws://127.0.0.1:5565` / `http://localhost:5565` stays allowed on
  any bind. Use `wss://` (or an `https://` `MCP_RESOURCE_IDENTIFIER`) for a
  remote engine, in practice via a TLS-terminating reverse proxy.
- On a non-loopback bind with `MCP_EXPECTED_AUDIENCE` unset, **all** OAuth
  tokens are refused with an explicit error; a deploy that forgets the
  audience fails loudly instead of accepting every token.
- Once an audience is configured, opaque (non-JWT) OAuth tokens are refused
  too, so a misconfigured identity provider cannot silently bypass the
  audience check.

### Local development

`MCP_DEV_NO_AUTH=1` (or the engine config key `mcp_dev_no_auth`) disables
authentication on `/mcp`, honored only when the engine binds a loopback host
(`localhost`, `127.0.0.1`, `::1`); on any other bind the bypass is ignored
and auth stays on.

### OAuth discovery document

The discovery document at `/.well-known/oauth-protected-resource/mcp` is
served publicly by design; it is how an unauthenticated client learns where
to authenticate. Publishing it does not open `/mcp` itself. (Its path is
derived from `MCP_RESOURCE_IDENTIFIER`; if you set a resource identifier with
no `/mcp` path, the document moves to `/.well-known/oauth-protected-resource`
accordingly.)

### OpenAI domain verification

OpenAI's plugin portal verifies the MCP host by fetching
`/.well-known/openai-apps-challenge` and comparing the body with the token it
generated. Set `MCP_OPENAI_APPS_CHALLENGE_TOKEN` to that token; the engine serves
it as plain text, publicly, with surrounding whitespace removed. The route is
always registered and answers 404 while the variable is unset.

## What differs on a self-hosted engine

A self-hosted engine serves the same five tools as RocketRide Cloud. A few
things differ:

- **Search matches keywords only.** There is no search index, so `search`
  matches the words of the query against the functions and your own pipes.
  RocketRide Cloud also matches by meaning.
- **The README rule applies.** A pipe version needs a real README to go live
  for any audience, as on RocketRide Cloud.
- **Local requests only.** An engine bound to localhost answers `/mcp` only
  for loopback host names and its own origin, so a web page that rebinds a
  name to `127.0.0.1` is refused (`421` or `403`). An engine on any other bind
  needs a bearer credential on every call instead.
- **No usage analytics.** RocketRide Cloud sends PostHog one event per MCP
  tool call: the tool, the function or `@public` pipe it ran (any other pipe
  is sent as `private pipe`), whether it failed and why, how long it took,
  the app's name and the organization. It never sends the user, argument values,
  results, search words or credentials. An engine sends these events only when
  both `RR_POSTHOG_PUBLISHABLE_KEY` and `RR_POSTHOG_HOST` are set, so a
  self-hosted engine sends nothing unless you set them. Set
  `RR_MCP_ANALYTICS=off` to turn the events off either way.

## Security notes for operators

- **Inline-only pipelines**: no tool accepts a server-local pipeline path, so
  an authenticated caller cannot make the engine read pipeline definitions off
  its host filesystem.
- **No tool reads the engine host's disk.** `send_files` takes paths in the
  caller's file store, as the `fs_*` functions do, never paths on the machine
  the engine runs on.
- **Credential names, never values**: the connection functions report which
  connections exist; the values never transit MCP.
- **Rate limits per account.** `/mcp` counts requests and tool calls per
  signed-in account (`RR_MCP_RATE_LIMIT_*`, above), off on a loopback bind
  unless set. Each engine process keeps its own counts, so with several
  replicas each one has its own budget. With the loopback dev bypass on, a
  request with no credential is not counted. Requests that fail sign-in are
  refused before they are counted; to limit those, or to limit by client
  address, put the endpoint behind your own gateway.
- **No credentials in errors.** Error text a tool returns is cleaned of
  passwords, keys, tokens, connection-string secrets and URL user info before
  the model sees it. Successful results are not changed.
- **Stateless transport**: no sessions and no sticky-session requirement, so
  the endpoint load-balances freely. There is one exception. The server's question
  before a destructive call, and an app's file transfer, carry state that only
  the process that sent it can read. If the app's answer reaches another
  process, or the engine restarted, it is refused, and the app has to call
  again. Pipe runs and upload links also live in the process's memory.

## FAQ

**My self-hosted server refuses OAuth tokens.**
On a non-loopback bind, OAuth tokens are refused until
`MCP_EXPECTED_AUDIENCE` is set; a deploy that forgets it fails loudly instead
of accepting every token. API-key auth is unaffected.

**Do widgets work on my server?**
Only after the widget bundle is built (`./builder mcp-widgets:build`). For
hosted apps such as Claude and ChatGPT, also list their widget origins in
`RR_CORS_WIDGET_ORIGINS`. See
[Resources & Widgets](/connect/mcp/http/resources-and-widgets#the-file-dropper).
