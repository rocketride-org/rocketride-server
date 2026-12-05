# llm_baidu_qianfan

A RocketRide LLM node that calls Baidu Qianfan ERNIE chat models through Qianfan's OpenAI-compatible chat-completions API.

## What it does

Connects a pipeline to Baidu Qianfan ERNIE large language models for chat-based text
generation, question answering, summarization, and Chinese-language enterprise AI
workflows. Questions arriving on the `questions` lane are answered by the configured
ERNIE model and emitted on the `answers` lane.

Uses **langchain-openai** (`ChatOpenAI`) over the **openai** Python SDK, pointed at
Qianfan's OpenAI-compatible API through the egress proxy, on the node's Baidu Qianfan
connection; the connection names the region (see Authentication). Temperature is fixed
at `0` for deterministic output, and generation is capped at the selected model's
output-token limit.

When the node configuration is validated, the node checks it against its schema, and
warns about a model name that is blank once trimmed or a token limit that is not above 0;
it no longer test-calls Qianfan: a connection's key is tested in Agent Connections.

At runtime, rate-limit and connection errors are treated as retryable; authentication
and other API errors fail immediately with one fixed sentence (see Error handling).

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector: one of the listed ERNIE models, or
**Custom model** for another model on your account, then choose a connection (see
Authentication); the connection holds the key and names the region, for every model.
Each listed model pins its model id, context window, and output limit. The default is
**ERNIE 4.5 Turbo 128K** (`ernie-4.5-turbo-128k`).

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| ERNIE 4.5 Turbo 128K **(default)** | `ernie-4.5-turbo-128k` | 128,000 | 4,096 |
| ERNIE 4.5 Turbo 32K | `ernie-4.5-turbo-32k` | 32,768 | 4,096 |
| ERNIE 5.0 Thinking Preview | `ernie-5.0-thinking-preview` | 128,000 | 8,192 |
| Custom model | _(user-specified)_ | editable | editable |

### Custom model

Select **Custom model** to enter a Qianfan model id, its context length, and its
output limit, so you can target any model available on your Qianfan account. The
custom defaults are 32,768 total tokens and 4,096 output tokens.

## Authentication

The node has no `apikey` or base URL field and holds no key. Its service declares a
`qianfan` credential, so the key is the one held by an **Agent Connections** connection
of the Baidu Qianfan type: add one in Settings → Agent Connections with your Qianfan API
key and the region that issued it, then choose it for the node (for yourself, your team
or the workspace). The key must have access to the selected model.

**The connection's region picks the API.** Each region's API version is part of its
address, so the region alone says where requests go:

| Region | Requests go to |
|--------|----------------|
| China (mainland), the default | `https://qianfan.baidubce.com/v2` |
| International | `https://api.baiduqianfan.ai/v1` |

The key and the region in one connection must belong to the same Qianfan environment.

The node reaches Qianfan through the egress proxy, which writes the connection's key into
each request; the node's client carries only a placeholder key. A pipeline started with no
connection chosen for the node is refused with `TASK_AUTH_REQUIRED` naming the node ("no
connection chosen"). A pipe saved before connections existed still opens: the `apikey` and
`serverbase` it stored are dropped when it is converted, with a warning naming them and
another naming the endpoint the pipe used, so choose a connection for that endpoint's
region. A `serverbase` off Qianfan's two regional APIs was a server of the pipe's own: that
pipe is refused with "this node now reaches only Baidu Qianfan's API; for your own server
use the OpenAI-compatible node with an OpenAI-compatible connection", and moves to
`llm_openai_api` with an OpenAI-compatible connection to that server.

## Notes

### Error handling

A call that fails for a known reason is shown as one sentence that names the cause and
where to fix it, never a host or a key. Every answer but a 401 carries Baidu Qianfan's own
message on one line of at most 300 characters, with any URL or host replaced by `<url>` /
`<host>` and anything shaped like a key, whole or masked (such as `sk-...abcd`), by
`<redacted>`; the whole error stays in the log:

- A refused key (HTTP 401): "Baidu Qianfan: Baidu Qianfan refused the key: check the
  connection chosen for this node in Agent Connections". Baidu Qianfan's message is never
  shown here: a 401 only says the key is wrong, and its body can echo the key.
- A refusal of the key's access (HTTP 403): the same sentence, then Baidu Qianfan's message
  in parentheses, which says whether the key, its plan, its region or the account was
  refused.
- A model the region does not serve (HTTP 404): "Baidu Qianfan: the model does not exist at
  Baidu Qianfan: check the node's Model, and the region of the connection chosen for this
  node in Agent Connections (<Baidu Qianfan's message>)".
- A timeout, a refused TLS handshake or an unreachable host: "Baidu Qianfan: could not reach
  Baidu Qianfan (timed out)", "(TLS refused)" or "(unreachable)", then "check the connection
  chosen for this node in Agent Connections".
- A request the egress proxy itself refused (no connection chosen, a rule): "Baidu Qianfan: "
  and the proxy's own sentence, which names the connection's type and what was refused.
- A rate limit: "Baidu Qianfan: Baidu Qianfan is limiting requests (rate limit): <Baidu
  Qianfan's message>", or "try again later" when it gave none.
- Any other API error, a 400 or a 5xx, names its HTTP status and Baidu Qianfan's message:
  "Baidu Qianfan: Baidu Qianfan answered with an error (HTTP 400): <Baidu Qianfan's
  message>", or "the run log holds its message" when it gave none.

A rate limit and a connection error are retried first; the sentence is shown once the
retries are spent.

### Model sync

The `sync_models` tooling has a provider for this node (`llm_baidu_qianfan`) that reads
Qianfan's own model list with a Qianfan key of its own. Its filter keeps the `ernie-*`
text chat models; embedding, rerank, image, vision-language (`vl`), audio and speech
variants are excluded, because they belong in dedicated nodes.

The sync runs **only** with that key. Qianfan's IDs are its own — OpenRouter lists a
single ERNIE model, and none of the three this node serves — so a keyless run could add
nothing but a foreign ID. Without the key the provider is skipped and nothing changes:
see [Why some providers need their own key](https://github.com/rocketride-org/rocketride-server/blob/develop/tools/sync_models/README.md#why-some-providers-need-their-own-key).

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `baidu_qianfan.profile` | `string` | **Model**<br/>Baidu Qianfan model selection | `"ernie-4-5-turbo-128k"` |
| `baidu_qianfan.serverbase` | `string` | **Base URL**<br/>Qianfan OpenAI-compatible API endpoint. | `"https://qianfan.baidubce.com/v2"` |
| `model` | `string` | **Model**<br/>Baidu Qianfan model name |  |
| `modelOutputTokens` | `integer` | **Output Tokens**<br/>Maximum generated tokens |  |
| `modelTotalTokens` | `number` | **Tokens**<br/>Maximum context length in tokens |  |

## Dependencies

- `openai`
- `langchain`
- `langchain-core`
- `langchain-openai`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_baidu_qianfan)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
