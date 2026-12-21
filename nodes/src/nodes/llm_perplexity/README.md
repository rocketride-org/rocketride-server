# llm_perplexity

A RocketRide LLM node that connects Perplexity AI's Sonar models to a pipeline with built-in real-time web search.

## What it does

Routes questions through Perplexity AI's Sonar family of models, each of which grounds responses in current web content rather than training data alone. The node is registered with `classType: llm` and the `invoke` capability, so agents and other LLM-consuming nodes can use it as a drop-in model connection. It can also be driven directly via the `questions`/`answers` lane pair.

Uses `langchain-openai` (`ChatOpenAI`) against Perplexity's OpenAI-compatible API (`https://api.perplexity.ai`), with the key of the node's connection (see Authentication). Temperature is fixed at `0`. The SDK's built-in retries are disabled; the node manages its own retry loop with per-model timeouts and exponential backoff (see "Timeouts and retries" below). Prompt length is checked against the model's token limit before each request, using a word-based estimate (approximately 0.75 words per token).

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a Sonar model from the **Model** selector. Each listed model pins its model id, context window, and output
budget; only a connection normally needs to be chosen (see Authentication). The default is
**Sonar** (`sonar`).

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Sonar **(default)** | `sonar` | 127,072 | 114,364 |
| Sonar Reasoning Pro | `sonar-reasoning-pro` | 128,000 | 115,200 |
| Sonar Deep Research | `sonar-deep-research` | 128,000 | 115,200 |
| Sonar Pro | `sonar-pro` | 200,000 | 8,000 |
| Sonar Reasoning | `sonar-reasoning` | 128,000 | 4,096 |
| Custom model | _(user-specified)_ | editable | editable |

Deprecated models: `sonar-reasoning-pro`, `sonar-deep-research`, `sonar-pro` and
`sonar-reasoning`. Perplexity ended support for the Sonar Chat Completions API on
September 27, 2026, lists only Sonar (as `perplexity/sonar` on its Agent API) among its models,
and removed `sonar-reasoning` from the API. Requests for the other ids are still answered:
Perplexity converts them to Agent API requests. The settings form does not offer them for a
new choice. A pipeline that already uses one keeps it, and the form shows it marked
deprecated. Move such pipelines to `sonar`.

### Custom model

Select **Custom model** to enter a Perplexity model id exactly as Perplexity names it,
its total context length in tokens, and its output token limit (at least 1,024). The
custom defaults are 127,072 total tokens and 114,364 output tokens; set both to the
actual limits of the model you select.

## Authentication

The node has no `apikey` field and holds no key. Its service declares a `perplexity`
credential, so the key is the one held by an **Agent Connections** connection of the
Perplexity type: add one in Settings → Agent Connections with your Perplexity API key,
then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node fetches
its key when the pipeline starts. A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the node
("has no connection yet: pick one in its settings, or add one"). Saving the node checks its
configuration against the schema and no longer test-calls Perplexity: a connection's
key is tested in Agent Connections.

To obtain an API key, visit [https://www.perplexity.ai/settings/api](https://www.perplexity.ai/settings/api).

## Notes

### Timeouts and retries

Request timeout and retry behavior scale with model complexity:

| Model(s)                    | Timeout | Max retries | Base delay |
|-----------------------------|---------|-------------|------------|
| `sonar-deep-research`       | 180 s   | 3           | 2.0 s      |
| `sonar-reasoning*` models   | 120 s   | 2           | 1.5 s      |
| All other models            | 60 s    | 2           | 1.0 s      |

Retries use exponential backoff (`base_delay x 2^attempt`) and only fire on transient failures: timeouts, connection/network errors, and HTTP 500/502/503/504 responses. Authentication errors, quota/billing errors, and input validation errors fail immediately without retrying.

After all retries are exhausted, raw API errors are translated into concise user-facing messages covering: bad API key, rate limiting, quota/billing issues, invalid input, model unavailability, content policy violations, timeouts, and network errors.

## Upstream docs

- [Perplexity AI documentation](https://docs.perplexity.ai/)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>Perplexity AI model<br/>One of: `sonar`, `sonar-reasoning-pro`, `sonar-deep-research`, `sonar-pro`, `sonar-reasoning`, `custom` | `"sonar"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Total context length of the model in tokens | `127072` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. | `114364` |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_perplexity)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
