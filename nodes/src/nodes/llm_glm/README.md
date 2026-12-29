# llm_glm

A RocketRide LLM node that connects Zhipu AI's GLM family of open-weight hybrid-reasoning models to a pipeline through the OpenAI-compatible Z.ai API.

## About Zhipu AI GLM

GLM is Zhipu AI's family of open-weight models, served through the OpenAI-compatible Z.ai API ([z.ai](https://z.ai)) from two hosts, International (`api.z.ai`) and China mainland (`open.bigmodel.cn`), each with a general API and a GLM Coding Plan API. GLM weights are published on Hugging Face under MIT-style licenses (`zai-org/GLM-5.2`, `zai-org/GLM-4.5-Air`, etc.), so the same models can be served on a server of your own; such a server is reached through the OpenAI-compatible node (`llm_openai_api`) with an OpenAI-compatible connection, not through this node.

## What it does

Provides chat completion using GLM models as an `llm`-class invoke filter. It can be wired directly via lanes or consumed by any agent or node that needs an LLM backend.

Built on **LangChain's `ChatOpenAI`** client (the Z.ai API is OpenAI-compatible), aimed at
the Z.ai API with the key of the node's connection (see Authentication).
Requests are made with **temperature 0**, and `max_tokens` is capped at the selected
model's output-token limit.

The GLM-4.5 through GLM-5 generations are hybrid-reasoning MoE models with thinking and non-thinking modes and strong agentic and coding performance. The vision variants (GLM-4V and GLM-4.5V), embedding, CogView (image), CogVideoX (video), rerank, and audio lines are out of scope for this chat node.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector. Each listed model pins its model id,
context window, and output limit, and every model is served by the Z.ai API, so most
users only need to choose a connection (see Authentication). Budget generous output
tokens for reasoning-heavy prompts. The default is **GLM-5.4** (`glm-5.4`). The model
list matches the Z.ai pricing and model pages (checked 2026-12).

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| GLM-5.4 **(default)** | `glm-5.4` | 1,000,000 | 128,000 |
| GLM-5.3-Flash | `glm-5.3-flash` | 1,000,000 | 128,000 |
| GLM-5.3-FlashX | `glm-5.3-flashx` | 1,000,000 | 128,000 |
| GLM-5.3 | `glm-5.3` | 1,000,000 | 128,000 |
| GLM-5.2 | `glm-5.2` | 1,000,000 | 128,000 |
| GLM-5.1 | `glm-5.1` | 204,800 | 32,768 |
| GLM-5 | `glm-5` | 204,800 | 32,768 |
| GLM-5 Turbo | `glm-5-turbo` | 204,800 | 32,768 |
| GLM-4.7 | `glm-4.7` | 204,800 | 32,768 |
| GLM-4.6 | `glm-4.6` | 204,800 | 32,768 |
| GLM-4.5 | `glm-4.5` | 131,072 | 32,768 |
| GLM-4.5-Air | `glm-4.5-air` | 131,072 | 32,768 |
| Custom model | _(user-specified)_ | editable | editable |

GLM-5.4 is the flagship long-context reasoning and coding model, and GLM-5.3-Flash and
GLM-5.3-FlashX the fast cost-effective tier. GLM-5.3 and GLM-5.4 always think: they reject a
request that turns thinking off.

Deprecated models: `glm-5.2`, `glm-5.1`, `glm-5`, `glm-5-turbo`, `glm-4.7`, `glm-4.6`, `glm-4.5` and `glm-4.5-air`.
The settings form does not offer them for a new choice. A pipeline that already uses one keeps it, and the form shows
it marked deprecated. Move such pipelines to a current model, for example `glm-5.4` in place of `glm-5.2`, or
`glm-5.3-flashx` in place of `glm-4.5-air`.

### Custom model

Select **Custom model** to enter a model id the Z.ai API serves, its token limit
(131,072 by default) and its output limit (32,768 by default).

### Your own server

The node reaches only the Z.ai API. To run a GLM model on a server of your own (vLLM,
SGLang or any other OpenAI-compatible server), use the OpenAI-compatible node
(`llm_openai_api`) with an OpenAI-compatible connection.

## Authentication

The node has no `apikey` or server URL field and holds no key. Its service declares a
`zai` credential, so the key is the one held by an **Agent Connections** connection of
the Z.ai type: add one in Settings > Agent Connections with your Z.ai API key and the
region that issued it, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The regions, each with its API path in its origin:

| Region | Endpoint |
| ------ | -------- |
| International **(default)** | `https://api.z.ai/api/paas/v4` |
| China (mainland) | `https://open.bigmodel.cn/api/paas/v4` |
| International, GLM Coding Plan | `https://api.z.ai/api/coding/paas/v4` |
| China (mainland), GLM Coding Plan | `https://open.bigmodel.cn/api/coding/paas/v4` |

The node fetches its key when the pipeline starts.
A pipeline started while the node names no connection is refused with
`TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one").

Rate-limit and connection errors are retried first; the error is shown once the retries
are spent.

## Notes

### Save-time validation

Saving the node checks its configuration against the schema and no longer test-calls
Z.ai: a connection's key is tested in Agent Connections.

### Reasoning output

GLM-4.5+ models are reasoning models. The Z.ai API returns reasoning in a separate `reasoning_content` field, and for endpoints that inline `<think>...</think>` blocks in `content` the engine's shared LangChain adapter strips them and routes the reasoning to the thinking lane, so the node needs no stripping of its own.

### Model sync

The `sync_models` tooling has a provider for this node (`llm_glm`). Its include filter keeps only the `glm-*` text chat models; vision (4V and 4.5V), embedding, rerank, audio, and reward variants are excluded, because they belong in dedicated nodes.

## Upstream docs

- [Z.ai API documentation](https://docs.z.ai/api-reference)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>Zhipu AI GLM LLM model<br/>One of: `glm-4.7-flash`, `glm-5.3-flashx-legal`, `glm-5.3-prime`, `glm-flash-latest`, `glm-latest`, `glm-5.4`, `glm-5.3-flash`, `glm-5.3-flashx`, `glm-5.3`, `glm-5.2`, `glm-5.1`, `glm-5`, `glm-5-turbo`, `glm-4.7`, `glm-4.6`, `glm-4.5`, `glm-4.5-air`, `custom` | `"glm-5.4"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Total Tokens | `131072` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. | `32768` |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_glm)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
