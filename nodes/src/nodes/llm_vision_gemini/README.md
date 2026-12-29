# llm_vision_gemini

A RocketRide filter node that sends images to Google Gemini vision-capable models and emits the model's text analysis.

## What it does

Sends images to Google Gemini vision models and returns text analysis: image description, OCR, visual understanding, and scene description. Accepts either a single streamed image (via the `image` lane) or a stream of image documents such as frames from a frame grabber (via the `documents` lane). Metadata such as frame number and timestamp is preserved on the `documents` output.

Uses the **google-genai** SDK (`>=2`). Each inference call runs in its own client and worker thread with a **30-second hard timeout**, plus one automatic retry with exponential backoff for transient errors (timeouts, connection failures, 5xx responses). The **Prompt** field defaults to `Describe this image in detail.`

Most models support a 1 million token context window, making this node well-suited for high-volume frame analysis pipelines where many images are processed in sequence. The exception is Gemini 3.1 Flash Image Preview, which has a 131,072-token limit.

When both lanes are connected for the same frame, the node calls Gemini once and reuses the cached answer for the second lane, so you are not billed twice per image.

## Lanes

| Lane in     | Lane out    | Description                                                                      |
| ----------- | ----------- | -------------------------------------------------------------------------------- |
| `image`     | `text`      | Analyze a single streamed image, receive the model's text response               |
| `documents` | `documents` | Analyze image documents, return text analysis with original metadata preserved   |

## Configuration

Choose a vision model from the **Model** selector, choose a connection (see Authentication),
and set the prompts for the analysis task. Each listed model pins its model id and context limit. The
default is **Gemini Helium** (`models/gemini-helium`).

The model settings (the selector, a custom model id and its token limits), the system prompt and the prompt are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which keeps one connection and sends each request on the call's model. The call's output limit is sent to the provider as the request's output cap. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Gemini Helium **(default)** | `models/gemini-helium` | 1,048,576 | 65,536 |
| Gemini Neon | `models/gemini-4-neon` | 1,048,576 | 65,536 |
| Gemini Hydrogen | `models/gemini-4-hydrogen` | 1,048,576 | 65,536 |
| Gemini Carbon | `models/gemini-4-carbon` | 1,048,576 | 65,536 |
| Gemini 3.8 Flash | `models/gemini-3.8-flash` | 1,048,576 | 65,536 |
| Gemini 3.6 Flash | `models/gemini-3.6-flash` | 1,048,576 | 65,536 |
| Gemini 3.5 Flash-Lite | `models/gemini-3.5-flash-lite` | 1,048,576 | 65,536 |
| Gemini 2.5 Flash-Lite | `models/gemini-2.5-flash-lite` | 1,048,576 | 65,536 |
| Gemini 3.1 Flash-Lite | `models/gemini-3.1-flash-lite` | 1,048,576 | 65,536 |
| Gemini 3.1 Flash Image Preview | `models/gemini-3.1-flash-image-preview` | 131,072 | — |
| Gemini 3.1 Pro | `models/gemini-3.1-pro-preview` | 1,048,576 | 65,536 |
| Gemini 2.5 Pro | `models/gemini-2.5-pro` | 1,048,576 | — |
| Gemini 2.5 Flash | `models/gemini-2.5-flash` | 1,048,576 | — |
| Custom model | _(user-specified)_ | editable | editable |

Deprecated models: `models/gemini-3.1-flash-lite`, `models/gemini-3.1-flash-image-preview`,
`models/gemini-3.1-pro-preview`, `models/gemini-2.5-pro` and `models/gemini-2.5-flash`.
The settings form does not offer them for a new choice. A pipeline that already uses one
keeps it, and the form shows it marked deprecated. Move such pipelines to a current
model, for example `models/gemini-3.8-flash` in place of `models/gemini-2.5-flash`,
`models/gemini-helium` or `models/gemini-4-neon` in place of `models/gemini-2.5-pro` and
`models/gemini-3.1-pro-preview`, or `models/gemini-3.5-flash-lite` in place of
`models/gemini-3.1-flash-lite`.

Every current model pins its whole output window (65,536 tokens): Gemini counts a
model's thinking against the output cap, and the Gemini 3 and 4 models think before
they answer.

#### Choosing a model

- **Gemini Helium**: Google's general-purpose model; fast, with strong reasoning
- **Gemini Neon / Gemini Carbon**: deepest reasoning, at a higher price and latency
- **Flash**: balanced speed and quality
- **Flash-Lite**: fastest and cheapest; good for high-throughput frame pipelines where speed matters more than detail

### Custom model

