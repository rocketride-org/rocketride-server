# llm_glm

A RocketRide LLM node that connects Zhipu AI's GLM family of open-weight hybrid-reasoning models to a pipeline through the OpenAI-compatible Z.ai API.

## About Zhipu AI GLM

GLM is Zhipu AI's family of open-weight models, served through the OpenAI-compatible Z.ai API ([z.ai](https://z.ai)) from two hosts, International (`api.z.ai`) and China mainland (`open.bigmodel.cn`), each with a general API and a GLM Coding Plan API. GLM weights are openly published on Hugging Face under MIT-style licenses (`zai-org/GLM-5.2`, `zai-org/GLM-4.5-Air`, and so on), so the same models can be served on a server of your own; such a server is reached through the OpenAI-compatible node (`llm_openai_api`) with an OpenAI-compatible connection, not through this node.

## What it does

Provides chat completion using GLM models as an `llm`-class invoke filter. It can be wired directly via lanes or consumed by any agent or node that needs an LLM backend.

Built on **LangChain's `ChatOpenAI`** client (the Z.ai API is OpenAI-compatible), aimed at
the Z.ai API through the egress proxy on the node's connection (see Authentication).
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
tokens for reasoning-heavy prompts. The default is **GLM-5.2** (`glm-5.2`). The model
list matches the live Z.ai `/models` catalog (verified 2026-08).

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| GLM-5.2 **(default)** | `glm-5.2` | 1,000,000 | 32,768 |
| GLM-5.1 | `glm-5.1` | 204,800 | 32,768 |
| GLM-5 | `glm-5` | 204,800 | 32,768 |
| GLM-5 Turbo | `glm-5-turbo` | 204,800 | 32,768 |
| GLM-4.7 | `glm-4.7` | 204,800 | 32,768 |
| GLM-4.6 | `glm-4.6` | 204,800 | 32,768 |
| GLM-4.5 | `glm-4.5` | 131,072 | 32,768 |
| GLM-4.5 Air | `glm-4.5-air` | 131,072 | 32,768 |
| Custom model | _(user-specified)_ | editable | editable |

GLM-5.2 is the frontier long-context reasoning and coding model, GLM-5 Turbo the fast
cost-effective tier, and GLM-4.5 Air the efficient cost/quality balance of the 4.5
generation.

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
region that issued it, then choose it for the node (for yourself, your team or the
workspace). The regions, each with its API path in its origin:

| Region | Endpoint |
| ------ | -------- |
| International **(default)** | `https://api.z.ai/api/paas/v4` |
| China (mainland) | `https://open.bigmodel.cn/api/paas/v4` |
| International, GLM Coding Plan | `https://api.z.ai/api/coding/paas/v4` |
| China (mainland), GLM Coding Plan | `https://open.bigmodel.cn/api/coding/paas/v4` |

The node reaches the Z.ai API through the egress proxy, which writes the
connection's key into each request; the node's client carries only a placeholder key.
A pipeline started with no connection chosen for the node is refused with
`TASK_AUTH_REQUIRED` naming the node ("no connection chosen").

A call that fails says so in one sentence naming the cause and where to fix it, never
a key or a host. Every answer but a 401 carries Z.ai's own message on one line of at
most 300 characters, with any URL or host replaced by `<url>` / `<host>` and anything
shaped like a key, whole or masked (such as `sk-...abcd`), by `<redacted>`; the whole
error stays in the log:

- `GLM (Z.ai): Z.ai refused the key: check the connection chosen for this node in Agent Connections` (a 401), and for a 403 the same followed by ` (<Z.ai's message>)`, which says whether the key, its plan, its region or the account was refused
- `GLM (Z.ai): the model does not exist at Z.ai: check the node's Model (<Z.ai's message>)`
- `GLM (Z.ai): could not reach Z.ai (unreachable | timed out | TLS refused): check the connection chosen for this node in Agent Connections`
- `GLM (Z.ai): Z.ai is limiting requests (rate limit): <Z.ai's message>`, or `try again later` when it gave none
- Any other API error, a 400 or a 5xx, names its HTTP status: `GLM (Z.ai): Z.ai answered with an error (HTTP 400): <Z.ai's message>`, or `the run log holds its message` when it gave none

A refusal by the egress proxy itself is shown as the proxy words it, after `GLM (Z.ai): `.
Rate-limit and connection errors are retried first; the sentence is shown once the retries
are spent.

## Notes

### Pipes saved before connections

A pipe saved before connections existed still opens when it used the Z.ai API: the
`apikey` and `serverbase` it stored are dropped when it is converted, with a warning
naming them, and a stored `serverbase` is named in a second warning so the connection
chosen for the node is one of its region (`api.z.ai` is International,
`open.bigmodel.cn` China mainland, and an `/api/coding/` path that host's GLM Coding
Plan region). Z.ai's API counts however its URL was written: `api.z.ai` or
`open.bigmodel.cn`, bare, with `/api/paas/v4` or with the GLM Coding Plan's
`/api/coding/paas/v4`, over https with or without `:443`, or over http with no port
(`http://...:443` is not a form Z.ai's API is reached by, so it is refused like any
other server URL); case and a trailing slash do not matter. A server URL other
than Z.ai's API (a self-hosted vLLM or SGLang server, any other path on Z.ai's hosts,
or a `${...}` reference) is refused with
"this node now reaches only Z.ai's API: remove the serverbase to use Z.ai's API, or for
your own server use the OpenAI-compatible node with an OpenAI-compatible connection":
move that component to `llm_openai_api`.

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
| `glm.profile` | `string` | **Model**<br/>Zhipu AI GLM LLM model | `"glm-5-2"` |
| `model` | `string` | **Model**<br/>Zhipu AI GLM model |  |
| `modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. |  |
| `modelTotalTokens` | `number` | **Tokens**<br/>Total Tokens |  |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_glm)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
