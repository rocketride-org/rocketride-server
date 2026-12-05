# llm_gmi_cloud

A RocketRide LLM node that connects GMI Cloud-hosted models to a pipeline through
GMI Cloud's OpenAI-compatible API.

## About GMI Cloud

GMI Cloud is a cloud platform for deploying and serving AI models through managed
inference endpoints. Its catalog includes open-weight models and access to models
from multiple providers.

## What it does

Connects GMI Cloud-hosted models to a pipeline via an OpenAI-compatible API. Use it
as an `llm` invoke connection for agents and other nodes that need an LLM, or wire
it directly through the question and answer lanes.

Built on **langchain-openai's `ChatOpenAI`** client pointed at GMI Cloud's `/v1` API
through the egress proxy, on the node's GMI Cloud connection; the connection names the
endpoint host (see Authentication). `temperature` is fixed at `0`. Rate-limit and
connection errors are treated as retryable; every error is mapped to one fixed sentence
(see Error handling).

When the node configuration is validated, the node checks it against its schema (and
warns about a model id that looks like a vision model); it no longer test-calls GMI Cloud:
a connection's key is tested in Agent Connections.

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector, then choose a connection (see
Authentication); the connection holds the key and names the endpoint host, for every
model. Each listed model pins its model id and context limit. The default is
**DeepSeek V3** (`deepseek-ai/DeepSeek-V3-0324`).

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call. Every call goes to the connection's one endpoint host, so a call may choose only among the models that host serves.

### Models

| Model | Model id | Context tokens | Output tokens | Served on |
| ----- | -------- | -------------- | ------------- | --------- |
| DeepSeek V3 **(default)** | `deepseek-ai/DeepSeek-V3-0324` | 163,840 | — | serverless API |
| Llama 4 Scout | `meta-llama/Llama-4-Scout-17B-16E-Instruct` | 1,048,576 | — | dedicated deployment |
| Llama 4 Maverick | `meta-llama/Llama-4-Maverick-17B-128E-Instruct-FP8` | 1,048,576 | — | dedicated deployment |
| Qwen3 235B | `Qwen/Qwen3-235B-A22B-FP8` | 131,072 | — | dedicated deployment |
| Qwen3 32B | `Qwen/Qwen3-32B-FP8` | 131,072 | — | dedicated deployment |
| Qwen3 30B | `Qwen/Qwen3-30B-A3B` | 131,072 | — | dedicated deployment |
| Qwen3 Coder 480B | `Qwen/Qwen3-Coder-480B-A35B-Instruct-FP8` | 131,072 | — | dedicated deployment |
| DeepSeek V3.2 | `deepseek-ai/DeepSeek-V3.2` | 163,840 | — | serverless API |
| DeepSeek R1 | `deepseek-ai/DeepSeek-R1` | 131,072 | — | serverless API |
| DeepSeek R1 Distill 32B | `deepseek-ai/DeepSeek-R1-Distill-Qwen-32B` | 131,072 | — | dedicated deployment |
| DeepSeek R1 Distill 1.5B | `deepseek-ai/DeepSeek-R1-Distill-Qwen-1.5B` | 131,072 | — | dedicated deployment |
| DeepSeek Prover V2 | `deepseek-ai/DeepSeek-Prover-V2-671B` | 131,072 | — | serverless API |
| GPT-5.2 | `openai/gpt-5.2` | 128,000 | — | serverless API |
| GPT-5.1 | `openai/gpt-5.1` | 128,000 | — | serverless API |
| GPT-5 | `openai/gpt-5` | 128,000 | — | serverless API |
| GPT-4o | `openai/gpt-4o` | 128,000 | — | serverless API |
| Claude Opus 4.5 | `anthropic/claude-opus-4.5` | 200,000 | — | serverless API |
| Claude Sonnet 4.5 | `anthropic/claude-sonnet-4.5` | 200,000 | — | serverless API |
| Gemini 3.1 Pro | `google/gemini-3.1-pro-preview` | 128,000 | — | serverless API |
| Gemini 3 Flash | `google/gemini-3-flash-preview` | 128,000 | — | serverless API |
| Gemini 3.1 Flash Lite | `google/gemini-3.1-flash-lite-preview` | 128,000 | — | serverless API |
| Custom model | _(user-specified)_ | editable | editable | the connection's host |

