# llm_deepseek

A RocketRide LLM node that connects DeepSeek models to a pipeline through the DeepSeek API.

## What it does

Provides DeepSeek language models as an `llm` invoke connection for agents and other
nodes that need an LLM. It can also be used directly via lanes: send a question in,
receive a generated answer out.

Built on **LangChain's `ChatOpenAI`** client (DeepSeek exposes an OpenAI-compatible
API), aimed at the DeepSeek API through the egress proxy on the node's connection (see
Authentication). Requests are made with **temperature 0**, and `max_tokens` is capped
at the selected model's output-token limit.

The node reaches only the DeepSeek API. To run a DeepSeek model on a server of your
own (Ollama, vLLM or any other OpenAI-compatible server), use the OpenAI-compatible
node (`llm_openai_api`) with an OpenAI-compatible connection.

## Lanes

| Lane in     | Lane out  | Description                                          |
|-------------|-----------|------------------------------------------------------|
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector. Each listed model pins its model id and
its context and output limits, and every model is served by the DeepSeek API, so most
users only need to choose a connection (see Authentication). The default is **Cloud
Reasoner** (`deepseek-reasoner`).

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Cloud Reasoner **(default)** | `deepseek-reasoner` | 128,000 | 4,096 |
| Cloud Chat | `deepseek-chat` | 163,840 | 16,384 |
| DeepSeek: DeepSeek V3 0324 | `deepseek-chat-v3-0324` | 163,840 | 147,456 |
| DeepSeek: DeepSeek V3.1 | `deepseek-chat-v3.1` | 163,840 | 144,900 |
| DeepSeek: R1 | `deepseek-r1` | 64,000 | 16,000 |
| DeepSeek: R1 0528 | `deepseek-r1-0528` | 163,840 | 32,768 |
| DeepSeek: R1 Distill Llama 70B | `deepseek-r1-distill-llama-70b` | 8,192 | 7,372 |
| DeepSeek: DeepSeek V3.1 Terminus | `deepseek-v3.1-terminus` | 163,840 | 32,768 |
| DeepSeek: DeepSeek V3.2 | `deepseek-v3.2` | 163,840 | 65,536 |
| DeepSeek: DeepSeek V3.2 Exp | `deepseek-v3.2-exp` | 163,840 | 65,536 |
| DeepSeek: DeepSeek V4 Flash | `deepseek-v4-flash` | 1,048,576 | 384,000 |
| DeepSeek: DeepSeek V4 Pro | `deepseek-v4-pro` | 1,048,576 | 384,000 |
| DeepSeek: DeepSeek V4 Flash 0731 | `deepseek-v4-flash-0731` | 1,310,720 | 131,072 |
| DeepSeek V4 Flash Latest | `deepseek-v4-flash-latest` | 1,310,720 | 393,216 |
| DeepSeek: DeepSeek V4 Flash Vision Exp | `deepseek-v4-flash-vision-exp` | 1,048,576 | 384,000 |
| DeepSeek: DeepSeek V4 Pro 0813 | `deepseek-v4-pro-0813` | 1,048,576 | 384,000 |
| Custom model | _(user-specified)_ | editable | editable |

### Custom model

Select **Custom model** to enter a model id the DeepSeek API serves, its total token
limit (128,000 by default) and its output limit (4,096 by default).

## Authentication

The node has no `apikey` field and holds no key. Its service declares a `deepseek`
credential, so the key is the one held by an **Agent Connections** connection of the
DeepSeek type: add one in Settings → Agent Connections with your DeepSeek API key,
then choose it for the node (for yourself, your team or the workspace). The node
reaches the DeepSeek API through the egress proxy, which writes the connection's key
into each request; the node's client carries only a placeholder key. A pipeline
started with no connection chosen for the node is refused with `TASK_AUTH_REQUIRED`
naming the node ("no connection chosen").

## Notes

### Pipes saved before connections

A pipe saved before connections existed still opens when it used the DeepSeek API:
the `apikey` and `serverbase` it stored are dropped when it is converted, with a
warning naming them. DeepSeek's API counts however its URL was written:
`api.deepseek.com` over https, with or without `:443`, or over plain http with no
port, bare or with `/v1` or `/beta`. (`http://api.deepseek.com:443` is not one of
them and is refused like another server.) A pipe that used one of the Ollama-served models (`deepseek-r1:1.5b` through
`deepseek-r1:671b`, and `deepseek-v3`) or their profiles is refused with "this node now
reaches only DeepSeek's API; for your own server use the OpenAI-compatible node with an
OpenAI-compatible connection". A server URL other than DeepSeek's API, a `${...}`
reference included, is refused with "this node now reaches only DeepSeek's API: remove
the serverbase to use DeepSeek's API, or for your own server use the OpenAI-compatible
node with an OpenAI-compatible connection": move that component to `llm_openai_api`. A
block left behind by an earlier selection (the Custom model's, after switching to a
cloud model) is never read, so it refuses nothing.

### Save-time validation

Saving the node checks its configuration against the schema and no longer test-calls
DeepSeek: a connection's key is tested in Agent Connections.

## Upstream docs

- [DeepSeek API documentation](https://platform.deepseek.com/docs)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `deepseek.profile` | `string` | **Model**<br/>Deepseek LLM model | `"cloud-reasoner"` |
| `model` | `string` | **Model**<br/>Deepseek model |  |

## Dependencies

- `openai`
- `langchain-openai`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_deepseek)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