Select **Custom model** to enter a Gemini model id such as `models/gemini-3.6-flash`, its
total context length in tokens (default 1,048,576), and optionally its output token
limit (at least 1,024). Choose a model that accepts image input. The output limit is
sent to Gemini as each request's output cap; the node lowers it to the context
limit, requires at least 1,024, and reports it to nodes that ask for the model's
output length.

When the output limit is empty (a retired model, or a Custom model left empty), each request carries
an output cap of 4,096 tokens and a longer reply stops there; choose **Custom model**
and set a higher output limit when you expect long answers. The output cap and the
input (the image and the prompt) share the context window: keep the output limit
below the context length, leaving room for the input, or the provider refuses the
request. A reasoning model counts its thinking against the same cap, so even a short
answer can come back cut off or empty: for a reasoning model, set the output limit
well above the reply you expect.

### Documents and images

On the `documents` lane, each incoming `Image` document is replaced by a `Text`
document containing the model's answer, carrying the original metadata. The document
content is treated as base64-encoded PNG data. The original `Image` documents do not
flow downstream. Documents with a type other than `Image`, or with empty content, are
skipped with a warning. On the `image` lane, empty frames are also skipped with a
warning.

If inference fails for a document, the node logs a warning and continues with the next
one: a single bad frame does not stop the pipeline.

### System prompt and Prompt

Use **System prompt** to define the model's role; when it is set, the node sends that
value as Gemini's `system_instruction` on every request. Use **Prompt** for the task
to perform on each image. The **Prompt** field defaults to
`Describe this image in detail.`

## Authentication

The node has no `apikey` field and holds no key. Its service declares a `google`
credential in its **API key** credential mode, so the key is the Gemini API key held by
an **Agent Connections** connection of the **Google** type in that mode: add one in
Settings → Agent Connections, choose **API key** as its credential and enter your Gemini
API key from Google AI Studio (get one at [aistudio.google.com/apikey](https://aistudio.google.com/apikey)), then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes its default name, `Google API key` (the type's standard name then the title of the one mode this node takes), when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node fetches its
key when the pipeline starts. The node takes only the API key mode: a Google connection
in another mode (signed in as a user, or a service account) is refused when the pipeline
starts. A pipeline
started while the node names no connection is refused with `TASK_AUTH_REQUIRED`
naming the node ("has no connection yet: pick one in its settings, or add one").

When the configuration is saved, it is checked against the node's schema. It no longer
sends a probe request to Gemini: a connection's key is tested in Agent Connections.

## Notes

### Error handling

API errors are mapped to user-friendly messages: authentication failures, rate limits, billing and quota issues, safety-filter blocks, model unavailability, timeouts, and 5xx service errors each produce a clear explanation instead of a raw stack trace.

Retry behavior: one retry for transient errors (timeout, connection, `500`/`502`/`503`/`504`, service unavailable) with exponential backoff starting at 1 second. Repeated timeouts are not retried beyond the second attempt, so a hung request costs at most two 30-second waits before the error is surfaced.

## Upstream docs

- [Gemini API documentation](https://ai.google.dev/gemini-api/docs)
- [Gemini model overview](https://ai.google.dev/gemini-api/docs/models)
- [Google AI Studio](https://aistudio.google.com/)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>Select the Gemini vision model to use<br/>One of: `models/gemini-2.5-flash-image`, `models/gemini-3-flash-preview`, `models/gemini-3-pro-image`, `models/gemini-3-pro-image-preview`, `models/gemini-3.1-flash-image`, `models/gemini-3.1-flash-lite-image`, `models/gemini-3.1-flash-lite-preview`, `models/gemini-3.1-pro-preview-customtools`, `models/gemini-3.5-flash`, `models/gemini-3.7-flash`, `models/gemini-4-argon`, `models/gemini-4-helium`, `models/gemini-flash-latest`, `models/gemini-flash-lite-latest`, `models/gemini-nano-banana-2.1`, `models/gemini-nano-banana-3`, `models/gemini-pro-latest`, `models/gemini-helium`, `models/gemini-4-neon`, `models/gemini-4-hydrogen`, `models/gemini-4-carbon`, `models/gemini-3.8-flash`, `models/gemini-3.6-flash`, `models/gemini-3.5-flash-lite`, `models/gemini-2.5-flash-lite`, `models/gemini-3.1-flash-lite`, `models/gemini-3.1-flash-image-preview`, `models/gemini-3.1-pro-preview`, `models/gemini-2.5-pro`, `models/gemini-2.5-flash`, `custom` | `"models/gemini-helium"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Total context length of the model in tokens | `1048576` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. |  |
| `systemPrompt` | `string` | **System prompt**<br/>Instructions that frame how the model describes images. | `""` |
| `prompt` | `string` | **Prompt**<br/>The question asked about every image. | `"Describe this image in detail."` |

## Dependencies

- `google-genai` `>=2,<3`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_vision_gemini)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
