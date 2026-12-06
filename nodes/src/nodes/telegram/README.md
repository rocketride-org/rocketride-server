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

Set a bot token, then choose the delivery mode that your deployment can support. Polling is the default and needs no public callback. Webhook mode additionally needs a reachable callback URL.

### Connection Mode

`polling` is the default. It clears any previously registered webhook, repeatedly calls Telegram’s update endpoint with a 30-second server timeout and up to 100 updates, and retries after errors; use it where the pipeline process can make outbound requests but cannot expose a public route.

Choose `webhook` only when Telegram can POST to a public HTTPS URL that reaches this pipeline. The node registers that URL and derives its local POST route from its path (or `/telegram/webhook` when the URL has no path). In webhook mode, incoming requests without the generated secret header are rejected with HTTP 403; malformed request bodies return HTTP 500.

### Webhook URL

This value is used only in webhook mode. Provide the complete public URL, including the path your reverse proxy or tunnel forwards to the pipeline’s shared web-server port. Leaving it empty makes webhook registration fail; use polling when a public route is unavailable.

## Authentication

Set **Bot Token** to the token for the bot that should receive updates. The node uses it in its Bot API requests and displays only its final six characters in the monitor information. A missing token aborts startup after publishing a missing-token status.

This is the **Authentication** setting's default, **Bot Token** (`authMode: settings`), and every pipeline saved before that setting existed runs in it, unchanged.

### Connection

Set **Authentication** to **Telegram Connection** (`authMode: connection`) to keep the token out of the pipeline. The node then holds no token: add a Telegram connection in Settings → Agent Connections with the bot token from @BotFather (`123456:ABC-...`) and choose it for the node (for yourself, your team or the workspace). The connection's Test calls `getMe`, so a wrong token fails there. The node reaches `https://api.telegram.org` through the egress proxy, which puts the token in the path of each call (`/bot<token>/<method>`); the node's requests carry no token, a Bot Token the pipeline still stores is not read, and the monitor shows none of it. A pipeline started in this mode with no connection chosen for the node is refused naming the node; a node that starts with none publishes a no-connection status and stops.

The connection allows exactly the calls the node makes: `GET /getUpdates` (polling, with `offset`, `timeout` and `limit`), `POST /setWebhook` and `POST /deleteWebhook` (webhook registration), `POST /sendMessage` (the reply), and `GET /getMe` (the Test). A request the egress proxy refuses itself (a method the connection does not allow, Telegram unreachable from the server) is logged as `refused by the egress proxy: <reason>`, the proxy's own sentence, which names the connection's type and what was refused, never the token. The webhook's `X-Telegram-Bot-Api-Secret-Token` check is the same in both modes: that header carries a random value the node makes for each run, not the bot token.

One limit of this mode: files are not received. A file sent to the bot can be fetched only from `https://api.telegram.org/file/bot<token>/<path>`, a second place for the token that a connection cannot write yet, so in this mode photos, documents, audio, voice messages and videos are not downloaded or sent to the `image`, `audio`, `video` and `tags` lanes; the bot replies "This bot reads text messages only; files sent to it are not read." Use the Bot Token mode for a bot that takes files.

**Bot Token** is no longer a required field, since a connection-mode pipeline holds none; in the Bot Token mode an empty token still stops the node at its start, as described above.

## Notes

### Message handling and replies

Both new and edited messages are considered. Unsupported updates are ignored. Files reported larger than 20 MiB are skipped before download, and download or pipeline failures return no reply while recording failed bytes in the monitor.

Only the first answer in the pipeline response is sent back. Replies longer than 4,096 characters are truncated with an ellipsis; errors from Telegram’s send operation are logged and do not crash the update handler.

### Webhook reachability

Webhook delivery uses the pipeline’s shared web server and requires the process entry point to provide it. The implementation notes that a multi-tenant cloud engine cannot expose an individual pipeline subprocess port to Telegram, so use polling there; the local POST route can still be used by a self-hosted deployment that forwards it publicly.

## Upstream docs

- [Telegram Bot API](https://core.telegram.org/bots/api)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `telegram.authMode` | `string` | **Authentication**<br/>Bot Token: the token in this pipeline's Bot Token field. Telegram Connection: the bot token held by a Telegram connection (Settings > Agent Connections), which the egress proxy uses for each Bot API call; the pipeline holds none, and files sent to the bot are answered with a note that it reads text only. | `"settings"` |
| `Pipe.source.parameters` |  | **Bot Configuration** |  |
| `telegram.botToken` | `string` | **Bot Token**<br/>Telegram bot token from @BotFather (e.g. 123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11) |  |
| `telegram.mode` | `string` | **Connection Mode**<br/>Polling works anywhere without a public URL. Webhook requires a public HTTPS endpoint. | `"polling"` |
| `telegram.webhookUrl` | `string` | **Webhook URL**<br/>Public HTTPS URL Telegram will POST updates to (e.g. https://your-server.com/telegram/webhook). Required for webhook mode. |  |

## Dependencies

- `aiohttp` `>=3.14.1`
- `requests`
- `fastapi`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/telegram)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
