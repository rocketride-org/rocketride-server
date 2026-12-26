# llm_ollama

A RocketRide LLM node that routes pipeline traffic through a locally-hosted Ollama server.

## What it does

Provides text generation against an Ollama server running on your own hardware. The node acts as an `llm` connection for agents and other nodes, and can also be driven directly through its `questions` and `answers` lanes. Because inference stays on-premise and requires no external API key, it fits privacy-sensitive or air-gapped deployments. Internally, it uses **langchain-openai** (`ChatOpenAI`) against Ollama's OpenAI-compatible `/v1` endpoint.

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector to set the Ollama model id and context
limit. The default is **Qwen3.8-27B** (`qwen3.8:latest`), a mid-sized model (about 19 GB) that thinks
before it answers. Listed models pin no output
limit, so the node's default of 4,096 output tokens applies. Select **Custom model** to
supply another Ollama tag, a context token count, and an output limit; its initial
context value is 16,385 tokens, and an empty output limit keeps the 4,096 default.

The model settings (the selector, a custom model id and its token limits), the temperature and the reasoning effort are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection's server address and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call, though it may set the temperature and the reasoning effort. Each model a call names must be one the node's connection allows (see [Authentication](#authentication)).

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Qwen4-35B-A3B | `qwen4:latest` | 1,000,000 | — |
| Qwen3.8-27B **(default)** | `qwen3.8:latest` | 256,000 | — |
| Gemma 4 12B | `gemma4:12b` | 256,000 | — |
| Gemma 4 31B | `gemma4:31b` | 256,000 | — |
| Gemma 4 26B A4B | `gemma4:26b` | 256,000 | — |
| Gemma 4 E4B | `gemma4:e4b` | 128,000 | — |
| Gemma 4 E2B | `gemma4:e2b` | 128,000 | — |
| Qwen 3 Latest | `qwen3:latest` | 40,000 | — |
| Llama 4 Scout | `llama4:latest` | 10,000,000 | — |
| DeepSeek R1 1.5B | `deepseek-r1:1.5b` | 128,000 | — |
| DeepSeek R1 7B | `deepseek-r1:7b` | 128,000 | — |
| DeepSeek R1 14B | `deepseek-r1:14b` | 128,000 | — |
| DeepSeek R1 32B | `deepseek-r1:32b` | 128,000 | — |
| DeepSeek R1 671B | `deepseek-r1:671b` | 160,000 | — |
| Phi 4 14B | `phi4` | 16,000 | — |
| Llama 3.3 70B | `llama3.3:latest` | 128,000 | — |
| Llama 3.2 3B | `llama3.2` | 128,000 | — |
| Llama 3.2 1B | `llama3.2:1b` | 128,000 | — |
| Qwen 2.5 7B | `qwen2.5` | 32,000 | — |
| Qwen 2.5 0.5B | `qwen2.5:0.5b` | 32,000 | — |
| Qwen 2.5 1.5B | `qwen2.5:1.5b` | 32,000 | — |
| Qwen 2.5 3B | `qwen2.5:3b` | 32,000 | — |
| Qwen 2.5 14B | `qwen2.5:14b` | 32,000 | — |
| Qwen 2.5 32B | `qwen2.5:32b` | 32,000 | — |
| Qwen 2.5 72B | `qwen2.5:72b` | 32,000 | — |
| Llama 3.1 8B | `llama3.1:8b` | 128,000 | — |
| Llama 3.1 70B | `llama3.1:70b` | 128,000 | — |
| Llama 3.1 405B | `llama3.1:405b` | 128,000 | — |
| Mistral 7B | `mistral` | 32,000 | — |
| Custom model | _(user-specified)_ | editable | editable |

Deprecated models: every Llama, DeepSeek R1, Phi 4, Mistral 7B, Qwen 2.5 and Qwen 3 entry. Newer open models of the
same size have replaced them. The settings form does not offer them for a new choice. A pipeline that already uses
one keeps it, and the form shows it marked deprecated. Move such pipelines to a current model, for example
`qwen3.8:latest` in place of `llama3.3:latest` or `qwen3:latest`, or `gemma4:12b` in place of `phi4` or
`llama3.1:8b`.

### Temperature and reasoning effort

Temperature is unset by default, and the node chooses it by model: `0` for standard models and `1.0` for reasoning models, detected by a stamped reasoning capability or a model name containing `gpt-oss`, `deepseek-r1`, `qwen3`, `qwen4`, `qwq`, `magistral`, or `-thinking`. Reasoning models also send `reasoning_effort` `low` unless you set `low`, `medium`, or `high` yourself; non-reasoning models send none unless one is set. An explicit temperature always wins.

## Authentication

The node's configuration holds no server address. It reaches the Ollama server its **Ollama** connection names (Settings > Agent Connections > Add connection > Ollama, then name it in the node's settings, for yourself, your team or the workspace). The node names its connection in its config (`"connection": "<name>"`), and a run finds that name as the person's own connection, else their home team's, else the workspace's, so on a pipeline many people call, each caller's requests go to the server their own connection names. A run whose name finds no Ollama connection does not start.

The connection holds one field, `serverbase` (**LLM URL**): the server's address, `http://localhost:11434/v1` for a new connection. If it does not end in `/v1`, the node appends it, so both `http://localhost:11434` and `http://localhost:11434/v1` work. The connection also says which models it allows: a call whose model it does not allow is refused before anything is sent. The Ollama Vision node takes the same connection type.

The OpenAI client requires a non-empty API key, so the node sends the placeholder `dummy-key`, which Ollama ignores. The connection holds no key and the node signs in to no server: a connection whose LLM URL is empty, or holds a user name or password, is refused when the node starts, naming the field. For a server that needs a key, use the OpenAI-Compatible API node with its connection.

A pipeline saved before the address moved to the connection still holds `serverbase` in the node's config; it is refused as an unknown setting. Remove it, and put the address on the node's Ollama connection.

## Upstream docs

- [Ollama documentation](https://docs.ollama.com/)
- [Ollama model library](https://ollama.com/library)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>LLM model<br/>One of: `qwen4:latest`, `qwen3.8:latest`, `gemma4:12b`, `gemma4:31b`, `gemma4:26b`, `gemma4:e4b`, `gemma4:e2b`, `qwen3:latest`, `llama4:latest`, `deepseek-r1:1.5b`, `deepseek-r1:7b`, `deepseek-r1:14b`, `deepseek-r1:32b`, `deepseek-r1:671b`, `phi4`, `llama3.3:latest`, `llama3.2`, `llama3.2:1b`, `qwen2.5`, `qwen2.5:0.5b`, `qwen2.5:1.5b`, `qwen2.5:3b`, `qwen2.5:14b`, `qwen2.5:32b`, `qwen2.5:72b`, `llama3.1:8b`, `llama3.1:70b`, `llama3.1:405b`, `mistral`, `custom` | `"qwen3.8:latest"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Total Tokens | `16385` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. |  |
| `temperature` | `number` | **Temperature**<br/>Sampling temperature. Left unset by default so ollama.py can choose: 0 for standard models, and 1.0 for reasoning models (gpt-oss, deepseek-r1, qwen3, qwq, ...) so they emit a final answer instead of looping on empty output. Set an explicit value here to override the auto behavior. |  |
| `reasoning_effort` | `string` | **Reasoning Effort**<br/>Optional reasoning budget for reasoning models: low, medium, or high. Leave unset to let reasoning models auto-use 'low'; a value set here always wins. Ignored by non-reasoning models. |  |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_ollama)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
