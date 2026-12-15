# Uploads

Users put files of up to 500 MB into their store through Claude's file transfers, ChatGPT's file parameters, the dropper widget, or a single-use `curl` link, and a pipe run then takes the file by path. Each link works once, for one hour, for one path.

## Sub-features

- `p15-uploads` (`bin/journeys/uploads.mjs`): each route reaches the store, the link is single use, one hour, one path and capped at 500 MB, and the dropper shows the saved path when the app already sent the file.
- `s1-dropper-host` (`bin/journeys/system.mjs`): system check. The dropper renders in an MCP Apps host from a real `upload_file` result, with screenshots. It starts no run, and fails if a run of alice's appears while it works and can't be stopped.

## How to get to it (user POV)

- The model calls `upload_file {path}`. The app sends the file itself (Claude, ChatGPT), or the result gives `upload_url` for the dropper or `curl -T <file> "<upload_url>"`.

## Driving it with rrv

Preconditions:

- p15 is built once the redesign surface is listed, `tools/upload.py` exists and the upload route writes into the store (`open_write` in `apps.py`).
- Launch sets `RR_CORS_WIDGET_ORIGINS=http://rrv-widget.localhost:<host port>` on both engines, so the widget's upload from the host stand-in passes CORS on the upload route only, as deployed engines allow Claude's and ChatGPT's widget origins.
- Launch sets `MCP_UPLOAD_LINK_SECONDS=10` on the OSS engine only (`OSS_LINK_SECONDS` in `bin/lib/launch.mjs`), so p15 sees a link expire without waiting an hour. The SaaS engine keeps the hour, which p15 checks from `expires_at`.

What p15 drives, all as alice on the SaaS engine unless said:

- **curl link.** `upload_file` for `rrv/p15/curl.bin` gives a link that expires in an hour and caps at 500,000,000 bytes. `curl -T` of a 1 MB file stores it at that path, `fs_read` reads it back, the same link again is 404, and bob's `fs_stat` doesn't see it.
- **One path.** The link with `?path=` is refused (400), then stores only at its own path.
- **One hour.** On the OSS engine, a link used after `expires_at` is 404.
- **Size.** A sparse 500,000,000-byte file is stored and deleted. 500,000,001 bytes is 413 with the cap, and nothing is stored. The scratch file is deleted right after.
- **Dropper.** Through the host stand-in, the drop zone stores the chosen file (`p15-dropzone-*.png`), and the widget says where.
- **ChatGPT's file parameter.** `chatgpt_file.download_url` points at a local server the journey runs. The server downloads it into the store (a loopback-bound engine allows a local link; a deployed one takes https to public addresses only), and the dropper shows the saved path with no drop zone (`p15-saved-*.png`).
- **Claude's file transfers.** The files extension's round trip, sent by hand as Claude sends it: the call declares `io.modelcontextprotocol/files` upload, gets `upload_required` with a single-use PUT target, sends the bytes there, and the retry with `requestState` answers the saved path.

Not driven: the real Claude and ChatGPT apps. Claude transfers files only for directory-listed connectors with approved hosts, and the host stand-in doesn't enforce a widget's CSP. They stay manual checks for Dylan.

## Gotchas

- The host stand-in does not enforce the resource's CSP the way Claude and ChatGPT do.
- A widget upload is a `PUT` of the raw file, so the browser sends a CORS preflight. Without `RR_CORS_WIDGET_ORIGINS` the engine allows only localhost origins, and the widget's upload fails from a host sandbox origin.
