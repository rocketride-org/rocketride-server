# llm_bedrock

A RocketRide LLM node that connects Amazon Bedrock-hosted foundation models to a pipeline.

## What it does

Provides an `llm` invoke connection backed by Amazon Bedrock. It is used primarily by
agents and other nodes that need an LLM, and can also be wired directly via lanes:
text arriving on the `questions` lane is answered on the `answers` lane.

Uses **langchain-aws (`ChatBedrock`, and `ChatBedrockConverse` for Nova and for a non-Anthropic ARN)** on top of **boto3 / botocore**. The chat client is
created once per pipeline run with a fixed `temperature` of `0`, except for the Claude
models from 4.7 on, which refuse any temperature but their own and are sent none (their
entries pin `fixedTemperature`); the output token cap is taken from the model's
configured output-token limit. Token counts are estimated at
about four characters a token, so no tokenizer package is needed. The estimate feeds
the size warnings and nodes that cut documents to fit the model (such as
`summarization` and `preprocessor_llm`); text that packs more tokens into fewer
characters, such as code, may count low.

The node prepends a cross-region inference prefix to the model ID. Each current listed
model names the profiles AWS offers it through (`inferenceProfiles` in `services.json`),
and the node picks the one of the AWS connection's Region's geography: `us.` for `us-*` and
`ca-*` regions, `eu.` for `eu-*`, `jp.` (else `apac.`) for Tokyo and Osaka, `au.` (else
`apac.`) for Sydney and Melbourne, and `apac.` for the other `ap-*` regions (for example,
`amazon.nova-2-lite-v1:0` becomes `jp.amazon.nova-2-lite-v1:0` in `ap-northeast-1`). A
model with no profile there is refused before anything is sent, in a sentence naming the
profiles it does have; the node never chooses `global.`, which routes a request anywhere
in the world: enter `global.<model id>` as a Custom model to use it. A retired model and a
Custom model keep the region's first letters' prefix: `eu.` for `eu*` regions, `apac.` for
`ap*` regions, and `us.` otherwise. A model ID that is an ARN, or
already names an inference profile (`us.`, `us-gov.`, `eu.`, `apac.`, `jp.`, `au.`,
`ca.` or `global.`), is called as given, never prefixed a second time.

Saving the node checks only its settings (the model ID's shape and the token limits)
and never calls AWS. Credential, model and region problems show on the pipeline's
first call to the model.

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector. Each listed model pins its model ID
and context limit; most pipelines do not need to edit those values. The default is
**Nova 2 Lite** (`amazon.nova-2-lite-v1:0`). The AWS Region the model is called in is
not a node setting: it is the **Region** of the node's AWS connection (see
Authentication), so one published pipeline calls each caller's models in that caller's
own Region. Choose a model that Bedrock serves in it.

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from the connection's key, secret and Region and keeps one model object per model and output limit a call asks for. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Claude Fable 5.2 | `anthropic.claude-fable-5-2` | 1,000,000 | 128,000 |
| Claude Haiku 5.5 | `anthropic.claude-haiku-5-5` | 1,000,000 | 128,000 |
| Claude Sonnet 5.5 | `anthropic.claude-sonnet-5-5` | 1,000,000 | 128,000 |
| Claude Opus 5.5 | `anthropic.claude-opus-5-5` | 1,000,000 | 128,000 |
| Claude Fable 5.1 | `anthropic.claude-fable-5-1` | 1,000,000 | 128,000 |
| Claude Opus 5 | `anthropic.claude-opus-5` | 1,000,000 | 128,000 |
| Claude Sonnet 5 | `anthropic.claude-sonnet-5` | 1,000,000 | 128,000 |
| Nova 2 Lite **(default)** | `amazon.nova-2-lite-v1:0` | 1,000,000 | — |
| Nova Pro | `amazon.nova-pro-v1:0` | 300,000 | — |
| Nova Micro | `amazon.nova-micro-v1:0` | 128,000 | — |
| Claude Opus 4.5 | `anthropic.claude-opus-4-5-20251101-v1:0` | 200,000 | — |
| Claude Haiku 4.5 | `anthropic.claude-haiku-4-5-20251001-v1:0` | 200,000 | — |
| Claude Sonnet 4.5 | `anthropic.claude-sonnet-4-5-20250929-v1:0` | 200,000 | — |
| Llama 4 Scout 17B Instruct | `meta.llama4-scout-17b-instruct-v1:0` | 3,500,000 | — |
| Llama 4 Maverick 17B Instruct | `meta.llama4-maverick-17b-instruct-v1:0` | 1,000,000 | — |
| Claude Sonnet 3.7 | `anthropic.claude-3-7-sonnet-20250219-v1:0` | 200,000 | — |
| Llama 3.3 70B Instruct | `meta.llama3-3-70b-instruct-v1:0` | 128,000 | — |
| Llama 3.2 1B Instruct | `meta.llama3-2-1b-instruct-v1:0` | 128,000 | — |
| Llama 3.2 3B Instruct | `meta.llama3-2-3b-instruct-v1:0` | 128,000 | — |
| Llama 3.2 11B Instruct | `meta.llama3-2-11b-instruct-v1:0` | 128,000 | — |
| Llama 3.2 90B Instruct | `meta.llama3-2-90b-instruct-v1:0` | 128,000 | — |
| Jamba 1.5 Large | `ai21.jamba-1-5-large-v1:0` | 256,000 | — |
| Jamba 1.5 Mini | `ai21.jamba-1-5-mini-v1:0` | 256,000 | — |
| Command R+ | `cohere.command-r-plus-v1:0` | 128,000 | — |
| Command R | `cohere.command-r-v1:0` | 128,000 | — |
| Llama 3.1 8B Instruct | `meta.llama3-1-8b-instruct-v1:0` | 128,000 | — |
| Llama 3.1 70B Instruct | `meta.llama3-1-70b-instruct-v1:0` | 128,000 | — |
| Custom model | _(user-specified)_ | editable | editable |

