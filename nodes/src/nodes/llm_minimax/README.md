# llm_minimax

A RocketRide LLM node that connects MiniMax models to a pipeline through the MiniMax API.

## What it does

Provides MiniMax chat models as an `llm` invoke connection for agents and other nodes that need an LLM, and can also be used directly via lanes.

The MiniMax API is OpenAI-compatible, so the node uses **langchain-openai** (`ChatOpenAI`) aimed at the MiniMax API (`/v1`) through the egress proxy, on the node's MiniMax connection (see Authentication), with `temperature: 0` and the selected model's output-token limit as `max_tokens`. When the node configuration is saved, the node checks it against its schema; it no longer test-calls MiniMax: a connection's key is tested in Agent Connections.

MiniMax M2-series models return chain-of-thought wrapped in `<think>...</think>` inside the `content` field; the node strips that block so downstream pipeline nodes only see the final answer.

The node reaches only the MiniMax API. To run a MiniMax model on a server of your own (vLLM, SGLang, MLX, Ollama or any other OpenAI-compatible server), use the OpenAI-compatible node (`llm_openai_api`) with an OpenAI-compatible connection.

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector to set the model id and token limits. The
default is **MiniMax M2** (`MiniMax-M2`). Every model is served by the MiniMax API in the
region of the node's connection; **Custom model** exposes the model id, context budget
and output limit for a model the list does not include.

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| MiniMax M2 **(default)** | `MiniMax-M2` | 204,800 | 65,536 |
| MiniMax M2.1 | `MiniMax-M2.1` | 204,800 | 65,536 |
| MiniMax M2.1 Highspeed | `MiniMax-M2.1-highspeed` | 204,800 | 65,536 |
| MiniMax M2.5 | `MiniMax-M2.5` | 204,800 | 65,536 |
| MiniMax M2.5 Highspeed | `MiniMax-M2.5-highspeed` | 204,800 | 65,536 |
| MiniMax M2.7 | `MiniMax-M2.7` | 204,800 | 65,536 |
| MiniMax M2.7 Highspeed | `MiniMax-M2.7-highspeed` | 204,800 | 65,536 |
| MiniMax M3 | `MiniMax-M3` | 1,000,000 | 131,072 |
| MiniMax: MiniMax-01 | `minimax-01` | 1,000,192 | 900,172 |
| MiniMax: MiniMax M1 | `minimax-m1` | 1,000,000 | 40,000 |
| MiniMax: MiniMax M2-her | `minimax-m2-her` | 65,536 | 2,048 |
| Custom model | _(user-specified)_ | editable | editable |

The Highspeed variants are MiniMax's faster tier of the same generation. MiniMax M3 is
multimodal at the API level, though this node exposes only text. The custom defaults
are 200,000 total tokens and 65,536 output tokens. M2.7 is a reasoning model whose API
separates `message.content` from `message.reasoning_content`, so allow a generous output
budget even for short prompts.

## Authentication

The node has no `apikey` or server URL field and holds no key. Its service declares a
`minimax` credential, so the key is the one held by an **Agent Connections** connection
of the MiniMax type: add one in Settings → Agent Connections with your MiniMax API key
and the region that issued it, then choose it for the node (for yourself, your team or
the workspace).

**The connection's region picks the host.** The type adds the `/v1` path:

| Region           | Host                       |
|------------------|----------------------------|
| International    | `https://api.minimax.io`   |
| China (mainland) | `https://api.minimaxi.com` |

The node reaches MiniMax through the egress proxy, which writes the connection's key
into each request; the node's client carries only a placeholder key. A pipeline started
with no connection chosen for the node is refused with `TASK_AUTH_REQUIRED` naming the
node ("no connection chosen").

When a call fails, the error names what went wrong and where to fix it: "MiniMax: MiniMax
refused the key: check the connection chosen for this node in Agent Connections" (for a
403, followed by MiniMax's message in parentheses, which says whether the key, its plan,
its region or the account was refused); "MiniMax: could not reach MiniMax (unreachable / timed out / TLS refused): check the
connection chosen for this node in Agent Connections"; "MiniMax: the model does not exist
at MiniMax: check the node's Model (<MiniMax's message>)"; "MiniMax: MiniMax is limiting
requests (rate limit): <MiniMax's message>", or "try again later" when it gave none; any
other API error, a 400 or a 5xx, names its HTTP status and MiniMax's message: "MiniMax:
MiniMax answered with an error (HTTP 400): <MiniMax's message>", or "the run log holds its
message" when it gave none. MiniMax's message is shown on one line of at most 300
characters, with any URL or host replaced by `<url>` / `<host>` and anything shaped like a
key, whole or masked (such as `sk-...abcd`), by `<redacted>`; a 401's sentence never
carries it. The whole error stays in
the log. A request the egress proxy itself refused shows the proxy's own sentence after
"MiniMax: ". Rate-limit and connection errors are retried first; the sentence is shown once
the retries are spent.

## Notes

### Pipes saved before connections

A pipe saved before connections existed still opens when it used the MiniMax API: the
`apikey` and `serverbase` it stored are dropped when it is converted, with a warning
naming them and another naming the endpoint the pipe used ("this pipe used the MiniMax
endpoint `<value>`: choose a MiniMax connection of that endpoint's region in Settings >
Agent Connections (api.minimax.io: International, api.minimaxi.com: China (mainland); the
older hosts api.minimax.chat and api.minimaxi.chat are now reached through the region of
the country your MiniMax key was issued in)"). A pipe that
reached the China API through the Custom model's server URL therefore names
`api.minimaxi.com`: choose a China connection for it. MiniMax's API counts however its
URL was written: `api.minimax.io` or `api.minimaxi.com` over https or http, with or
without `:443`, bare or with `/v1`, and so do MiniMax's older hosts
`api.minimax.chat` and `api.minimaxi.chat`, which the warning names the same way. Which
country each older host served is not confirmed here, so the warning does not say: choose
the region (International or China (mainland)) of the country your MiniMax key was issued
in.

A pipe that used one of the self-hosted models (`MiniMaxAI/MiniMax-M2`,
`MiniMaxAI/MiniMax-M2.5`, `MiniMaxAI/MiniMax-M2.7`) or their profiles is refused with
"this node now reaches only MiniMax's API; for your own server use the OpenAI-compatible
node with an OpenAI-compatible connection". A server URL other than MiniMax's API, a
`${...}` reference included, is refused with "this node now reaches only MiniMax's API:
remove the serverbase to use MiniMax's API, or for your own server use the
OpenAI-compatible node with an OpenAI-compatible connection": move that component to
`llm_openai_api`. A block left behind by an earlier selection (the Custom model's, after
switching to a listed model) is never read, so it refuses nothing.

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
| `minimax.profile` | `string` | **Model**<br/>MiniMax LLM model | `"minimax-m2"` |
| `minimax.serverbase` | `string` | **Server base URL**<br/>OpenAI-compatible base URL for the MiniMax endpoint (e.g. https://api.minimax.io/v1 for international, https://api.minimaxi.com/v1 for China). | `"https://api.minimax.io/v1"` |
| `model` | `string` | **Model**<br/>MiniMax model |  |
| `modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. |  |
| `modelTotalTokens` | `number` | **Tokens**<br/>Total Tokens |  |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_minimax)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
