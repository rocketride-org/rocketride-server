# llm_baidu_qianfan

A RocketRide LLM node that calls Baidu Qianfan ERNIE chat models through Qianfan's OpenAI-compatible chat-completions API.

## What it does

Connects a pipeline to Baidu Qianfan ERNIE large language models for chat-based text
generation, question answering, summarization, and Chinese-language enterprise AI
workflows. Questions arriving on the `questions` lane are answered by the configured
ERNIE model and emitted on the `answers` lane.

Uses **langchain-openai** (`ChatOpenAI`) over the **openai** Python SDK, pointed at
Qianfan's OpenAI-compatible API with the key of the node's Baidu Qianfan
connection; the connection names the region (see Authentication). Temperature is fixed
at `0` for deterministic output, and generation is capped at the selected model's
output-token limit.

When the node configuration is validated, the node checks it against its schema, and
warns about a model name that is blank once trimmed or a token limit that is not above 0;
it no longer test-calls Qianfan: a connection's key is tested in Agent Connections.

At runtime, rate-limit and connection errors are treated as retryable; authentication
and other API errors fail immediately with one fixed sentence (see Error handling).

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector: one of the listed ERNIE models, or
**Custom model** for another model on your account, then choose a connection (see
Authentication); the connection holds the key and names the region, for every model.
Each listed model pins its model id, context window, and output limit. The default is
**ERNIE 5.1** (`ernie-5.1`).

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| ERNIE-Light-DT-1.0 | `ernie-light-dt-1.0` | 1,000,000 | 128,000 |
| ERNIE 5.1 **(default)** | `ernie-5.1` | 128,000 | 65,536 |
| ERNIE-5.0-Thinking-Preview | `ernie-5.0-thinking-preview` | 128,000 | 8,192 |
| ERNIE-4.5-Turbo-128K | `ernie-4.5-turbo-128k` | 128,000 | 4,096 |
| ERNIE-4.5-Turbo-32K | `ernie-4.5-turbo-32k` | 32,768 | 4,096 |
| Custom model | _(user-specified)_ | editable | editable |

ERNIE-Light-DT-1.0 is a deep-thinking model: its output limit includes its chain of thought.

Deprecated models: `ernie-4.5-turbo-128k`, `ernie-4.5-turbo-32k` and `ernie-5.0-thinking-preview`. The settings form
does not offer them for a new choice. A pipeline that already uses one keeps it, and the form shows it marked
deprecated. Move such pipelines to a current model, for example `ernie-5.1` in place of `ernie-4.5-turbo-128k`.

### Custom model

Select **Custom model** to enter a Qianfan model id, its context length, and its
output limit, so you can target any model available on your Qianfan account. The
custom defaults are 32,768 total tokens and 4,096 output tokens.

## Authentication

The node has no `apikey` or base URL field and holds no key. Its service declares a
`qianfan` credential, so the key is the one held by an **Agent Connections** connection
of the Baidu Qianfan type: add one in Settings → Agent Connections with your Qianfan API
key and the region that issued it, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The key must have access to the selected model.

**The connection's region picks the API.** Each region's API version is part of its
address, so the region alone says where requests go:

| Region | Requests go to |
|--------|----------------|
| China (mainland), the default | `https://qianfan.baidubce.com/v2` |
| International | `https://api.baiduqianfan.ai/v1` |

The key and the region in one connection must belong to the same Qianfan environment.

The node fetches its key when the pipeline starts. A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one"). The node reaches only Baidu Qianfan's API; for your own server use
the OpenAI-compatible node (`llm_openai_api`) with an OpenAI-compatible connection.

## Notes

### Error handling

A refused key is shown as "Baidu Qianfan API key is invalid or unauthorized.", a rate
limit as "Baidu Qianfan rate limit exceeded. Please try again later.", an unreachable API
as "Failed to connect to the Baidu Qianfan API." and any other API error as "An error
occurred with the Baidu Qianfan API."

A rate limit and a connection error are retried first; the error is shown once the
retries are spent.

### Model sync

The `sync_models` tooling has a provider for this node (`llm_baidu_qianfan`) that reads
Qianfan's own model list with a Qianfan key of its own. Its filter keeps the `ernie-*`
text chat models; embedding, rerank, image, vision-language (`vl`), audio and speech
variants are excluded, because they belong in dedicated nodes.

The sync runs **only** with that key. Qianfan's IDs are its own — OpenRouter lists a
single ERNIE model, and none of the three this node serves — so a keyless run could add
nothing but a foreign ID. Without the key the provider is skipped and nothing changes:
see [Why some providers need their own key](https://github.com/rocketride-org/rocketride-server/blob/develop/tools/sync_models/README.md#why-some-providers-need-their-own-key).

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>Baidu Qianfan model selection<br/>One of: `ernie-light-dt-1.0`, `ernie-5.1`, `ernie-5.0-thinking-preview`, `ernie-4.5-turbo-128k`, `ernie-4.5-turbo-32k`, `custom` | `"ernie-5.1"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Maximum context length in tokens | `32768` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Maximum generated tokens | `4096` |

## Dependencies

- `openai`
- `langchain`
- `langchain-core`
- `langchain-openai`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_baidu_qianfan)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
