# llm_minimax

A RocketRide LLM node that connects MiniMax models to a pipeline through the MiniMax API.

## What it does

Provides MiniMax chat models as an `llm` invoke connection for agents and other nodes that need an LLM, and can also be used directly via lanes.

The MiniMax API is OpenAI-compatible, so the node uses **langchain-openai** (`ChatOpenAI`) aimed at the MiniMax API (`/v1`) with the key of the node's MiniMax connection (see Authentication), with `temperature: 0` (none for the models whose temperature MiniMax fixes, whose entries in `services.json` pin `fixedTemperature`: MiniMax-M4, MiniMax-M4-Highspeed, MiniMax-M3.1-Flash, MiniMax-M3 and DeepSeek-Flash) and the selected model's output-token limit as `max_tokens`. When the node configuration is saved, the node checks it against its schema; it no longer test-calls MiniMax: a connection's key is tested in Agent Connections.

MiniMax M2-series models return chain-of-thought wrapped in `<think>...</think>` inside the `content` field; the node strips that block so downstream pipeline nodes only see the final answer.

The node reaches only the MiniMax API. To run a MiniMax model on a server of your own (vLLM, SGLang, MLX, Ollama or any other OpenAI-compatible server), use the OpenAI-compatible node (`llm_openai_api`) with an OpenAI-compatible connection.

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector to set the model id and token limits. The
default is **MiniMax-M4** (`MiniMax-M4`). Every model is served by the MiniMax API in the
region of the node's connection; **Custom model** exposes the model id, context budget
and output limit for a model the list does not include.

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| MiniMax-M4 **(default)** | `MiniMax-M4` | 1,000,000 | 256,000 |
| MiniMax-M4-Highspeed | `MiniMax-M4-Highspeed` | 1,000,000 | 256,000 |
| MiniMax-M3.1-Flash | `MiniMax-M3.1-Flash` | 1,000,000 | 512,000 |
| DeepSeek-V4.1-Flash | `DeepSeek-Flash` | 1,000,000 | 384,000 |
| MiniMax-M3 | `MiniMax-M3` | 1,000,000 | 131,072 |
| MiniMax-M2.7 | `MiniMax-M2.7` | 204,800 | 65,536 |
| MiniMax-M2.7-highspeed | `MiniMax-M2.7-highspeed` | 204,800 | 65,536 |
| MiniMax-M2.5 | `MiniMax-M2.5` | 204,800 | 65,536 |
| MiniMax-M2.5-highspeed | `MiniMax-M2.5-highspeed` | 204,800 | 65,536 |
| MiniMax-M2.1 | `MiniMax-M2.1` | 204,800 | 65,536 |
| MiniMax-M2.1-highspeed | `MiniMax-M2.1-highspeed` | 204,800 | 65,536 |
| MiniMax-M2 | `MiniMax-M2` | 204,800 | 65,536 |
| Custom model | _(user-specified)_ | editable | editable |

The Highspeed variants are MiniMax's faster tier of the same generation. MiniMax-M4,
MiniMax-M3.1-Flash and MiniMax-M3 are multimodal at the API level, though this node
exposes only text. DeepSeek-Flash is a third-party model (DeepSeek V4.1 Flash) that the
MiniMax API serves. The custom defaults are 200,000 total tokens and 65,536 output
tokens. The reasoning models' API separates `message.content` from
`message.reasoning_content`, and thinking counts against the output limit, so allow a
generous output budget even for short prompts.

Deprecated models: `MiniMax-M3`, `MiniMax-M2.7`, `MiniMax-M2.7-highspeed`, `MiniMax-M2.5`, `MiniMax-M2.5-highspeed`,
`MiniMax-M2.1`, `MiniMax-M2.1-highspeed` and `MiniMax-M2`. The settings form does not offer them for a new choice. A
pipeline that already uses one keeps it, and the form shows it marked deprecated. Move such pipelines to a current
model, for example `MiniMax-M4` in place of `MiniMax-M3` or `MiniMax-M2.7`, or `MiniMax-M4-Highspeed` in place of
`MiniMax-M2.7-highspeed`.

## Authentication

The node has no `apikey` or server URL field and holds no key. Its service declares a
`minimax` credential, so the key is the one held by an **Agent Connections** connection
of the MiniMax type: add one in Settings → Agent Connections with your MiniMax API key
and the region that issued it, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings).

**The connection's region picks the host.** The type adds the `/v1` path:

| Region           | Host                       |
|------------------|----------------------------|
| International    | `https://api.minimax.io`   |
| China (mainland) | `https://api.minimaxi.com` |

The node fetches its key when the pipeline starts. A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the
node ("has no connection yet: pick one in its settings, or add one").

Rate-limit and connection errors are retried first; the error is shown once
the retries are spent.

## Upstream docs

- [MiniMax platform documentation](https://platform.minimaxi.com/document/)
- [MiniMax API reference (OpenAI-compatible)](https://www.minimax.io/platform/document/ChatCompletion)
- [MiniMax local deployment guide](https://platform.minimax.io/docs/guides/local-deploy)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>MiniMax LLM model<br/>One of: `MiniMax-M4`, `MiniMax-M4-Highspeed`, `MiniMax-M3.1-Flash`, `DeepSeek-Flash`, `MiniMax-M3`, `MiniMax-M2.7`, `MiniMax-M2.7-highspeed`, `MiniMax-M2.5`, `MiniMax-M2.5-highspeed`, `MiniMax-M2.1`, `MiniMax-M2.1-highspeed`, `MiniMax-M2`, `custom` | `"MiniMax-M4"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Total Tokens | `200000` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. | `65536` |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_minimax)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