The Claude 5 and Fable models always think, and their thinking counts against the output
limit, so they pin their whole output window (128,000 tokens). The other listed models pin
no output limit, so their replies are capped at the node's default of 4,096 tokens.

Deprecated models: `anthropic.claude-opus-4-5-20251101-v1:0`,
`anthropic.claude-haiku-4-5-20251001-v1:0`, `anthropic.claude-sonnet-4-5-20250929-v1:0`,
`meta.llama4-scout-17b-instruct-v1:0`, `meta.llama4-maverick-17b-instruct-v1:0`,
`anthropic.claude-3-7-sonnet-20250219-v1:0`, `meta.llama3-3-70b-instruct-v1:0`,
`meta.llama3-2-1b-instruct-v1:0`, `meta.llama3-2-3b-instruct-v1:0`,
`meta.llama3-2-11b-instruct-v1:0`, `meta.llama3-2-90b-instruct-v1:0`,
`ai21.jamba-1-5-large-v1:0`, `ai21.jamba-1-5-mini-v1:0`, `cohere.command-r-plus-v1:0`,
`cohere.command-r-v1:0`, `meta.llama3-1-8b-instruct-v1:0` and
`meta.llama3-1-70b-instruct-v1:0`. The settings form does not offer them for a new
choice. A pipeline that already uses one keeps it, and the form shows it marked
deprecated. Move such pipelines to a current model, for example
`amazon.nova-2-lite-v1:0` in place of a Llama model, `anthropic.claude-sonnet-5-5` in
place of `anthropic.claude-sonnet-4-5-20250929-v1:0`, `anthropic.claude-opus-5-5` in
place of `anthropic.claude-opus-4-5-20251101-v1:0`, or `anthropic.claude-haiku-5-5` in
place of `anthropic.claude-haiku-4-5-20251001-v1:0`.

### Custom model

Select **Custom model** to use a Bedrock model not listed above. Provide its full
provider-prefixed model ID (for example,
`anthropic.claude-3-7-sonnet-20250219-v1:0`), plus the model's total token limit
(256,000 by default) and its output limit (4,096 when left empty; raise it for models
that reason before answering). Bare model names without a provider prefix produce a
save-time warning. The save-time check also accepts an ARN for a custom or provisioned
model, which reaches Bedrock unchanged, as does an ID that already names an inference
profile.

An ARN (a provisioned, custom or imported model, or an application inference profile)
does not say whose model it is, and Bedrock words each provider's request and reply
its own way, so a model given as an ARN also needs its **Model provider**: Anthropic,
Amazon, Cohere, DeepSeek, Meta, Mistral AI, OpenAI, Qwen or Writer. Saving the node with
an ARN and no provider produces a warning, and a call on it is refused before anything
is sent. For a model ID that names its provider (`anthropic.claude-...`,
`us.meta.llama...`) the setting is not read.

