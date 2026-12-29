# llm_kimi

A RocketRide LLM node that connects Moonshot AI's Kimi models to a pipeline through the OpenAI-compatible Moonshot API.

## What it does

Provides chat completion using Kimi and Moonshot models as an `llm`-class invoke filter. It can be wired directly via lanes or consumed by any agent or node that needs an LLM backend.

Built on **langchain-openai** (`ChatOpenAI`) aimed at the Moonshot AI API (`/v1`) with the key of the node's Moonshot AI connection; the connection names the region (see Authentication). The **openai** SDK streams the reasoning models. The request's `max_tokens` is set from the selected model's output token limit.

Temperature is set automatically per model: Moonshot fixes the temperature of the Kimi K3 and K2 models and refuses any other value, so their requests carry none (their entries in `services.json` pin `fixedTemperature`), while the classic Moonshot v1 models run at temperature `0` for deterministic pipeline output. A Custom model is sent temperature `0`.

When the node configuration is saved, the node checks it against its schema; it no longer test-calls Moonshot AI: a connection's key is tested in Agent Connections.

The node reaches only the Moonshot AI API. To run a Kimi model on a server of your own (vLLM, SGLang or any other OpenAI-compatible server), use the OpenAI-compatible node (`llm_openai_api`) with an OpenAI-compatible connection.

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector. Each listed model pins its model id,
context window, and output limit, so the UI requires no additional model settings.
The default is **Kimi K3.1 Pro** (`kimi-k3.1-pro`).

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Kimi K3.1 Pro **(default)** | `kimi-k3.1-pro` | 1,048,576 | 131,072 |
| Kimi K3.1 Pro Highspeed | `kimi-k3.1-pro-highspeed` | 1,048,576 | 131,072 |
| Kimi K3 | `kimi-k3` | 1,048,576 | 943,718 |
| Kimi K2.7 Code | `kimi-k2.7-code` | 262,144 | 235,929 |
| Kimi K2.6 | `kimi-k2.6` | 262,144 | 16,384 |
| Kimi K2.5 | `kimi-k2.5` | 262,144 | 16,384 |
| Kimi K2 Thinking | `kimi-k2-thinking` | 262,144 | 100,352 |
| Kimi Latest | `kimi-latest` | 1,048,576 | 943,718 |
| Moonshot v1 8K | `moonshot-v1-8k` | 8,192 | 4,096 |
| Moonshot v1 32K | `moonshot-v1-32k` | 32,768 | 4,096 |
| Moonshot v1 128K | `moonshot-v1-128k` | 131,072 | 4,096 |
| Custom model | _(user-specified)_ | editable | editable |

Deprecated models: `kimi-k2.7-code`, `kimi-k2.6`, `kimi-k2.5`, `kimi-k2-thinking`, `kimi-latest`, `moonshot-v1-8k`,
`moonshot-v1-32k` and `moonshot-v1-128k`. The settings form does not offer them for a
new choice. A pipeline that already uses one keeps it, and the form shows it marked deprecated. Move such pipelines to
a current model, for example `kimi-k3.1-pro` in place of `kimi-k2.6`.

### Custom model

Select **Custom model** to enter a Moonshot model id the list does not include, its
combined input and output token limit, and its output token limit. The custom defaults
are 262,144 total tokens and 16,384 output tokens; set both to the actual limits of the
model you select.

## Authentication

The node has no `apikey` or `serverbase` field and holds no key. Its service declares a
`moonshot` credential, so the key is the one held by an **Agent Connections** connection
of the Moonshot AI type: add one in Settings → Agent Connections with your Moonshot AI
API key (issued at the [Moonshot AI platform](https://platform.moonshot.ai/docs)) and the
region that issued it, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings).

**The connection's region picks the host.** The type adds the `/v1` path:

| Region           | Host                          |
|------------------|-------------------------------|
| International    | `https://api.moonshot.ai`     |
| China (mainland) | `https://api.moonshot.cn`     |
| Kimi Code        | `https://api.kimi.com/coding` |

The node fetches its key when the pipeline starts. A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the
node ("has no connection yet: pick one in its settings, or add one").

Rate-limit and connection errors are retried first; the error is shown once the retries
are spent.

## Notes

### Text-only models

Moonshot also publishes `moonshot-v1-{8k,32k,128k}-vision-preview` image-input
models. Those belong in a dedicated vision node in the `llm_vision_*` family and
are not available in this text-only node.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>Kimi (Moonshot) LLM model<br/>One of: `kimi-k3.2-flash`, `kimi-pro-latest`, `kimi-k3.1-pro`, `kimi-k3.1-pro-highspeed`, `kimi-k3`, `kimi-k2.7-code`, `kimi-k2.6`, `kimi-k2.5`, `kimi-k2-thinking`, `kimi-latest`, `moonshot-v1-8k`, `moonshot-v1-32k`, `moonshot-v1-128k`, `custom` | `"kimi-k3.1-pro"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Total context length of the model in tokens | `262144` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. | `16384` |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_kimi)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
