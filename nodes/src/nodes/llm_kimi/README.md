# llm_kimi

A RocketRide LLM node that connects Moonshot AI's Kimi models to a pipeline through the OpenAI-compatible Moonshot API.

## What it does

Provides chat completion using Kimi and Moonshot models as an `llm`-class invoke filter. It can be wired directly via lanes or consumed by any agent or node that needs an LLM backend.

Built on **langchain-openai** (`ChatOpenAI`) aimed at the Moonshot AI API (`/v1`) through the egress proxy, on the node's Moonshot AI connection; the connection names the region (see Authentication). The **openai** SDK streams the reasoning models. The request's `max_tokens` is set from the selected model's output token limit.

Temperature is set automatically per model family: Kimi K2 models run at temperature `1` (the API rejects any other value with "invalid temperature: only 1 is allowed for this model"), while the classic Moonshot v1 models run at temperature `0` for deterministic pipeline output.

When the node configuration is saved, the node checks it against its schema; it no longer test-calls Moonshot AI: a connection's key is tested in Agent Connections.

The node reaches only the Moonshot AI API. To run a Kimi model on a server of your own (vLLM, SGLang or any other OpenAI-compatible server), use the OpenAI-compatible node (`llm_openai_api`) with an OpenAI-compatible connection.

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector. Each listed model pins its model id,
context window, and output limit, so the UI requires no additional model settings.
The default is **Kimi K2.6** (`kimi-k2.6`).

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Kimi K2.6 **(default)** | `kimi-k2.6` | 262,144 | 16,384 |
| Kimi K2.5 | `kimi-k2.5` | 262,144 | 16,384 |
| Moonshot v1 8K | `moonshot-v1-8k` | 8,192 | 4,096 |
| Moonshot v1 32K | `moonshot-v1-32k` | 32,768 | 4,096 |
| Moonshot v1 128K | `moonshot-v1-128k` | 131,072 | 4,096 |
| MoonshotAI: Kimi K2 0711 | `kimi-k2` | 131,072 | 100,352 |
| MoonshotAI: Kimi K2 0905 | `kimi-k2-0905` | 262,144 | 100,352 |
| MoonshotAI: Kimi K2.7 Code | `kimi-k2.7-code` | 262,144 | 235,929 |
| MoonshotAI: Kimi K2 Thinking | `kimi-k2-thinking` | 262,144 | 100,352 |
| MoonshotAI Kimi Latest | `kimi-latest` | 1,048,576 | 943,718 |
| MoonshotAI: Kimi K3 | `kimi-k3` | 1,048,576 | 943,718 |
| Custom model | _(user-specified)_ | editable | editable |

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
region that issued it, then choose it for the node (for yourself, your team or the
workspace).

**The connection's region picks the host.** The type adds the `/v1` path:

| Region           | Host                          |
|------------------|-------------------------------|
| International    | `https://api.moonshot.ai`     |
| China (mainland) | `https://api.moonshot.cn`     |
| Kimi Code        | `https://api.kimi.com/coding` |

The node reaches Moonshot AI through the egress proxy, which writes the connection's key
into each request; the node's client carries only a placeholder key. A pipeline started
with no connection chosen for the node is refused with `TASK_AUTH_REQUIRED` naming the
node ("no connection chosen").

When a call fails, the error names what went wrong and where to fix it: "Kimi (Moonshot):
Moonshot AI refused the key: check the connection chosen for this node in Agent
Connections" (for a 403, followed by Moonshot's message in parentheses, which says whether
the key, its plan, its region or the account was refused); "Kimi (Moonshot): could not reach Moonshot AI (unreachable / timed out / TLS
refused): check the connection chosen for this node in Agent Connections"; "Kimi
(Moonshot): the model does not exist at Moonshot AI: check the node's Model (<Moonshot's
message>)"; "Kimi (Moonshot): Moonshot AI is limiting requests (rate limit): <Moonshot's
message>", or "try again later" when it gave none; any other API error, a 400 or a 5xx,
names its HTTP status and Moonshot's message: "Kimi (Moonshot): Moonshot AI answered with
an error (HTTP 400): <Moonshot's message>", or "the run log holds its message" when it gave
none. Moonshot's message is shown on one line of at most 300 characters, with any URL or
host replaced by `<url>` / `<host>` and anything shaped like a key, whole or masked (such as
`sk-...abcd`), by `<redacted>`; a 401's sentence never carries it. The whole error stays in the log. A request the
egress proxy itself refused shows the proxy's own sentence after "Kimi (Moonshot): ".
Rate-limit and connection errors are retried first; the sentence is shown once the retries
are spent.

## Notes

### Pipes saved before connections

A pipe saved before connections existed still opens when it used the Moonshot AI API:
the `apikey` and `serverbase` it stored are dropped when it is converted, with a warning
naming them and another naming the endpoint the pipe used ("this pipe used the Moonshot
AI endpoint `<value>`: choose a Moonshot AI connection of that endpoint's region in
Settings > Agent Connections (api.moonshot.ai: International, api.moonshot.cn: China
(mainland), api.kimi.com/coding: Kimi Code)"). Moonshot AI's
API counts however its URL was written: `api.moonshot.ai` or `api.moonshot.cn` over https
or http, with or without `:443`, bare or with `/v1`; Kimi Code's API
(`https://api.kimi.com/coding/v1`) is Moonshot AI's own too, so a pipe on it converts and
the warning names it: choose a connection of the Kimi Code region for it. A server URL
other than Moonshot AI's API, a `${...}` reference included, is refused with "this node now reaches only
Moonshot AI's API: remove the serverbase to use Moonshot AI's API, or for your own server
use the OpenAI-compatible node with an OpenAI-compatible connection": move that component
to `llm_openai_api`.

### Text-only models

Moonshot also publishes `moonshot-v1-{8k,32k,128k}-vision-preview` image-input
models. Those belong in a dedicated vision node in the `llm_vision_*` family and
are not available in this text-only node.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `kimi.profile` | `string` | **Model**<br/>Kimi (Moonshot) LLM model | `"kimi-k2-6"` |
| `model` | `string` | **Model**<br/>Kimi (Moonshot) model |  |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_kimi)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
