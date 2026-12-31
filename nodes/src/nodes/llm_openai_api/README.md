# llm_openai_api

A RocketRide LLM node that connects any OpenAI-compatible API endpoint to a pipeline, a server of your own included, through an OpenAI-compatible connection.

## What it does

Connects any OpenAI-compatible API endpoint to your pipeline. Use this node for
providers that implement the OpenAI API spec (Featherless, Together, Groq, Ollama,
LM Studio, and others) but do not have a dedicated RocketRide node, and for a server of
your own (a local or self-hosted Ollama, vLLM or SGLang server): it takes any
OpenAI-compatible server through an **OpenAI-compatible connection**, which names the
server's URL. It is the home of the self-hosted endpoints that the provider nodes no
longer reach. Used primarily as an
`llm` invoke connection by agents and other nodes that need an LLM, but can also be used
directly via lanes.

Built on **langchain-openai** (`ChatOpenAI`) over the official **openai** SDK. The chat
client sends `temperature: 0` for deterministic output unless the node sets another value
(see Temperature under Configuration), and `max_tokens` is set
from the shared LLM base's output-token budget (default 4096, minimum 1024). Requests go
to the URL of the node's connection (see Authentication).

When the node configuration is saved, it checks it against its schema (and a context limit
above 0); it no longer test-calls the server: a connection's key is tested in Agent
Connections.

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

The generic endpoint has no model list: set `model` to the provider's exact model id,
then set its context limit and output limit, and choose a connection (see Authentication),
which holds the server's URL and API key. Choose the Nebius preset
when using Token Factory; it offers a **Model** selector whose listed models pin the model
id and context limit.

The model, its token limits and the temperature are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call, though it may set the temperature.

The generic endpoint has no default model, and a pipeline that exposes `model` as a parameter may leave it unset: the node starts without one, and each call names its own. A call that names no model, in a pipeline that sets none, is refused before anything is sent. The connection is the caller's, so on a pipeline many people call, each caller's requests go to the server their own connection names.

### Change the model

To switch models, set `model` to the new model id
exactly as the server names it, and set `modelTotalTokens` to that model's context limit:

```json
{ "id": "llm_1", "provider": "rocketride.llm_openai_api", "config": { "connection": "OpenAI-compatible server", "model": "meta-llama/Llama-3-70b", "modelTotalTokens": 8192 } }
```

The Nebius preset (`llm_nebius`) has a **Model** selector instead: set `model` to a listed
model id, or set it to `custom` and give the id and its context limit under `custom`:

```json
{
  "id": "llm_1",
  "provider": "rocketride.llm_nebius",
  "config": {
    "connection": "Nebius",
    "model": "custom",
    "custom": { "customModel": "<model id>", "modelTotalTokens": 131072 }
  }
}
```

### Generic OpenAI-compatible endpoints

The provider's OpenAI-compatible API root is the URL of the node's connection (see
Authentication); set `model` to its exact model identifier. Use a positive `modelTotalTokens` value that matches the selected model; it starts at
32,768 tokens. Leave `modelOutputTokens` empty to keep the 4,096-token default.

### Temperature

`temperature` (0 to 2, default 0) is sent with every request.

Some models run only at their own default and reject any other value: newer Claude
models (Opus 4.7 and 4.8, and the Claude 5 models), OpenAI's reasoning models such as
`o3`, and a gateway deployment in front of one, where the node only sees the deployment
name. When the endpoint answers HTTP 400 or 422 and names `temperature`, the node sends
the same request once more without a temperature. If that request goes through, the node
writes a warning and leaves the temperature out of that model's requests for the rest of
the run, so the model runs at its own default; the first request of such a run is
therefore refused once. A call that names another model still sends that model its
temperature. If the second request is refused as well, the node keeps its value for the
next calls and reports that second refusal, which names what the endpoint still does not
accept. The other tries of the same call then leave the temperature out, unless the
endpoint named it only in a copy of the request. This retry does not send a request again
for any other refusal.

The Nebius preset does not show the field. It sends 0 and recovers the same way.

### Nebius preset

`services.nebius.json` registers **Nebius** (`rocketride.llm_nebius://`) as a branded preset of
this node. It uses the same Python implementation and reaches only Nebius Token Factory
(`https://api.tokenfactory.nebius.com/v1`), through a connection of the Nebius type. The default model is
**Nemotron-3.5-Lightning** (`nvidia/Nemotron-3_5-Lightning`), Nebius's named replacement for Llama 3.3 70B.

#### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Nemotron-3.5-Lightning **(default)** | `nvidia/Nemotron-3_5-Lightning` | 1,000,000 | 131,072 |
| DeepSeek-V4.1-Flash-1017 | `deepseek-ai/DeepSeek-V4.1-Flash-1017` | 1,048,000 | 384,000 |
| Qwen3.8-27B | `Qwen/Qwen3.8-27B` | 1,000,000 | — |
| DeepSeek-V4-Pro-0813 | `deepseek-ai/DeepSeek-V4-Pro-0813` | 1,000,000 | 384,000 |
| Qwen3-30B-A3B-Instruct-2507 | `Qwen/Qwen3-30B-A3B-Instruct-2507` | 262,000 | — |
| Llama 3.3 70B Instruct | `meta-llama/Llama-3.3-70B-Instruct` | 131,072 | — |
| DeepSeek-V3 | `deepseek-ai/DeepSeek-V3` | 131,072 | — |
| Custom model | _(user-specified)_ | editable | editable |

Nemotron-3.5-Lightning and the DeepSeek V4 models reason before they answer, and the reasoning counts against the
output limit, so each pins one: DeepSeek's declared 384,000, and 131,072 for Nemotron (Nebius states no maximum).
The other listed Nebius models pin no output limit, so the 4,096-token default applies; Qwen3.8-27B reasons too.

Deprecated models: `Qwen/Qwen3-30B-A3B-Instruct-2507`, `meta-llama/Llama-3.3-70B-Instruct` and
`deepseek-ai/DeepSeek-V3`. The settings form does not offer them for a new choice. A pipeline that already uses one
keeps it, and the form shows it marked deprecated. Move such pipelines to a current model, for example
`nvidia/Nemotron-3_5-Lightning` in place of `meta-llama/Llama-3.3-70B-Instruct` or
`Qwen/Qwen3-30B-A3B-Instruct-2507`.
Select **Custom model** to enter another Token Factory model id, its context limit
(131,072 tokens unless changed), and an output limit (4,096 tokens unless changed).

## Authentication

The node has no `apikey` or `base_url` field and holds no key. Its service declares an
`openai_compatible` credential, so the server's URL and key are the ones held by an
**Agent Connections** connection of the OpenAI-compatible server type: add one in
Settings → Agent Connections with the server's OpenAI API base as its URL (for example
`https://api.featherless.ai/v1`, or `http://localhost:11434/v1` for a local Ollama) and
the key the server expects, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node fetches its key when the pipeline starts. A server that takes no key
needs none in the connection. A server behind a private CA, or with a self-signed
certificate, takes that CA's PEM certificate in the connection's **CA certificate**: it is
trusted beside the usual roots and the server's outbound CA, never instead of them.

The Nebius preset declares a `nebius` credential instead: its connection holds only the
Token Factory API key, and the type fixes the URL to Nebius's own API.

A pipeline started while the node names no connection is refused with
`TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one").

## Notes

### Error handling and retries

Provider errors are mapped to friendly messages and classified for retry:

| Provider exception    | Retried | Surfaced as                                     |
|-----------------------|---------|-------------------------------------------------|
| `AuthenticationError` | no      | `Invalid API key.`                              |
| Any other `APIError`  | no      | `An error occurred with the API.`               |

`RateLimitError` and `APIConnectionError` are subclasses of `APIError` in the openai
SDK, and the node checks `APIError` first, so rate-limit and connection errors are not
retried and surface as `An error occurred with the API.` Anything else falls through to
the shared LLM base's default retry and mapping logic.

### Testing

`services.json` includes a `test` block that runs model `mock-model` on a test connection
(a dummy URL and key) with a mocked `langchain_openai`, so no real API key is required.
`RR_MOCK` must point to `nodes/test/mocks`.

`nodes/test/llm_openai_api/test_openai_api_temperature.py` runs the real driver and the
real `langchain-openai` client, on a connection whose URL is a local HTTP server
that refuses a temperature the way OpenAI, Anthropic and LiteLLM do, and checks the
request bodies. It needs no key.

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### OpenAI-Compatible API (`services.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string` | **Model**<br/>Model name (e.g. zai-org/GLM-5, meta-llama/Llama-3-70b) |  |
| `modelTotalTokens` | `number` | **Tokens**<br/>Total Tokens | `32768` |
| `modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. |  |
| `temperature` | `number` | **Temperature**<br/>Sampling temperature: 0 is generally more deterministic, higher values increase variety. Some models run only at their own default and reject any other value (newer Claude models, OpenAI's reasoning models, and gateways in front of them). The node then sends the request again without a temperature and, if that goes through, warns and leaves it out of that model's requests for the rest of the run. | `0` |

### Nebius (`services.nebius.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>Nebius Token Factory model<br/>One of: `nvidia/Nemotron-3_5-Lightning`, `deepseek-ai/DeepSeek-V4.1-Flash-1017`, `Qwen/Qwen3.8-27B`, `deepseek-ai/DeepSeek-V4-Pro-0813`, `Qwen/Qwen3-30B-A3B-Instruct-2507`, `meta-llama/Llama-3.3-70B-Instruct`, `deepseek-ai/DeepSeek-V3`, `custom` | `"nvidia/Nemotron-3_5-Lightning"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Total Tokens | `131072` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. |  |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_openai_api)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
