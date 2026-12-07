# tool_deepl

A RocketRide tool node that gives an agent DeepL translation and text-rephrasing functions, with node defaults for common translation requests.

## About DeepL

DeepL is the external translation and rephrasing API this node calls over HTTPS. This node uses its translation endpoint and its Write rephrasing endpoint to process one text value or a batch.

## What it does

Use this node when an agent must translate text or rewrite it in a requested style or tone. It exposes tools only—there are no pipeline lanes—and returns a structured result plus the first result as a convenient `text` field. Pick it over a general LLM transformation when an API translation target, detected source language, or DeepL Write result is required.

## As a tool

Pipeline agents address these functions as `<node id>.<function>`, where the node id is this node's id in the pipeline (for example `tool_deepl_1.deepl_translate` for a node with id `tool_deepl_1`).

| Function | Description |
|---|---|
| `deepl_translate` | Translates text into a target language. |
| `deepl_write` | Rephrases text with an optional writing style or tone. |

### `deepl_translate`

`text` is required and accepts one non-empty string or a list of at most 50 non-empty strings. `target_lang` uses the call value when present and otherwise falls back to **Default Target Language**; `source_lang` is optional and is sent only when non-blank. Optional `formality`, `model_type`, boolean `preserve_formatting`, and non-blank `context` are added to the request when valid. The result is `success`, `translations`, first-result `text`, and `error`; invalid input or request failures return `success: false` with an empty result list and an error message.

### `deepl_write`

`text` has the same one-string-or-up-to-50-strings rule. Optional `target_lang` is restricted to `de`, `en-GB`, `en-US`, `es`, `fr`, `it`, `ja`, `ko`, `pt-BR`, `pt-PT`, or `zh`. Supply either optional `writing_style` or `tone`, never both; supplying both returns a failure without making an HTTP request. The result is `success`, `improvements`, first-result `text`, and `error`; invalid input or request failures use the same failure shape.

## Configuration

Choose a DeepL connection for the node, then configure the values that should be used when a translation call omits them. A valid tool-call argument takes precedence over a configured default.

### Default Target Language

This is the fallback target for `deepl_translate` and defaults to `EN-US`. Leave it as the common target for the node's callers, or set it to another target so agents do not need to repeat it. If neither the call nor configuration provides a non-blank target, translation returns an error.

### Formality

This is the fallback formality for translation and defaults to `default`. The supported values are `default`, `more`, `less`, `prefer_more`, and `prefer_less`; a valid call value overrides it. Change it when the translated output needs a consistent level of formality, while noting that unsupported target-language combinations are returned by DeepL as errors rather than silently ignored. A cleared or invalid default is omitted from the request when no valid call value is supplied.

### Model Type

This optional translation fallback defaults to empty, which omits it and lets the service choose. Valid values are `latency_optimized`, `quality_optimized`, and `prefer_quality_optimized`; a valid call value takes precedence. Set it only when this node needs a consistent quality or latency preference, and keep it blank when no preference should be sent.

## Authentication

The node has no `apikey` field and holds no key. Its service declares a `deepl`
credential, so the key is the one held by an **Agent Connections** connection of the
DeepL type: add one in Settings → Agent Connections with your DeepL API key and the
region of your plan, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The region picks the API: **Pro** (`api.deepl.com`, the default) or
**Free** (`api-free.deepl.com`). A DeepL API Free key ends in `:fx` and needs a
connection of the Free region; the node no longer picks the host from the key. The
node fetches its key when the pipeline starts; `ROCKETRIDE_DEEPL_APIKEY` is not read. A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one").

## Notes

### Request and error handling

Invalid text batches are rejected before an HTTP request. The node sends requests through the shared retrying POST helper (30-second timeout per attempt; connect timeouts, connection errors, 429 and 5xx responses are retried, four attempts in all, with exponential waits; a read timeout, 504 or 524 fails at once, since DeepL may still be translating; a redirect is not followed) and returns a structured failure for request errors or unexpected response bodies. The failures name what is wrong and where to fix it, never the key or a host:

- a key DeepL refuses (401 or 403): `DeepL: DeepL refused the key: check the connection chosen for this node in Agent Connections`;
- a key of the other plan than the connection's region (DeepL's 403 "Wrong endpoint"): the same sentence, followed by which way, read from the host DeepL's answer names: a Free key on a Pro connection (DeepL names `api-free.deepl.com`) adds `(a DeepL API Free key, ending :fx, needs a connection of the Free region)`; a Pro key on a Free connection (DeepL names `api.deepl.com`) adds `(a DeepL API Pro key, not ending :fx, needs a connection of the Pro region)`; an answer naming neither adds `(the key and the region are of different plans: a DeepL API Free key, ending :fx, needs a connection of the Free region, and any other key one of the Pro region)`;
- DeepL out of reach: `DeepL: could not reach DeepL (unreachable | timed out | TLS refused): check the connection chosen for this node in Agent Connections`;
- quota exhaustion (456) and rate limiting (429) keep their own messages, and any other status names DeepL's own message (such as a formality the target language does not take), sanitized: no URL, host or key, one line of at most 300 characters. The run log names the failure's type and its sanitized text, never the raw failure.

## Upstream docs

- [DeepL API documentation](https://developers.deepl.com/docs)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `targetLang` | `string` | **Default Target Language**<br/>Default target language for translation when the agent does not supply one. Regional variants are allowed (e.g. EN-US, EN-GB, PT-BR, PT-PT, ZH-HANS, ZH-HANT). | `"EN-US"` |
| `formality` | `string` | **Formality**<br/>Default formality for translation. Only honored by a subset of target languages; DeepL returns an error for unsupported ones, which the node surfaces. | `"default"` |
| `modelType` | `string` | **Model Type**<br/>Translation model to request. Empty lets DeepL choose its default. quality_optimized favors quality, latency_optimized favors speed, prefer_quality_optimized uses quality where available and otherwise falls back. | `""` |

## Dependencies

- `httpx`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_deepl)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