The listed models pin no output limit, so replies are capped at the node's default of
4,096 tokens.

### Custom model

Select **Custom model** to provide a GMI Cloud model id, its context limit (16,384 by
default) and its output limit (4,096 when left empty). It is served on the connection's
endpoint host, like every model. Open-weight identifiers use `org/model-name`, such as
`deepseek-ai/DeepSeek-R1`; proxied identifiers use `provider/model-name`, such as
`openai/gpt-4o`.

## Authentication

The node has no `apikey` or endpoint URL field and holds no key. Its service declares a
`gmi` credential, so the key is the one held by an **Agent Connections** connection of
the GMI Cloud type: add one in Settings → Agent Connections with your GMI Cloud API key
and the endpoint host, then choose it for the node (for yourself, your team or the
workspace).

**The connection's endpoint host picks where requests go.** It is the part of the
endpoint URL before `.gmi-serving.com` (up to three labels); the type appends
`.gmi-serving.com` and the `/v1` path, so no connection reaches outside gmi-serving.com:

| Models | Endpoint host | Requests go to |
|--------|---------------|----------------|
| Serverless API models (the default) | `api` (or empty) | `https://api.gmi-serving.com/v1` |
| A dedicated deployment's models | the deployment's own, `x` for `https://x.gmi-serving.com/v1` | `https://x.gmi-serving.com/v1` |

