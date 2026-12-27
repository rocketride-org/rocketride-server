# llm_gmi_cloud

A RocketRide LLM node that connects GMI Cloud-hosted models to a pipeline through
GMI Cloud's OpenAI-compatible API.

## About GMI Cloud

GMI Cloud is a cloud platform for deploying and serving AI models through managed
inference endpoints. Its catalog includes open-weight models and access to models
from multiple providers.

## What it does

Connects GMI Cloud-hosted models to a pipeline via an OpenAI-compatible API. Use it
as an `llm` invoke connection for agents and other nodes that need an LLM, or wire
it directly through the question and answer lanes.

Built on **langchain-openai's `ChatOpenAI`** client pointed at GMI Cloud's `/v1` API
with the key of the node's GMI Cloud connection; the connection names the
endpoint host (see Authentication). `temperature` is fixed at `0`, except for the models whose vendor
refuses one (GPT-5.4, GPT-5.5 and Claude Opus 4.7, whose entries pin `fixedTemperature`): they are sent
none. Rate-limit and
connection errors are treated as retryable (see Error handling).

When the node configuration is validated, the node checks it against its schema (and
warns about a model id that looks like a vision model); it no longer test-calls GMI Cloud:
a connection's key is tested in Agent Connections.

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector, then choose a connection (see
Authentication); the connection holds the key and names the endpoint host, for every
model. Each listed model pins its model id and context limit. The default is
**DeepSeek-V4-Pro** (`deepseek-ai/DeepSeek-V4-Pro`), on the serverless API.

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call. Every call goes to the connection's one endpoint host, so a call may choose only among the models that host serves.

### Models

| Model | Model id | Context tokens | Output tokens | Served on |
| ----- | -------- | -------------- | ------------- | --------- |
| DeepSeek-V4-Pro **(default)** | `deepseek-ai/DeepSeek-V4-Pro` | 1,000,000 | 384,000 | serverless API |
| GPT-5.5 | `openai/gpt-5.5` | 1,050,000 | 128,000 | serverless API |
| Gemma 4 31B | `google/gemma-4-31b-it` | 256,000 | — | serverless API |
| Gemma 4 26B A4B | `google/gemma-4-26b-a4b-it` | 256,000 | — | serverless API |
| GPT-5.4 mini | `openai/gpt-5.4-mini` | 400,000 | 128,000 | serverless API |
| Claude Opus 4.7 | `anthropic/claude-opus-4.7` | 1,000,000 | — | serverless API |
| GPT-5.4 | `openai/gpt-5.4` | 1,050,000 | 128,000 | serverless API |
| Claude Sonnet 4.6 | `anthropic/claude-sonnet-4.6` | 1,000,000 | — | serverless API |
| Gemini 3.1 Pro | `google/gemini-3.1-pro-preview` | 1,048,576 | 65,536 | serverless API |
| Gemini 3.1 Flash-Lite Preview | `google/gemini-3.1-flash-lite-preview` | 128,000 | — | serverless API |
| Claude Opus 4.6 | `anthropic/claude-opus-4.6` | 1,000,000 | — | serverless API |
| GPT-5.2 | `openai/gpt-5.2` | 400,000 | — | serverless API |
| Gemini 3 Flash | `google/gemini-3-flash-preview` | 1,048,576 | 65,536 | serverless API |
| DeepSeek-V3.2 | `deepseek-ai/DeepSeek-V3.2` | 163,840 | — | serverless API |
| Claude Opus 4.5 | `anthropic/claude-opus-4.5` | 200,000 | — | serverless API |
| GPT-5.1 | `openai/gpt-5.1` | 400,000 | — | serverless API |
| Claude Sonnet 4.5 | `anthropic/claude-sonnet-4.5` | 200,000 | — | serverless API |
| GPT-5 | `openai/gpt-5` | 400,000 | — | serverless API |
| Qwen3-Coder-480B-A35B-Instruct-FP8 | `Qwen/Qwen3-Coder-480B-A35B-Instruct-FP8` | 131,072 | — | dedicated deployment |
| DeepSeek-Prover-V2-671B | `deepseek-ai/DeepSeek-Prover-V2-671B` | 131,072 | — | serverless API |
| Qwen3-235B-A22B-FP8 | `Qwen/Qwen3-235B-A22B-FP8` | 131,072 | — | dedicated deployment |
| Qwen3-32B-FP8 | `Qwen/Qwen3-32B-FP8` | 131,072 | — | dedicated deployment |
| Llama 4 Maverick 17B 128E Instruct FP8 | `meta-llama/Llama-4-Maverick-17B-128E-Instruct-FP8` | 1,048,576 | — | dedicated deployment |
| DeepSeek-V3-0324 | `deepseek-ai/DeepSeek-V3-0324` | 163,840 | — | serverless API |
| GPT-4o | `openai/gpt-4o` | 128,000 | — | serverless API |
| Custom model | _(user-specified)_ | editable | editable | the connection's host |

