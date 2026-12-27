# llm_vision_ollama

A RocketRide image node that sends images to locally-hosted Ollama vision models and returns text analysis.

## What it does

Connects to open-source multimodal models (Llama 3.2 Vision, LLaVA, Moondream, MiniCPM-V, Qwen 2.5 VL, or any custom model) served by a local Ollama instance. No API key is required: models run entirely on your own hardware, making the node suitable for privacy-sensitive workloads. It accepts either a single image or a stream of image documents (e.g. from a frame grabber); metadata such as frame number and timestamp is preserved on the `documents` output.

Uses **langchain-openai** (`ChatOpenAI`) against Ollama's OpenAI-compatible `/v1` endpoint, at the server address of the node's Ollama connection (see [Authentication](#authentication)). The address is normalized to end with `/v1` automatically, and a placeholder API key (`"ollama"`) is sent because Ollama ignores it. Requests run with `temperature: 0`.

The node waits at most 30 seconds for each inference attempt; a timed-out or retryable failure is tried once more after a one-second pause. The 30-second limit ends the wait, not the attempt: the request keeps running in the background, and inside each attempt the OpenAI client library retries a timed-out, refused, rate-limited or server-error request up to twice more, so one attempt can send up to three requests and run well past 30 seconds. Every attempt shares the node's one HTTP client, closed when the pipeline ends. It allows 5 seconds to connect and 30 seconds for each read or write; those limits apply to each network operation, not to a whole request. The client trusts the system's certificate store, keeps no cookies, and ignores proxy settings in the server's environment. API errors are translated into actionable user-facing messages (see Troubleshooting).

## Lanes

| Lane in     | Lane out    | Description                                                                    |
| ----------- | ----------- | ------------------------------------------------------------------------------ |
| `image`     | `text`      | Analyze a single image, receive text                                           |
| `documents` | `documents` | Analyze image documents, return text analysis with original metadata preserved |

## Configuration

Choose a known Ollama model from the **Model** selector, or **Custom model** for another
multimodal model. Every model exposes the prompts; **Custom model** also
exposes the model id, context limit and output limit (4,096 by default). The default
model is **Gemma 4 12B** (`gemma4:12b`, about 8 GB). The server is the node's Ollama
connection's (see [Authentication](#authentication)).

The model settings (the selector, a custom model id and its token limits), the system prompt and the prompt are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which sends each request on the call's model with the call's output limit. A caller may choose the model and its limits; an LLM may not, through a tool call. Each model a call names must be one the node's connection allows.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Qwen4-35B-A3B | `qwen4:latest` | 1,000,000 | — |
| Qwen3.8-27B | `qwen3.8:latest` | 256,000 | — |
| MiniCPM-V 4.6 | `minicpm-v4.6` | 256,000 | — |
| Gemma 4 12B **(default)** | `gemma4:12b` | 256,000 | — |
| Gemma 4 31B | `gemma4:31b` | 256,000 | — |
| Gemma 4 26B A4B | `gemma4:26b` | 256,000 | — |
| Gemma 4 E4B | `gemma4:e4b` | 128,000 | — |
| Gemma 4 E2B | `gemma4:e2b` | 128,000 | — |
| MiniCPM-V 4.5 | `minicpm-v4.5` | 40,000 | — |
| Llama 4 Scout | `llama4:latest` | 10,000,000 | — |
| Qwen 2.5 VL 3B | `qwen2.5vl:3b` | 125,000 | — |
| Qwen 2.5 VL 7B | `qwen2.5vl:7b` | 125,000 | — |
| Llama 3.2 Vision 11B | `llama3.2-vision:11b` | 128,000 | — |
| Llama 3.2 Vision 90B | `llama3.2-vision:90b` | 128,000 | — |
| MiniCPM-V | `minicpm-v` | 32,000 | — |
| Moondream 2 | `moondream` | 2,048 | — |
| LLaVA 7B | `llava:7b` | 32,768 | — |
| LLaVA 13B | `llava:13b` | 4,096 | — |
| LLaVA 34B | `llava:34b` | 4,096 | — |
| Custom model | _(user-specified)_ | editable | editable |

The custom context default is 16,385 tokens. Qwen3.8-27B and Qwen4-35B-A3B think before they answer; the node sends
temperature 0 and a 4,096-token output limit to every model, so give a thinking model a larger output limit through
**Custom model** if its answers come back short.

Deprecated models: `minicpm-v4.5`, `llama4:latest`, `qwen2.5vl:3b`, `qwen2.5vl:7b`, `llama3.2-vision:11b`,
`llama3.2-vision:90b`, `minicpm-v`, `moondream`, `llava:7b`, `llava:13b` and `llava:34b`. Newer open models of the same
size have replaced them. The settings form does not offer them for a new choice. A pipeline that already uses one
keeps it, and the form shows it marked deprecated. Move such pipelines to a current model, for example `gemma4:12b` in
place of `llama3.2-vision:11b` or `llava:13b`, or `minicpm-v4.6` in place of `moondream` or `minicpm-v`.

### Image to text

Raw image bytes arrive in chunks over the AVI protocol, are accumulated, encoded as a
base64 data URL with the incoming MIME type, and sent to the model with the configured
**Prompt**. The model's answer is written to the `text` lane.

### Documents to documents

Each incoming `Doc` of type `Image` is analyzed individually. Its `page_content` is
expected to be base64-encoded PNG. The answer is emitted as a `Text` document that
preserves the original metadata (`chunkId`, `time_stamp`, and other fields). Non-image
documents and images with empty content are skipped with a warning; a per-document
failure is logged and skipped instead of failing the batch. The original image
documents do not flow downstream.

### System prompt and Prompt

Use **System prompt** to define the model's role and **Prompt** for the image task;
**Prompt** defaults to `Describe this image in detail.` If **Prompt** is empty, the node
uses the question text from the request; both lanes send the **Prompt** value as that
question, so when it is also empty the node uses `Describe this image.`

The selected model must already be pulled into Ollama (`ollama pull <model>`).

## Authentication

The node's configuration holds no server address. It reaches the Ollama server its **Ollama** connection names (Settings > Agent Connections > Add connection > Ollama, then name it in the node's settings, for yourself, your team or the workspace), the same connection type the Ollama node takes. The node names its connection in its config (`"connection": "<name>"`), and a run finds that name as the person's own connection, else their home team's, else the workspace's. A run whose name finds no Ollama connection does not start.

The connection holds one field, `serverbase` (**LLM URL**): the server's address, `http://localhost:11434/v1` for a new connection. It also says which models it allows: a call whose model it does not allow is refused before anything is sent. The connection holds no key: a connection whose LLM URL is empty, or holds a user name or password, is refused when the node starts, naming the field. For a server that needs a key, use the OpenAI-Compatible API node with its connection.

A pipeline saved before the address moved to the connection still holds `serverbase` in the node's config; it is refused as an unknown setting. Remove it, and put the address on the node's Ollama connection.

## Notes

### Troubleshooting

The node maps common API failures to clear messages:

| Symptom                               | Meaning / fix                                                                                     |
| ------------------------------------- | ------------------------------------------------------------------------------------------------- |
| "Cannot connect to Ollama server"     | Ollama is not running, or the connection's `serverbase` points to the wrong host/port             |
| "Model '...' is not loaded in Ollama" | Pull the model first: `ollama pull <model>`                                                       |
| "Too many requests to Ollama"         | Rate limited: wait a moment and retry                                                             |
| "Ollama returned a server error"      | Check the Ollama server logs                                                                      |
| "Vision request timed out"            | Inference exceeded the 30 s hard timeout; large models may need a warm-up run or a smaller model |
| "Image processing error"              | Use a supported image format: JPEG, PNG, GIF, WEBP                                                |

## Upstream docs

- [Ollama model library](https://ollama.com/library)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>Select the Ollama vision model to use<br/>One of: `qwen4:latest`, `qwen3.8:latest`, `minicpm-v4.6`, `gemma4:12b`, `gemma4:31b`, `gemma4:26b`, `gemma4:e4b`, `gemma4:e2b`, `minicpm-v4.5`, `llama4:latest`, `qwen2.5vl:3b`, `qwen2.5vl:7b`, `llama3.2-vision:11b`, `llama3.2-vision:90b`, `minicpm-v`, `moondream`, `llava:7b`, `llava:13b`, `llava:34b`, `custom` | `"gemma4:12b"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Total Tokens | `16385` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. |  |
| `systemPrompt` | `string` | **System prompt**<br/>Instructions that frame how the model describes images. | `""` |
| `prompt` | `string` | **Prompt**<br/>The question asked about every image. | `"Describe this image in detail."` |

## Dependencies

- `langchain-openai`
- `openai`
- `httpx`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_vision_ollama)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