The deploy-on-demand models (Llama, Qwen and the DeepSeek R1 Distill models) need a
dedicated deployment: deploy the model in the [GMI Cloud console](https://console.gmicloud.ai)
and make a connection whose endpoint host is that deployment's. A pipeline that uses
serverless models and a dedicated deployment uses one node (and one connection) for each:
the two connections hold the same GMI Cloud key, each with its own endpoint host. (Before
connections, one node picked the host per call from the call's model; a connection pins one.)

The node reaches GMI Cloud through the egress proxy, which writes the connection's key into
each request; the node's client carries only a placeholder key. A pipeline started with no
connection chosen for the node is refused with `TASK_AUTH_REQUIRED` naming the node ("no
connection chosen"). A pipe saved before connections existed still opens: the `apikey` and
`serverbase` it stored are dropped when it is converted, with a warning naming them and
another naming the endpoint the pipe used, so choose a connection whose endpoint host is
that endpoint's. Only the endpoint host is kept: the connection reaches
`https://<endpoint host>.gmi-serving.com/v1`, so a stored path other than `/v1` (such as
`/serve/v1`), a port (such as `:8443`), or a host of more than three labels before
gmi-serving.com is not kept, and the warning says so. GMI's documentation does not show a
dedicated endpoint's URL (the console does); if yours has a path other than /v1, a port,
or more than three labels before gmi-serving.com, the connection cannot reach it yet
(R465). A `serverbase` off gmi-serving.com was a server of the pipe's own (the
node never ran on one): that pipe is refused with "this node now reaches only GMI Cloud's
API (a host under gmi-serving.com); for your own server use the OpenAI-compatible node
with an OpenAI-compatible connection", and moves to `llm_openai_api` with an
OpenAI-compatible connection to that server.

## Notes

### Error handling

A call that fails for a known reason is shown as one sentence that names the cause and
where to fix it, never a host or a key. Every answer but a 401 carries GMI Cloud's own
message on one line of at most 300 characters, with any URL or host replaced by `<url>` /
`<host>` and anything shaped like a key, whole or masked (such as `sk-...abcd`), by
`<redacted>`; the whole error stays in the log:

- A refused key (HTTP 401): "GMI Cloud: GMI Cloud refused the key: check the connection
  chosen for this node in Agent Connections". GMI Cloud's message is never shown here: a
  401 only says the key is wrong, and its body can echo the key.
- A refusal of the key's access (HTTP 403): the same sentence, then GMI Cloud's message in
  parentheses, which says whether the key, its plan, its region or the account was refused.
- A model the endpoint does not serve (HTTP 404): "GMI Cloud: the model does not exist at
  GMI Cloud: check the node's Model, and that the endpoint host of the connection chosen
  for this node in Agent Connections serves it (<GMI Cloud's message>)".
- A timeout, a refused TLS handshake or an unreachable host: "GMI Cloud: could not reach
  GMI Cloud (timed out)", "(TLS refused)" or "(unreachable)", then "check the connection
  chosen for this node in Agent Connections".
- A request the egress proxy itself refused (no connection chosen, a rule): "GMI Cloud: "
  and the proxy's own sentence, which names the connection's type and what was refused.
- A rate limit: "GMI Cloud: GMI Cloud is limiting requests (rate limit): <GMI Cloud's
  message>", or "try again later" when it gave none.
- Any other API error, a 400 or a 5xx, names its HTTP status and GMI Cloud's message: "GMI
  Cloud: GMI Cloud answered with an error (HTTP 400): <GMI Cloud's message>", or "the run
  log holds its message" when it gave none.

Rate-limit and connection errors (timeouts included) are retried first, and the sentence
is shown once the retries are spent; the others fail at once.

### Save-time validation

When the node configuration is saved, it is checked against its schema: an unlisted model,
or a Custom model with no model id, is rejected there. If the model id looks like a
vision/multimodal model (contains `vl`, `vision`, `visual`, or `multimodal`), a warning
suggests a vision node instead. Nothing is sent to GMI Cloud.

### Model sync

The `sync_models` tooling has a provider for this node (`llm_gmi_cloud`) that reads GMI
Cloud's own model list with a GMI Cloud key of its own.

Token limits come from GMI Cloud itself, with one exception: for the models GMI
resells rather than hosts (`openai/…`, `anthropic/…`, `google/…`), the vendor's
published limits apply, so those models track `llm_openai`, `llm_anthropic` and
`llm_gemini`. For a model GMI runs on its own hardware, the context window is
GMI's choice, and no third-party database can state it: OpenRouter and LiteLLM
list the same open-weight model with different windows per host.

For the same reason the sync runs **only** with that key. GMI's IDs
(`Qwen/Qwen3-32B-FP8`) appear in no other catalogue, so a keyless run would mark
every model here deprecated. Without the key the provider is skipped and
nothing changes — see [Why some providers need their own key](https://github.com/rocketride-org/rocketride-server/blob/develop/tools/sync_models/README.md#why-some-providers-need-their-own-key).

## Upstream docs

- [GMI Cloud model catalogue](https://www.gmicloud.ai/models)
- [GMI Cloud console](https://console.gmicloud.ai)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `gmi_cloud.profile` | `string` | **Model**<br/>GMI Cloud LLM model | `"deepseek-v3"` |
| `gmi_cloud.serverbase` | `string` | **Endpoint URL**<br/>Your GMI Cloud deployment endpoint URL. Deploy the model at console.gmicloud.ai, then paste the provided endpoint URL here. |  |
| `model` | `string` | **Model**<br/>GMI Cloud model identifier. Use org/model-name for open-weight models (e.g. deepseek-ai/DeepSeek-R1, Qwen/Qwen3-32B-FP8) or provider/model-name for proxied models (e.g. openai/gpt-4o, anthropic/claude-sonnet-4.5, google/gemini-3-flash-preview). Full list: https://www.gmicloud.ai/models |  |
| `modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. |  |
| `modelTotalTokens` | `number` | **Tokens**<br/>Total Tokens |  |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_gmi_cloud)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