DeepSeek-V4-Pro, GPT-5.5, GPT-5.4 mini, GPT-5.4, Gemini 3.1 Pro and Gemini 3 Flash reason before they answer and
count that against the output limit, so they pin their whole output window. The other listed models pin no output
limit, so their replies are capped at the node's default of 4,096 tokens.

Deprecated models: `anthropic/claude-opus-4.7`, `openai/gpt-5.4`, `anthropic/claude-sonnet-4.6`, `google/gemini-3.1-pro-preview`,
`google/gemini-3.1-flash-lite-preview`, `anthropic/claude-opus-4.6`, `openai/gpt-5.2`, `google/gemini-3-flash-preview`,
`deepseek-ai/DeepSeek-V3.2`, `anthropic/claude-opus-4.5`, `openai/gpt-5.1`, `anthropic/claude-sonnet-4.5`,
`openai/gpt-5`, `Qwen/Qwen3-Coder-480B-A35B-Instruct-FP8`, `deepseek-ai/DeepSeek-Prover-V2-671B`,
`Qwen/Qwen3-235B-A22B-FP8`, `Qwen/Qwen3-32B-FP8`, `meta-llama/Llama-4-Maverick-17B-128E-Instruct-FP8`,
`deepseek-ai/DeepSeek-V3-0324` and `openai/gpt-4o`. The settings form does not offer them for a new choice. A pipeline
that already uses one keeps it, and the form shows it marked deprecated. Move such pipelines to a current model, for
example `deepseek-ai/DeepSeek-V4-Pro` in place of an older DeepSeek model, `google/gemma-4-31b-it` in place of a Llama
or Qwen model, or `openai/gpt-5.5` in place of `openai/gpt-5.4`, `openai/gpt-5.2` or a Claude model.

### Custom model

Select **Custom model** to provide a GMI Cloud model id, its context limit (16,384 by
default) and its output limit (4,096 when left empty). It is served on the connection's
endpoint host, like every model. Open-weight identifiers use `org/model-name`, such as
`deepseek-ai/DeepSeek-V4-Pro`; proxied identifiers use `provider/model-name`, such as
`openai/gpt-5.4-mini`.

## Authentication

The node has no `apikey` or endpoint URL field and holds no key. Its service declares a
`gmi` credential, so the key is the one held by an **Agent Connections** connection of
the GMI Cloud type: add one in Settings → Agent Connections with your GMI Cloud API key
and the endpoint host, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings).

**The connection's endpoint host picks where requests go.** It is the part of the
endpoint URL before `.gmi-serving.com` (up to three labels); the type appends
`.gmi-serving.com` and the `/v1` path, so no connection reaches outside gmi-serving.com:

| Models | Endpoint host | Requests go to |
|--------|---------------|----------------|
| Serverless API models (the default) | `api` (or empty) | `https://api.gmi-serving.com/v1` |
| A dedicated deployment's models | the deployment's own, `x` for `https://x.gmi-serving.com/v1` | `https://x.gmi-serving.com/v1` |

