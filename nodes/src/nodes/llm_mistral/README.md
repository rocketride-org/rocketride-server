# llm_mistral

A RocketRide LLM node that connects Mistral AI's chat models to a pipeline.

## What it does

Connects Mistral AI models to your pipeline. Used primarily as an `llm` invoke connection
by agents and other nodes that need an LLM. Can also be used directly via lanes.

Uses the official **`mistralai`** Python SDK (3.x, built on httpx2)
and calls the `chat.complete` endpoint. Each request carries
the SDK's own timeout (300 s). Requests are sent with
`temperature: 0.0` for deterministic responses and no `max_tokens` cap, so the model
decides output length.

Prompts are validated against the model's context window before sending. Token counts are
estimated heuristically (about 1.25 tokens per word, adjusted for punctuation and long
words); no tokenizer round-trip is made. The context limit comes from the selected
model's `modelTotalTokens`; if not configured, a built-in per-model default is used,
falling back to 32,768 tokens for unknown models.

Failed API calls are retried automatically with exponential backoff (see
[Retries and error handling](#retries-and-error-handling)), and raw provider errors are
rewritten into user-friendly messages.

When you save the node configuration, it is checked against the node's schema and a
custom model's context limit must be greater than 0. No probe request is sent to
Mistral AI: a connection's key is tested in Agent Connections.

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector to pin the Mistral model id and its declared
context and output limits. Most users only need to select a model and choose a
connection (see Authentication). The default is **Mistral Large 4** (`mistral-large-4-0`).

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and sends each request on the call's model. The call's output limit is not sent: requests carry no `max_tokens` cap, as under [Custom model](#custom-model). A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Mistral 5 Flash | `mistral-5-flash` | 1,000,000 | 256,000 |
| Mistral 5 Nano | `mistral-5-nano` | 1,000,000 | 256,000 |
| Mistral Large 4 **(default)** | `mistral-large-4-0` | 1,000,000 | 1,000,000 |
| Mistral Small 4 | `mistral-small-2603` | 256,000 | 209,715 |
| Mistral Small Latest | `mistral-small-latest` | 256,000 | 209,715 |
| Ministral 3 (14B) | `ministral-14b-2512` | 256,000 | 209,715 |
| Ministral 3 (8B) | `ministral-8b-2512` | 256,000 | 209,715 |
| Ministral 3 (3B) | `ministral-3b-2512` | 256,000 | 104,857 |
| Ministral 14B Latest | `ministral-14b-latest` | 256,000 | 209,715 |
| Ministral 8B Latest | `ministral-8b-latest` | 256,000 | 209,715 |
| Ministral 3B Latest | `ministral-3b-latest` | 256,000 | 104,857 |
| Mistral Medium 3.5 | `mistral-medium-3-5` | 256,000 | 209,715 |
| Mistral Medium Latest | `mistral-medium-latest` | 256,000 | 131,072 |
| Devstral 2 | `devstral-2512` | 256,000 | 209,715 |
| Devstral Latest | `devstral-latest` | 256,000 | 256,000 |
| Devstral Medium Latest | `devstral-medium-latest` | 256,000 | 256,000 |
| Mistral Large 3 | `mistral-large-2512` | 256,000 | 209,715 |
| Magistral Medium 1.2 | `magistral-medium-2509` | 128,000 | 40,000 |
| Magistral Medium Latest | `magistral-medium-latest` | 128,000 | 40,000 |
| Magistral Small 1.2 | `magistral-small-2509` | 128,000 | 4,096 |
| Magistral Small Latest | `magistral-small-latest` | 128,000 | 40,000 |
| Codestral | `codestral-2508` | 128,000 | 204,800 |
| Codestral Latest | `codestral-latest` | 128,000 | 8,191 |
| Mistral Medium 3.1 | `mistral-medium-2508` | 128,000 | 4,096 |
| Devstral Medium 1.0 | `devstral-medium-2507` | 128,000 | 128,000 |
| Devstral Small 1.1 | `devstral-small-2507` | 128,000 | 128,000 |
| Mistral Small 3.2 | `mistral-small-2506` | 128,000 | 4,096 |
| Mistral Medium 3 | `mistral-medium-2505` | 128,000 | 8,191 |
| Mistral Large 2.1 | `mistral-large-2411` | 131,072 | 128,000 |
| Mistral Large 2.0 | `mistral-large-2407` | 131,072 | 104,857 |
| Custom model | _(user-specified)_ | editable | editable |

Mistral publishes no output limit for Mistral Large 4, so its output limit is its
1,000,000-token context window. The node never sends the output limit to Mistral.

Mistral 5 Flash and Mistral 5 Nano are in Public Preview at Mistral.

Deprecated models: `mistral-medium-3-5`, `mistral-medium-latest`, `devstral-2512`,
`devstral-latest`, `devstral-medium-latest`, `mistral-large-2512`, `magistral-medium-2509`,
`magistral-medium-latest`, `magistral-small-2509`, `magistral-small-latest`,
`codestral-2508`, `codestral-latest`, `mistral-medium-2508`, `devstral-medium-2507`,
`devstral-small-2507`, `mistral-small-2506`, `mistral-medium-2505`, `mistral-large-2411`
and `mistral-large-2407`. The settings form does not offer them for a new choice. A
pipeline that already uses one keeps it, and the form shows it marked deprecated. Move such
pipelines to a current model, for example `mistral-large-4-0` in place of `mistral-large-2512`
or the Medium models, or `mistral-small-2603` in place of `mistral-small-2506` and the
Magistral Small models.

### Custom model

Select **Custom model** to enter another Mistral model id, its context limit, and its
output limit. The custom defaults are 32,768 context tokens and 209,715 output tokens;
set the context limit to the model's actual window: the node logs a debug-level message when a prompt
exceeds it, but still sends the prompt, and Mistral may then reject the request. The output limit is not sent to Mistral (requests carry no
`max_tokens` cap); the node lowers it to the context limit, requires at least 1,024,
and reports it to nodes that ask for the model's output length.

## Authentication

The node has no `apikey` field and holds no key. Its service declares a `mistral`
credential, so the key is the one held by an **Agent Connections** connection of the
Mistral AI type: add one in Settings → Agent Connections with your Mistral AI API key
(created in the [Mistral AI console](https://console.mistral.ai/)), then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node fetches its key when the
pipeline starts. A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one").

## Notes

### Retries and error handling

Transient failures (timeouts, network errors, rate limits, HTTP 5xx) are retried with
exponential backoff. Retry budget scales with the model tier:

| Model tier                      | Retries | Base delay |
| ------------------------------- | ------- | ---------- |
| `large` models                  | 3       | 2.0 s      |
| `medium` / `magistral` models   | 2       | 1.5 s      |
| All other (small / edge) models | 2       | 1.0 s      |

Non-retryable errors fail immediately. Whatever the cause, the raw API error is mapped to
a user-friendly message: authentication failures, rate limits, quota/billing issues,
invalid input, model unavailability, server errors, content-policy violations, timeouts,
and network problems each get a specific explanation instead of a stack trace.

## Upstream docs

- [Mistral AI documentation](https://docs.mistral.ai/)
- [Mistral AI console](https://console.mistral.ai/)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>Mistral AI model selection<br/>One of: `mistral-5-flash`, `mistral-5-nano`, `mistral-large-4-0`, `mistral-small-2603`, `mistral-small-latest`, `ministral-14b-2512`, `ministral-8b-2512`, `ministral-3b-2512`, `ministral-14b-latest`, `ministral-8b-latest`, `ministral-3b-latest`, `mistral-medium-3-5`, `mistral-medium-latest`, `devstral-2512`, `devstral-latest`, `devstral-medium-latest`, `mistral-large-2512`, `magistral-medium-2509`, `magistral-medium-latest`, `magistral-small-2509`, `magistral-small-latest`, `codestral-2508`, `codestral-latest`, `mistral-medium-2508`, `devstral-medium-2507`, `devstral-small-2507`, `mistral-small-2506`, `mistral-medium-2505`, `mistral-large-2411`, `mistral-large-2407`, `custom` | `"mistral-large-4-0"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Maximum context length in tokens | `32768` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. | `209715` |

## Dependencies

- `mistralai` `>=3`
- `mistral-common[sentencepiece]`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_mistral)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
