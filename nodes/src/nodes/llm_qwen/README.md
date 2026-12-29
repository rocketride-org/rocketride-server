# llm_qwen

A RocketRide LLM node that connects Alibaba Cloud Qwen models to a pipeline via the DashScope API.

## What it does

Provides Qwen chat completions to the pipeline. Used primarily as an `llm` invoke connection by agents and other nodes that need an LLM, and can also be used directly via lanes.

Uses **LangChain's `ChatOpenAI`** client pointed at DashScope's OpenAI-compatible endpoint (`/compatible-mode/v1`) with the key of the node's DashScope connection; the connection names the region (see Authentication). Temperature is fixed at `0`, and `max_tokens` is taken from the selected model's output token limit (`modelOutputTokens`).

When the node configuration is validated, the node checks it against its schema (and a custom context limit above 0); it no longer test-calls DashScope: a connection's key is tested in Agent Connections.

## Lanes

| Lane in     | Lane out  | Description                                          |
|-------------|-----------|------------------------------------------------------|
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector to set the Qwen model id and token limits,
then choose a connection (see Authentication); the connection holds the key and names the
DashScope region that issued it, for every model. Each listed model keeps its model id and
token values fixed. The default is **Qwen3.7-Plus** (`qwen3.7-plus`), Alibaba's balanced tier.

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Qwen4-35B-A3B | `qwen4-35b-a3b` | 1,000,000 | 128,000 |
| Qwen4-Max | `qwen4-max` | 1,000,000 | 131,072 |
| Qwen3.8-Max-0902 | `qwen3.8-max-0902` | 1,000,000 | 131,072 |
| Qwen3.8-Flash | `qwen3.8-flash` | 1,000,000 | 131,072 |
| Qwen3.8-27B | `qwen3.8-27b` | 1,000,000 | 131,072 |
| Qwen3.8-2.4T-A95B | `qwen3.8-2.4t-a95b` | 1,000,000 | 131,072 |
| Qwen3.8-Max | `qwen3.8-max` | 1,000,000 | 131,072 |
| Qwen3.7-Flash | `qwen3.7-flash` | 1,000,000 | 65,536 |
| Qwen3.7-Plus **(default)** | `qwen3.7-plus` | 1,000,000 | 131,072 |
| Qwen3.7-Max | `qwen3.7-max` | 1,000,000 | 131,072 |
| Qwen3.6-27B | `qwen3.6-27b` | 262,144 | 65,536 |
| Qwen3.6-Flash | `qwen3.6-flash` | 1,000,000 | 65,536 |
| Qwen3.6-35B-A3B | `qwen3.6-35b-a3b` | 262,144 | 65,536 |
| Qwen3.6-Max-Preview | `qwen3.6-max-preview` | 262,144 | 65,536 |
| Qwen3.6-Plus | `qwen3.6-plus` | 1,000,000 | 65,536 |
| Qwen3.5-122B-A10B | `qwen3.5-122b-a10b` | 262,144 | 65,536 |
| Qwen3.5-27B | `qwen3.5-27b` | 262,144 | 65,536 |
| Qwen3.5-35B-A3B | `qwen3.5-35b-a3b` | 262,144 | 65,536 |
| Qwen3.5-397B-A17B | `qwen3.5-397b-a17b` | 262,144 | 65,536 |
| Qwen3-Coder-Next | `qwen3-coder-next` | 262,144 | 235,929 |
| Qwen3-Max | `qwen3-max` | 262,144 | 65,536 |
| Qwen3-Next-80B-A3B-Instruct | `qwen3-next-80b-a3b-instruct` | 262,144 | 235,929 |
| Qwen3-Next-80B-A3B-Thinking | `qwen3-next-80b-a3b-thinking` | 262,144 | 235,929 |
| Qwen3-Coder-30B-A3B-Instruct | `qwen3-coder-30b-a3b-instruct` | 262,144 | 235,929 |
| Qwen3-30B-A3B-Instruct-2507 | `qwen3-30b-a3b-instruct-2507` | 262,144 | 32,000 |
| Qwen3-30B-A3B-Thinking-2507 | `qwen3-30b-a3b-thinking-2507` | 81,920 | 32,768 |
| Qwen Plus 0728 | `qwen-plus-2025-07-28` | 1,000,000 | 32,768 |
| Qwen-Flash | `qwen-flash` | 1,000,000 | 32,768 |
| Qwen3-Coder-Flash | `qwen3-coder-flash` | 1,000,000 | 65,536 |
| Qwen3-Coder-Plus | `qwen3-coder-plus` | 1,000,000 | 65,536 |
| Qwen3-235B-A22B-Thinking-2507 | `qwen3-235b-a22b-thinking-2507` | 131,072 | 117,964 |
| Qwen3-235B-A22B | `qwen3-235b-a22b` | 131,072 | 8,192 |
| Qwen3-30B-A3B | `qwen3-30b-a3b` | 131,072 | 16,384 |
| Qwen3-32B | `qwen3-32b` | 131,072 | 16,384 |
| Qwen3-14B | `qwen3-14b` | 131,072 | 16,384 |
| Qwen3-8B | `qwen3-8b` | 131,072 | 8,192 |
| Qwen-Max | `qwen-max` | 32,768 | 8,192 |
| Qwen-Plus | `qwen-plus` | 1,000,000 | 32,768 |
| Qwen-Turbo | `qwen-turbo` | 131,072 | 8,192 |
| Custom model | _(user-specified)_ | editable | editable |