An Anthropic ARN is called through InvokeModel, like every Claude. An ARN of any other
provider is called through Bedrock's **Converse API**, which words one request and reply
for every model: an ARN does not say which of a provider's models it is, and InvokeModel
words each model's prompt its own way (a Llama 2 template is not a Llama 3 one, a Command
body is not a Command R one). Converse streams replies for most models; a Llama or
Mistral model streams text but answers a tool call in one piece, and a model whose ARN
does not name it (a provisioned or custom model of Amazon, Cohere, DeepSeek, OpenAI, Qwen
or Writer) answers in one piece. For an application inference profile of any provider,
Anthropic included, langchain-aws first asks Bedrock which model the profile fronts
(`bedrock:GetInferenceProfile`). An imported model (`...:imported-model/...`) with OpenAI as
its provider, an imported GPT-OSS, is not supported yet: it takes an OpenAI chat-completions
body that the node does not send. Saving warns, and a call on it is refused before anything
is sent; choose another model that Bedrock serves in the AWS connection's Region. Prompt caching (below) marks an ARN only
when the ARN itself names a model that caches (`...:foundation-model/anthropic.claude-...`):
the provider alone does not say which Claude a provisioned or custom model is, and a
Claude 3 without caching would refuse the marker. See the
[Bedrock model IDs reference](https://docs.aws.amazon.com/bedrock/latest/userguide/model-ids.html)
for available identifiers.

### Prompt caching

Claude models on Bedrock can reuse the start of a prompt they have already read, at
a tenth of the input price. Bedrock does this on its own, but only as best effort;
a `cache_control` marker makes that start eligible on every call. When a question sets
`cachePrefix` (the RocketRide Wave agent does on every planning call), the node splits
the prompt into two text blocks: the start that stays the same between calls (role,
instructions, examples, history), marked for caching, and the rest (context,
documents, goals, questions). The model reads the same text either way. Questions
without the flag are sent as one block, as before.

The marker goes only to Claude models that support it: every Claude from 4 on, Claude
3.7 Sonnet and Claude 3.5 Haiku. Bedrock rejects it for the older Claude models, so
they, and models from other providers, get the plain prompt. A prefix shorter than
the model's minimum (from 512 to 4,096 tokens depending on the model; see
[the Bedrock prompt caching guide](https://docs.aws.amazon.com/bedrock/latest/userguide/prompt-caching.html))
is simply not cached, at no extra cost. Nova caches repeated prompt starts on its own
(best effort) and gets no marker.

Cache reads and writes are metered separately from fresh input tokens.

## Authentication

The node signs with an **AWS** connection (Settings > Agent Connections >
Add connection > AWS), named in the node's settings (`"connection": "AWS"`): an AWS access
key ID and secret access key with permission to invoke the chosen Bedrock model, for
temporary credentials from AWS STS their **Session token**, and the **Region** the
requests go to (`us-east-1` unless you choose another; a Region AWS marks opt-in must be
enabled for the account first). One AWS connection serves every node that takes an AWS
access key. The node fetches the connection when the pipeline starts and passes the keys
and the Region directly to the Bedrock client; the model is the node's setting. A
connection with no Region is refused when the pipeline starts: the node never takes the
host's `AWS_REGION` or `AWS_DEFAULT_REGION`. A pipeline saved before the Region moved to
the connection, which still stores `region` in the node's settings, is refused as naming
an unknown setting: remove it and set the Region on the connection.

The IAM actions are the same whichever API a model is called through: `bedrock:InvokeModel`
covers InvokeModel and Converse, and `bedrock:InvokeModelWithResponseStream` covers the
streamed InvokeModel and ConverseStream. Grant both on the model (or its ARN): Bedrock has
no separate Converse action. For an inference profile (a cross-region `us.`/`eu.`/`apac.` id
or an application inference profile), grant both on the profile and on the foundation model
in each Region the profile routes to: Bedrock checks both. An application inference profile,
of any provider, also needs `bedrock:GetInferenceProfile` on the profile (see Custom model).

Saving the node does not call AWS, so the keys, the Region and the model are first
tried when the pipeline runs and calls the model; a failure is reported then. One
gotcha: Bedrock returns a `ValidationException` (HTTP 400) when the connection's
**Region** does not match your account or model availability, while incorrect keys
surface as different error types. If the first run reports a `ValidationException`,
verify the connection's Region first.

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>LLM model<br/>One of: `anthropic.claude-fable-5-2`, `anthropic.claude-haiku-5-5`, `anthropic.claude-sonnet-5-5`, `anthropic.claude-opus-5-5`, `anthropic.claude-fable-5-1`, `anthropic.claude-opus-5`, `anthropic.claude-sonnet-5`, `amazon.nova-2-lite-v1:0`, `amazon.nova-pro-v1:0`, `amazon.nova-micro-v1:0`, `anthropic.claude-opus-4-5-20251101-v1:0`, `anthropic.claude-haiku-4-5-20251001-v1:0`, `anthropic.claude-sonnet-4-5-20250929-v1:0`, `meta.llama4-scout-17b-instruct-v1:0`, `meta.llama4-maverick-17b-instruct-v1:0`, `anthropic.claude-3-7-sonnet-20250219-v1:0`, `meta.llama3-3-70b-instruct-v1:0`, `meta.llama3-2-1b-instruct-v1:0`, `meta.llama3-2-3b-instruct-v1:0`, `meta.llama3-2-11b-instruct-v1:0`, `meta.llama3-2-90b-instruct-v1:0`, `ai21.jamba-1-5-large-v1:0`, `ai21.jamba-1-5-mini-v1:0`, `cohere.command-r-plus-v1:0`, `cohere.command-r-v1:0`, `meta.llama3-1-8b-instruct-v1:0`, `meta.llama3-1-70b-instruct-v1:0`, `custom` | `"amazon.nova-2-lite-v1:0"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelProvider` | `string` | **Model provider**<br/>For a model id that is an ARN only: whose model it is. A model id such as anthropic.claude-... names its provider itself. |  |
| `custom.modelTotalTokens` | `number` | **Tokens**<br/>Total Tokens | `256000` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. |  |

## Dependencies

- `langchain-aws`
- `langchain-core`
- `langchain`
- `packaging`
- `boto3` `>=1.43.64`
- `botocore` `>=1.43.64`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_bedrock)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
