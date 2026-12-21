# reducto

A RocketRide data node that uploads each incoming document to Reducto, then emits its reconstructed Markdown text and each detected table; use it when Reducto's parsing options match the documents you need to process.

## About Reducto

Reducto provides a document-parsing API for extracting content from files.
This node uses the Reducto Python client to upload document bytes, request a
parse, and convert the returned blocks into text and table outputs for a
RocketRide pipeline.

## What it does

Reducto buffers one document from the `tags` lane, uploads it, and calls the
Reducto parse API. It builds Markdown from the returned blocks and writes each
table both within that text and as a separate item on `table`. Pick it when you
want its simple OCR/figure options or can provide its advanced `enhance`
settings; choose a different parser when the required output is not the
block-based Markdown this node reconstructs.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `tags` | `text` | Markdown reconstructed from returned content blocks. |
| `tags` | `table` | Each returned `table` block, as separate Markdown content. |

## Configuration

Simple mode is the default (**Advanced Mode** off). Use it for the three
built-in enhancement choices; switch to Advanced Mode only when you need to
send raw Reducto `enhance` dictionaries. The simple and advanced settings are
mutually exclusive in the implementation. The node panel keeps the Advanced
Mode switch and its three dictionaries under a closed **More options** line.

### Advanced Mode

With **Advanced Mode** off, the node builds the `enhance` request from the
three simple toggles. With it on, it ignores those toggles and reads **Options**,
**Advanced Options**, and **Experimental Options** as Python dictionary
literals. Empty fields are omitted; present dictionaries merge in that order,
so a later field overrides an earlier key. Use Python syntax such as
`{'ocr_mode': 'agentic'}`, not JSON syntax such as `{"enabled": true}`:
validation uses `ast.literal_eval` and rejects a value that is not a dictionary.

### Simple-mode enhancement choices

**Contains Handwritten Text** adds `ocr_mode: 'agentic'`; enable it for
handwriting or small text and table-cell corrections. **Contains Non-English
Text** adds `ocr_system: 'multilingual'`; enable it for non-Germanic languages
or Unicode symbols. **AI Summarize Figures/Images** adds
`summarize_figures: true`; leave it off when the original figure content is
more useful than a generated summary. All three default to off.

In Simple mode the node always sends `summarize_tables: false`, regardless of
the figure-summary setting. In Advanced Mode, supply any desired behavior in
the dictionaries instead.

## Authentication

The node's configuration has no `api_key` field. Its service declares a `reducto`
credential, so the key is the one held by an **Agent Connections** connection of the
Reducto type: add one in Settings → Agent Connections with your Reducto API key, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node fetches the
key from its connection when the pipeline starts and keeps it in memory for the run.
The connection reaches Reducto's US platform (`https://platform.reducto.ai`)
unless its **Custom endpoint** names another: the EU or AU platform, or a Reducto of your
own. A Reducto of your own behind a private CA, or with a self-signed certificate, takes
that CA's PEM certificate in the connection's **CA certificate**, trusted beside the usual
roots and the server's outbound CA, never instead of them, and used only with a Custom
endpoint. `REDUCTO_BASE_URL` is no longer read by the node: set the address as the Custom
endpoint of the node's Reducto connection. While the variable is set in the engine's
environment, a pipe holding the node is refused before it starts, rather than risk
sending the documents to another platform. A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one"). Configuration validation checks the option dictionaries
only; it sends nothing to Reducto.

The node pins `reductoai` 0.27.0. Each request keeps the SDK's own timeout: one hour,
with five seconds to connect.

## Notes

### Output and failure behavior

The node performs a remote parse only when processing a buffered document.
It writes text or tables only when their respective output lane has a listener.
If the upload or the parse fails, the document fails, naming why, and the
node writes nothing for it:

- Reducto's HTTP status when Reducto refused it (`Reducto answered HTTP 401`
  for a key it does not take);
- a timeout or an unreachable server.

Before R344 such a document came back as empty text with no tables.

### Redirects

The node's Reducto client follows no redirect: a 3xx answer fails the request,
where the SDK's default client followed it.

### Markdown reconstruction

Returned `title`, `section_header`, and `list_item` blocks become Markdown
headings and bullets. Table blocks are included in the full text and emitted
separately. A `figure` block is emitted as ordinary content unless figure
summarization was enabled, in which case it is prefixed with
`[DIAGRAM/IMAGE SUMMARY]:`.

## Upstream docs

- [Reducto documentation](https://docs.reducto.ai/overview)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `parse_mode` | `boolean` | **Advanced Mode**<br/>Toggle to use the advanced parse mode, and have access to the full set of options from the Reducto API. In advanced mode the simple-mode switches are ignored. | `false` |
| `Contains_Handwritten_Text` | `boolean` | **Contains Handwritten Text**<br/>Simple mode: enables Agentic OCR mode for better handwriting recognition and small text/table cell corrections. | `false` |
| `Contains_Non_English_Text` | `boolean` | **Contains Non-English Text**<br/>Simple mode: enables the Multilingual OCR system which can parse non-Germanic languages and unicode symbols. | `false` |
| `Summarize_Text` | `boolean` | **AI Summarize Figures/Images**<br/>Simple mode: generate AI summaries for figures, diagrams, and images using vision-language models. | `false` |
| `options` | `string` | **Options**<br/>Advanced mode: options for the Reducto API as a Python dictionary, e.g. {'key': 'value', 'flag': True}. Empty keeps the API defaults. See https://docs.reducto.ai/parsing/default-configurations for the available options and examples. | `""` |
| `advanced_options` | `string` | **Advanced Options**<br/>Advanced mode: advanced options for the Reducto API as a Python dictionary. Empty keeps the API defaults. | `""` |
| `experimental_options` | `string` | **Experimental Options**<br/>Advanced mode: experimental options for the Reducto API as a Python dictionary. Empty keeps the API defaults. | `""` |

## Dependencies

- `reductoai` `==0.27.0`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/reducto)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
