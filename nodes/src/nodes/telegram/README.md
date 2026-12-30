# telegram

A RocketRide source node that connects a Telegram bot to a pipeline; choose it when a bot’s messages and media should initiate pipeline work and receive a reply.

## About Telegram

Telegram is a messaging service with a Bot API. This node uses that API to receive updates, download attached files, and send text replies to the originating chat.

## What it does

Telegram receives text or supported attachments, sends each item to the matching pipeline lane, and returns the first pipeline answer to the sender. Choose it instead of a generic webhook when the input and response should follow Telegram’s bot update and reply flow. It supports polling for outgoing connections to the Bot API and webhook delivery for a publicly reachable callback.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `_source` | `text` | Text messages are written as text. |
| `_source` | `image` | Photos are downloaded and written as JPEG image data. |
| `_source` | `audio` | Audio files and voice messages are written as audio data. |
| `_source` | `video` | Videos are written as video data. |
| `_source` | `tags` | Documents are written as tagged data for a downstream parser. |

## Configuration

Choose the bot's Telegram connection, then choose the delivery mode that your deployment can support. Polling is the default and needs no public callback. Webhook mode additionally needs a reachable callback URL.

### Connection Mode

`polling` is the default. It clears any previously registered webhook, repeatedly calls Telegram’s update endpoint with a 30-second server timeout and up to 100 updates, and retries after errors (a refused poll or a network error is warned of and shown in the status, `Telegram Bot: getUpdates refused (error <code>)` or `Telegram Bot: polling error (<kind>)`, until a poll succeeds; a `409` conflict before the first successful poll also asks Telegram again to delete the webhook, in case the start could not; after one, the webhook belongs to another listener and is left alone); use it where the pipeline process can make outbound requests but cannot expose a public route.

Choose `webhook` only when Telegram can POST to a public HTTPS URL that reaches this pipeline. The node registers that URL and derives its local POST route from its path (or `/telegram/webhook` when the URL has no path). In webhook mode, incoming requests without the generated secret header are rejected with HTTP 403; malformed request bodies return HTTP 500.

### Webhook URL

This value is used only in webhook mode. Provide the complete public URL, including the path your reverse proxy or tunnel forwards to the pipeline’s shared web-server port. Leaving it empty makes webhook registration fail; use polling when a public route is unavailable.

## Authentication

The node holds no bot token of its own: it uses the one a **Telegram bot** connection holds (Settings → Agent Connections → Add connection → Telegram bot, then name it in the node's settings, for yourself, your team or the workspace). The node fetches the connection as the pipeline starts and keeps it until the pipeline ends, and sends the token only to the Telegram Bot API (`api.telegram.org`); the monitor information says a token is set and shows nothing of it. Telegram lets one listener at a time take a bot's updates (one webhook, or one polling consumer), so give each listening pipeline its own bot. A pipeline whose node has no connection chosen, or whose connection's token is empty, fails to start with a sentence naming what to do. At startup the node checks the token with Telegram's `getMe`: a token Telegram rejects (401 wrong or revoked, 404 malformed) aborts startup with `Telegram Bot: bot token rejected (HTTP <status>, error <code>)`. Each Bot API call of the start (`getMe`, `deleteWebhook`, `setWebhook`) waits at most 9 seconds. If `getMe` cannot be reached in that time, answers with a rate limit or server error, or sends a reply that is not a Bot API answer, the node logs a warning and goes on: in polling mode the poll loop keeps retrying, in webhook mode the webhook registration decides the start.

## Notes

### Message handling and replies

Both new and edited messages are considered. Unsupported updates are ignored. Files reported larger than 20 MiB are skipped before download, and download or pipeline failures return no reply while recording failed bytes in the monitor.

Only the first answer in the pipeline response is sent back. Replies longer than 4,096 characters are truncated with an ellipsis; errors from Telegram’s send operation are logged and do not crash the update handler.

### Webhook reachability

Webhook delivery uses the pipeline’s shared web server and requires the process entry point to provide it. The implementation notes that a multi-tenant cloud engine cannot expose an individual pipeline subprocess port to Telegram, so use polling there; the local POST route can still be used by a self-hosted deployment that forwards it publicly.

### What it says about a stream it sends

A media stream carries a description on its `BEGIN`: one JSON object, chosen by the
node that sends the stream. Nothing in the engine requires any key, so a consumer
reads each one with a default. This is what this node sends.

On `image`, `audio` or `video`, for each file it ingests:

- `source_mime` — the emitted stream's own mime type; the file's type as Telegram sends it, else this node's default for that kind of file (`audio/ogg` for a voice message, `image/jpeg` for a photo, and so on)
- `size` — the stream's byte length; always known: the file is downloaded before it is sent
- `origin` — how the stream came about; always `ingested`
- `stream_index` — which stream of this object, on this lane, counting from 0; always 0: each file is its own object, so it is that object's only stream

## Upstream docs

- [Telegram Bot API](https://core.telegram.org/bots/api)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `parameters.mode` | `string` | **Connection Mode**<br/>Polling works anywhere without a public URL. Webhook requires a public HTTPS endpoint. | `"polling"` |
| `parameters.webhookUrl` | `string` | **Webhook URL**<br/>Public HTTPS URL Telegram will POST updates to (e.g. https://your-server.com/telegram/webhook). Required for webhook mode; ignored when polling. |  |

## Dependencies

- `aiohttp` `>=3.14.1`
- `requests`
- `fastapi`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/telegram)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
