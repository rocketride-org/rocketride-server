# Uploads

Users put files of up to 500 MB into their store through Claude's file transfers, ChatGPT's file parameters, the dropper widget, or a single-use `curl` link, and a pipe run then takes the file by path. Each link works once, for one hour, for one path.

## Sub-features

- `p15-uploads`: each route reaches the store, the link is single use, one hour, one path and capped at 500 MB, and the dropper shows the saved path when the app already sent the file. Body unwritten (piece 6).
- `s1-dropper-host`: system check. The dropper renders in an MCP Apps host from a real tool result, with screenshots.

## How to get to it (user POV)

- The model calls `upload_file`; the app shows the dropper, or uploads the file itself, or the user runs the `curl` line the result gives.

## Driving it with rrv

Preconditions:

- For p15: the redesign surface is listed, `tools/upload.py` exists and the upload route writes into the store (`open_write` in `apps.py`); until then p15 reports not built. The widget origin the host uses (`http://rrv-widget.localhost:<host port>`) is allowed on the upload route by however piece 6 configures widget origins; record the setting here.

- **Host (s1).** `bin/journeys/system.mjs` reads the tool's `ui://` resource, serves it on its own origin, connects ext-apps `AppBridge` in headless Chromium, sends the tool input and result, and screenshots `dropper-ready.png`. Choosing a file then shows the widget's answer (`dropper-after-upload.png`, `upload-observation.txt`, `host-events.json`).
- **curl link (p15, to write).** Call `upload_file` for `rrv/up.bin`; `curl -F file=@<1 MB file> <link>` returns success and `fs_read`/`fs_stat` shows the file; the same link again is refused; a link for another path is refused; a link older than an hour is refused (shorten the hour only through a setting piece 6 adds, never by editing code).
- **Size (p15, to write).** A 500 MB file (sparse file under `ctx.scratch`, deleted after) is stored; 500 MB plus one byte is refused with the cap.
- **Dropper (p15, to write).** Through the s1 host: the drop zone uploads a file that then appears in the store; when the tool result says the app already sent the file, the widget shows the saved path and no drop zone.

## Gotchas

- Today (491776ab4) the widget's upload from a non-local origin is blocked by CORS (`RR_CORS_ORIGINS` allows only localhost), which is the plan's unconfirmed claude.ai problem reproduced locally. s1 records it as an observation; p15 owns the fix.
- The host stand-in does not enforce the resource's CSP the way Claude and ChatGPT do. Hosted apps stay manual checks for Dylan.
- Until piece 6, `upload_file` takes the token of a run the caller can see and its link feeds that run. s1 starts one with `execute_write run_dropper_pipe` (the echo pipe is enough), then calls `upload_file {token}`.