Deprecated models: `qwen3.7-max`, every Qwen3.6, Qwen3.5 and Qwen3 model, `qwen-max`, `qwen-plus`, `qwen-flash`,
`qwen-turbo` and `qwen-plus-2025-07-28`. Alibaba has retired them, has scheduled their retirement, or sells a newer
model of the same tier. The settings form does not offer them for a new choice. A pipeline that already uses one keeps
it, and the form shows it marked deprecated. Move such pipelines to a current model, for example `qwen3.7-plus` in
place of `qwen-plus` or `qwen3.6-plus`, `qwen3.8-flash` in place of `qwen-flash`, or `qwen4-max` in place of
`qwen-max`.

### Custom model

Select **Custom model** to enter a DashScope model id exactly as DashScope names it
(for example `qwen2.5-72b-instruct`), its total context length in tokens, and its
output token limit (at least 1,024). The custom defaults are 131,072 total tokens and
4,096 output tokens; set both to the actual limits of the model you select.

## Authentication

The node has no `apikey`, `region` or `base_url` field and holds no key. Its service
declares a `dashscope` credential, so the key is the one held by an **Agent Connections**
connection of the Alibaba DashScope type: add one in Settings → Agent Connections with
your DashScope API key and the URL of the region that issued it, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings).

**The connection's URL picks the region.** Enter the region's host, without the
`/compatible-mode/v1` path (the type adds it):

| Region          | Connection URL                        |
|-----------------|---------------------------------------|
| US (Virginia)   | `https://dashscope-us.aliyuncs.com`   |
| Singapore       | `https://dashscope-intl.aliyuncs.com` |
| China (Beijing) | `https://dashscope.aliyuncs.com`      |

DashScope API keys are region-specific, so the key and the URL in one connection must
come from the same region. Another DashScope host that serves `/compatible-mode/v1`
(another Alibaba Cloud region, for instance) is reached the same way, with its host as the
connection's URL.

The node fetches its key when the pipeline starts. A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one").

## Notes

### Error handling

Provider exceptions are mapped to friendly messages instead of raw stack traces:

- Authentication failures surface as "Invalid DashScope API key."
- Every other DashScope API error surfaces as "An error occurred with the DashScope API."
  This includes rate-limit and connection errors: the OpenAI SDK's `RateLimitError` and
  `APIConnectionError` are subclasses of `APIError`, which the node checks first, so
  their dedicated messages ("Rate limit exceeded. Please try again later." and "Failed
  to connect to the DashScope API.") are never reached.

For the same reason no DashScope API error is retried by the shared chat base. The
provider's raw message is still reported as a warning before it is mapped.

---

## Upstream docs

- [DashScope API reference](https://help.aliyun.com/zh/dashscope/)
- [Alibaba Cloud Model Studio models](https://www.alibabacloud.com/help/en/model-studio/models)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>Qwen AI model selection<br/>One of: `qwen-2.5-72b-instruct`, `qwen-2.5-coder-32b-instruct`, `qwen3.8-max-prime`, `qwen4-35b-a3b`, `qwen4-max`, `qwen3.8-max-0902`, `qwen3.8-flash`, `qwen3.8-27b`, `qwen3.8-2.4t-a95b`, `qwen3.8-max`, `qwen3.7-flash`, `qwen3.7-plus`, `qwen3.7-max`, `qwen3.6-27b`, `qwen3.6-flash`, `qwen3.6-35b-a3b`, `qwen3.6-max-preview`, `qwen3.6-plus`, `qwen3.5-122b-a10b`, `qwen3.5-27b`, `qwen3.5-35b-a3b`, `qwen3.5-397b-a17b`, `qwen3-coder-next`, `qwen3-max`, `qwen3-next-80b-a3b-instruct`, `qwen3-next-80b-a3b-thinking`, `qwen3-coder-30b-a3b-instruct`, `qwen3-30b-a3b-instruct-2507`, `qwen3-30b-a3b-thinking-2507`, `qwen-plus-2025-07-28`, `qwen-flash`, `qwen3-coder-flash`, `qwen3-coder-plus`, `qwen3-235b-a22b-thinking-2507`, `qwen3-235b-a22b`, `qwen3-30b-a3b`, `qwen3-32b`, `qwen3-14b`, `qwen3-8b`, `qwen-max`, `qwen-plus`, `qwen-turbo`, `custom` | `"qwen3.7-plus"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Total context length of the model in tokens | `131072` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. | `4096` |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_qwen)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