The deploy-on-demand models (Llama and Qwen) need a
dedicated deployment: deploy the model in the [GMI Cloud console](https://console.gmicloud.ai)
and make a connection whose endpoint host is that deployment's. A pipeline that uses
serverless models and a dedicated deployment uses one node (and one connection) for each:
the two connections hold the same GMI Cloud key, each with its own endpoint host. (Before
connections, one node picked the host per call from the call's model; a connection pins one.)

The node fetches its key when the pipeline starts. A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one"). The connection reaches `https://<endpoint host>.gmi-serving.com/v1`.
GMI's documentation does not show a dedicated endpoint's URL (the console does); if yours
has a path other than /v1, a port, or more than three labels before gmi-serving.com, the
connection cannot reach it yet. The node reaches only GMI Cloud's API (a host under
gmi-serving.com); for your own server use the OpenAI-compatible node (`llm_openai_api`)
with an OpenAI-compatible connection.

## Notes

### Error handling

A refused key is shown as `Invalid API key.`, an unreachable API as `Failed to connect to
the GMI Cloud API.`, a rate limit as `GMI Cloud rate limit: <error>`, and any other API
error as `GMI Cloud API error: <error>`.

Rate-limit and connection errors (timeouts included) are retried first, and the error
is shown once the retries are spent; the others fail at once.

### Save-time validation

When the node configuration is saved, it is checked against its schema: an unlisted model,
or a Custom model with no model id, is rejected there. If the model id looks like a
vision/multimodal model (contains `vl`, `vision`, `visual`, or `multimodal`), a warning
suggests a vision node instead. Nothing is sent to GMI Cloud.

### Model sync

The `sync_models` tooling has a provider for this node (`llm_gmi_cloud`) that reads GMI
Cloud's own model list with a GMI Cloud key of its own.

Token limits come from GMI Cloud itself, with one exception: for the models GMI
resells rather than hosts (`openai/…`, `anthropic/…`, `google/…`), the vendor's
published limits apply, so those models track `llm_openai`, `llm_anthropic` and
`llm_gemini`. For a model GMI runs on its own hardware, the context window is
GMI's choice, and no third-party database can state it: OpenRouter and LiteLLM
list the same open-weight model with different windows per host.

For the same reason the sync runs **only** with that key. GMI's IDs
(`Qwen/Qwen3-32B-FP8`) appear in no other catalogue, so a keyless run would mark
every model here deprecated. Without the key the provider is skipped and
nothing changes — see [Why some providers need their own key](https://github.com/rocketride-org/rocketride-server/blob/develop/tools/sync_models/README.md#why-some-providers-need-their-own-key).

## Upstream docs

- [GMI Cloud model catalogue](https://www.gmicloud.ai/models)
- [GMI Cloud console](https://console.gmicloud.ai)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>GMI Cloud LLM model. The Llama and Qwen models run on a dedicated deployment: choose a GMI Cloud connection whose endpoint host is that deployment's. The others run on the serverless API (endpoint host api).<br/>One of: `deepseek-ai/DeepSeek-V4-Pro`, `openai/gpt-5.5`, `google/gemma-4-31b-it`, `google/gemma-4-26b-a4b-it`, `openai/gpt-5.4-mini`, `anthropic/claude-opus-4.7`, `openai/gpt-5.4`, `anthropic/claude-sonnet-4.6`, `google/gemini-3.1-pro-preview`, `google/gemini-3.1-flash-lite-preview`, `anthropic/claude-opus-4.6`, `openai/gpt-5.2`, `google/gemini-3-flash-preview`, `deepseek-ai/DeepSeek-V3.2`, `anthropic/claude-opus-4.5`, `openai/gpt-5.1`, `anthropic/claude-sonnet-4.5`, `openai/gpt-5`, `Qwen/Qwen3-Coder-480B-A35B-Instruct-FP8`, `deepseek-ai/DeepSeek-Prover-V2-671B`, `Qwen/Qwen3-235B-A22B-FP8`, `Qwen/Qwen3-32B-FP8`, `meta-llama/Llama-4-Maverick-17B-128E-Instruct-FP8`, `deepseek-ai/DeepSeek-V3-0324`, `openai/gpt-4o`, `custom` | `"deepseek-ai/DeepSeek-V4-Pro"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Total Tokens | `16384` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. |  |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_gmi_cloud)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
