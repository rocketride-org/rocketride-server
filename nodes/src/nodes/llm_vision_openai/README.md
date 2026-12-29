# llm_vision_openai

A RocketRide filter node that sends images to OpenAI's vision-capable models and returns the text analysis.

## What it does

Accepts single image frames or streams of image documents and calls OpenAI's Chat Completions API with each image encoded as a base64 data URL (with `detail: "auto"`), returning the model's text response. Supports the GPT-6 family (Astra, Sol, Terra and Luna) and the older GPT-4.1 and GPT-4o families for use cases including image analysis, OCR, visual understanding, and scene description.

Uses the official **`openai` Python SDK** (`>=2.38.0`). The **Prompt** field defaults to `"Describe this image in detail."`.

Each API call runs in a daemon thread with a **30-second hard timeout** and is retried **once** on retryable errors (rate limits, connection errors, timeouts, 5xx responses). The request itself carries the same 30-second timeout, and an attempt that times out has its HTTP client closed, so its request ends instead of running on. When the pipeline ends, the clients of any attempts still out are closed and their threads waited for (up to 5 s). Rate-limit retries honor the `retry-after` response header (default 60 s); other retries use exponential backoff starting at 1 s. A fresh HTTP client is created per attempt (each with its own connection pool) to avoid exhausting the connection pool from a prior timed-out attempt. API errors are translated to user-friendly messages covering authentication failure, rate limits, quota or billing issues, invalid input, model not found, timeout, and server unavailability.

When both lanes carry the same frame, the node makes only **one** API call per frame: the first lane to process the frame caches the answer, and the second lane reuses it. The cache is cleared at the start of each new frame.

## Lanes

| Lane in     | Lane out    | Description                                                                      |
| ----------- | ----------- | -------------------------------------------------------------------------------- |
| `image`     | `text`      | Analyze a single image frame and emit the model's text response                  |
| `documents` | `documents` | Analyze image documents and emit text analysis with original metadata preserved  |

## Configuration

Choose a model from the **Model** selector, then choose a connection (see Authentication)
and set the prompts for the analysis task. Each listed model pins its model id and context limit. The default is
**GPT-6.1 Terra** (`gpt-6.1-terra`), OpenAI's fast model for visual reasoning.

The model settings (the selector, a custom model id and its token limits), the system prompt and the prompt are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which keeps its one connection and sends each request on the call's model. The call's output limit is sent to the provider as the request's output cap. A caller may choose the model, its limits and the system prompt; an LLM may set only the prompt, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| GPT-6.3 Astra | `gpt-6.3-astra` | 1,050,000 | 128,000 |
| GPT-6.2 Sol | `gpt-6.2-sol` | 1,050,000 | 128,000 |
| GPT-6.1 Terra **(default)** | `gpt-6.1-terra` | 1,050,000 | 128,000 |
| GPT-6 Luna | `gpt-6-luna` | 1,050,000 | 128,000 |
| GPT-4.1 | `gpt-4.1` | 1,047,576 | — |
| GPT-4.1 mini | `gpt-4.1-mini` | 1,047,576 | — |
| GPT-4.1 nano | `gpt-4.1-nano` | 1,047,576 | — |
| GPT-4o mini | `gpt-4o-mini` | 128,000 | — |
| GPT-4o | `gpt-4o` | 128,000 | — |
| Custom model | _(user-specified)_ | editable | editable |

Deprecated models: `gpt-4.1`, `gpt-4.1-mini`, `gpt-4.1-nano`, `gpt-4o` and `gpt-4o-mini`. The
settings form does not offer them for a new choice. A pipeline that already uses one keeps
it, and the form shows it marked deprecated. Move such pipelines to a current model, for
example `gpt-6.1-terra` in place of `gpt-4.1` and `gpt-6-luna` in place of `gpt-4o-mini`. The GPT-6 models reason, and their thinking
counts against the output cap, so each pins its whole output window (128,000 tokens): OpenAI
asks for at least 25,000 tokens of room for reasoning and the answer.

### Custom model

Select **Custom model** to enter an OpenAI model id exactly as OpenAI names it, its
total context length in tokens (default 1,047,576), and optionally its output token
limit (at least 1,024). Choose a model that accepts image input. The output limit is
sent to OpenAI as each request's output cap; the node lowers it to the context
limit, requires at least 1,024, and reports it to nodes that ask for the model's
output length.

When the output limit is empty (a retired GPT-4 model, or a Custom model left empty), each request carries
an output cap of 4,096 tokens and a longer reply stops there; choose **Custom model**
and set a higher output limit when you expect long answers. The output cap and the
input (the image and the prompt) share the context window: keep the output limit
below the context length, leaving room for the input, or the provider refuses the
request. A reasoning model counts its thinking against the same cap, so even a short
answer can come back cut off or empty: for a reasoning model, set the output limit
well above the reply you expect.

### Documents and images

On the `documents` lane, each incoming `Image` document is replaced by a `Text`
document containing the model's answer, with the original frame, timestamp, and chunk
metadata carried over. Other document types and images with empty content are skipped
with a warning. Image document content is expected to be base64-encoded PNG, and the
original image documents do not flow downstream.

If inference fails for a document after retries, the node logs a warning and continues
with the next document. On the `image` lane, a failure logs a warning and emits nothing
for that frame. Empty image frames are also skipped with a warning.

### System prompt and Prompt

Use **System prompt** to define the model's role; when it is set, the node sends it as
the system message. Use **Prompt** to describe the task for each image; it defaults to
`Describe this image in detail.`

## Authentication

The node's configuration has no `apikey` field. Its service declares an `openai`
credential, so the key is the one held by an **Agent Connections** connection of the
OpenAI type: add one in Settings → Agent Connections with your OpenAI API key, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node fetches the
key from its connection when the pipeline starts and keeps it in memory for the run.
A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one").

## Upstream docs

- [OpenAI Vision documentation](https://platform.openai.com/docs/guides/vision)
- [OpenAI API keys](https://platform.openai.com/api-keys)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>Select the OpenAI vision model to use<br/>One of: `gpt-5.2`, `gpt-5.4`, `gpt-5.4-mini`, `gpt-5.4-nano`, `gpt-5.5`, `gpt-5.6-luna`, `gpt-5.6-sol`, `gpt-5.6-terra`, `gpt-6-astra`, `gpt-6-astra-healthcare`, `gpt-6-luna-healthcare`, `gpt-6-sol`, `gpt-6.1-sol`, `gpt-6.1-sol-healthcare`, `gpt-6.1-terra-healthcare`, `gpt-6.2-astra`, `gpt-6.2-astra-healthcare`, `gpt-6.2-sol-healthcare`, `gpt-6.3-astra-healthcare`, `gpt-6.3-astra`, `gpt-6.2-sol`, `gpt-6.1-terra`, `gpt-6-luna`, `gpt-4.1`, `gpt-4.1-mini`, `gpt-4.1-nano`, `gpt-4o-mini`, `gpt-4o`, `custom` | `"gpt-6.1-terra"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Total context length of the model in tokens | `1047576` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. |  |
| `systemPrompt` | `string` | **System prompt**<br/>Instructions that frame how the model describes images. | `""` |
| `prompt` | `string` | **Prompt**<br/>The question asked about every image. | `"Describe this image in detail."` |

## Dependencies

- `openai` `>=2.38.0`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_vision_openai)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
