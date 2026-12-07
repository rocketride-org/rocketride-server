# llm_anthropic

A RocketRide LLM node that connects Anthropic's Claude models to your pipeline.

## About Anthropic

Anthropic is an AI safety company and the maker of the Claude family of large
language models. Claude models are widely used for reasoning, long-context
analysis, conversational AI, and code generation.

## What it does

Connects Anthropic's Claude models to your pipeline. Used primarily as an `llm`
invoke connection by agents, vector stores, database nodes, and other nodes that
need an LLM (`classType: ["llm"]`, capability `invoke`). Can also be used directly
in a pipeline via lanes.

Built on **langchain-anthropic** (`ChatAnthropic`) and the **anthropic** SDK,
reaching Anthropic directly. The configured `modelOutputTokens` is passed to
the model as `max_tokens`. Token counts for budgeting are estimated at roughly
4 characters per token.

## Example pipelines

**Direct question answering**

`chat → llm_anthropic → response_answers`

<div align="center">

![The Anthropic node on the canvas between a chat source and an answers response](example.png)

[![Download example.pipe](https://img.shields.io/badge/example.pipe-Download-41b6e6?style=for-the-badge)](example.pipe)

</div>

Questions arrive from chat and Claude's answers stream to the answers
response.

**LLM for an agent**

`webhook → agent_rocketride → response`, with this node connected to the
agent's `llm` channel. The agent uses Claude for its reasoning and tool
calling; swap models to trade cost against capability without touching the
pipeline.

**SQL generation for a database node**

`webhook → db_postgres → response`, with this node on the database node's
`llm` channel. Claude translates natural-language questions into SQL that the
database node validates and executes.

## Lanes

| Lane in     | Lane out  | Description                                           |
| ----------- | --------- | ----------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer  |

## Configuration

Choose a model from the **Model** selector and choose a connection (see
Authentication) — that is the whole configuration for most pipelines. Each listed model pins its model id,
context window, and output limit. The default is **Claude Sonnet 4.6**
(`claude-sonnet-4-6`).

The model settings (the selector, a custom model id and its token limits) and extended thinking are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits and turn thinking on; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Claude Sonnet 4.6 **(default)** | `claude-sonnet-4-6` | 1,000,000 | 128,000 |
| Claude Opus 4.6 | `claude-opus-4-6` | 1,000,000 | 128,000 |
| Claude Haiku 4.5 | `claude-haiku-4-5` | 200,000 | 64,000 |
| Claude Sonnet 4.5 | `claude-sonnet-4-5` | 1,000,000 | 64,000 |
| Claude Opus 4.5 | `claude-opus-4-5` | 200,000 | 64,000 |
| Anthropic: Claude Opus 4.7 | `claude-opus-4-7` | 1,000,000 | 128,000 |
| Anthropic: Claude 3 Haiku | `claude-3-haiku` | 200,000 | 4,096 |
| Anthropic: Claude Fable 5 | `claude-fable-5` | 1,000,000 | 128,000 |
| Anthropic: Claude Fable Latest | `claude-fable-latest` | 1,000,000 | 128,000 |
| Anthropic: Claude Opus 4 | `claude-opus-4` | 200,000 | 32,000 |
| Anthropic: Claude Opus 4.1 (deprecated) | `claude-opus-4-1` | 200,000 | 32,000 |
| Anthropic: Claude Opus 4.8 | `claude-opus-4-8` | 1,000,000 | 128,000 |
| Anthropic: Claude Opus Latest | `claude-opus-latest` | 1,000,000 | 128,000 |
| Anthropic: Claude Sonnet 4 | `claude-sonnet-4` | 1,000,000 | 64,000 |
| Anthropic: Claude Sonnet 5 | `claude-sonnet-5` | 1,000,000 | 128,000 |
| Anthropic Claude Sonnet Latest | `claude-sonnet-latest` | 1,000,000 | 128,000 |
| Claude Opus 5.5 | `claude-opus-5-5` | 1,000,000 | 128,000 |
| Claude Sonnet 5.5 | `claude-sonnet-5-5` | 1,000,000 | 128,000 |
| Claude Haiku 5.5 | `claude-haiku-5-5` | 1,000,000 | 128,000 |
| Claude Opus 5 | `claude-opus-5` | 1,000,000 | 128,000 |
| Anthropic: Claude Fable 5.1 | `claude-fable-5-1` | 1,000,000 | 128,000 |
| Custom model | _(user-specified)_ | editable | editable |

The `*-latest` models track Anthropic's current model aliases and update as
Anthropic promotes new versions; pin a specific model when reproducibility
matters. Models marked **(deprecated)** remain selectable for existing pipelines;
move new pipelines to a current model.

### Custom model

Select **Custom model** to enter an Anthropic model id, its total token limit,
and its output limit (`modelOutputTokens`, the reply limit, at least 1,024;
extended thinking counts against it). The custom defaults are 200,000 total
tokens and 128,000 output tokens; set both to the actual limits of the model you
enter.

### Extended thinking

The `extendedThinking` toggle (off by default) requests the model's reasoning
stream. Two switches must both be on for thinking to activate: the selected
model's `reasoning` flag (pinned per model in `services.json`; Claude 3 Haiku and
the Custom model carry none) and this node's toggle. It affects the interactive
streaming path only — the agent / `expectJson` path never requests thinking.
Provider-correct parameters are chosen by model; see Notes for the exact
per-model behavior.

## Authentication

The node has no `apikey` field and holds no key. Its service declares an
`anthropic` credential, so the key is the one held by an **Agent Connections**
connection of the Anthropic type: add one in Settings → Agent Connections with
your Anthropic API key, then choose it for the node (for yourself, your team or
the workspace). The node fetches its key when the pipeline starts.
A pipeline started with no connection chosen for the node is
refused with `TASK_AUTH_REQUIRED` naming the node ("no connection chosen"). A
pipe saved before connections existed still opens: the `apikey` it stored is
dropped when it is converted.

The node does not read `ANTHROPIC_API_KEY` or any other environment variable
itself. To keep the key out of the pipeline file, write a placeholder in
`apikey`. The engine fills `${ROCKETRIDE_<name>}` placeholders when the run
starts, from variables whose names start with `ROCKETRIDE_`: the engine's
environment, the saved org, team and user variables on RocketRide Cloud, and
the `ROCKETRIDE_*` variables the SDK sends from the client's environment (these
win). Any other name is replaced with `<REDACTED>`. The examples use
`ROCKETRIDE_ANTHROPIC_KEY`; it is a naming convention, not a variable the
engine looks for. The config is keyed by profile, as in this node's
`example.pipe`:

```json
"config": {
  "profile": "claude-sonnet-4-6",
  "claude-sonnet-4-6": {
    "apikey": "${ROCKETRIDE_ANTHROPIC_KEY}"
  }
}
```

The key sits in the block named after the active profile. An `apikey` written
at the top level of `config` is also read, and wins if both are set.

This applies to engines that read the model key from the pipeline. Where the
engine takes the key from a connection instead, leave `apikey` out and choose a
connection for the node in Settings > Agent Connections.

## Notes

### Extended thinking parameters by model

Routing prefixes such as `openrouter/anthropic/` are stripped before matching.

| Model                                  | Thinking parameters sent                                                                                                                                                                                                                      |
| -------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Legacy Claude 3 / 3.5 Haiku            | None. Those models have no extended thinking; sending parameters would return a 400. Haiku 4.5 is not excluded and follows the legacy row below.                                                                                               |
| Legacy models (Claude 3.x _except_ Claude 3 / 3.5 Haiku, plus 4.0, 4.1, 4.5 incl. Haiku 4.5, 4.6, Mythos Preview) | `thinking: {type: "enabled", budget_tokens: N}` plus the `interleaved-thinking-2025-05-14` beta header, where `N` is half the output-token limit (minimum 2,048, always below `max_tokens`). Skipped entirely if the output window is too small for a valid budget. |
| All other Claude models (`claude-opus-4-7`, `claude-opus-4-8`, and the Claude 5 family — `claude-sonnet-5`, `claude-opus-5`, `claude-fable-5`, `claude-mythos-5` — plus any future model) | `thinking: {type: "adaptive", display: "summarized"}` (adaptive thinking). Claude 4.7+ rejects the legacy `enabled` + `budget_tokens` shape with an HTTP 400, so the legacy models are an explicit allowlist and unknown or future models default to adaptive. |

The legacy list matches whole model ids, after `-YYYYMMDD` dated and `-fast`
deployment suffixes are stripped — never an open-ended prefix — so a future id
such as `claude-sonnet-4-50` is not mistaken for `claude-sonnet-4-5`.

When thinking is actually enabled, responses are streamed through the native
Anthropic Messages API handler (`ai.common.llm_native_stream`, provider
`anthropic`) so that thinking deltas (which LangChain drops) are preserved and
forwarded on the `thinking` SSE lane. Non-reasoning models stay on the default
LangChain streaming path.

### Prompt caching

Anthropic reuses a prompt only up to an explicit `cache_control` marker. When a question sets `cachePrefix` (the RocketRide Wave agent does on every planning call), the node splits the prompt into two text blocks: the start that stays the same between calls (role, instructions, examples, history), marked for caching, and the rest (context, documents, goals, questions). The model reads the same text either way. Questions without the flag are sent as one block, as before. Cache writes and reads are metered separately from fresh input tokens.

### Save-time validation

When the node configuration is saved, a lightweight validation pass checks it
against the node's schema and that `modelTotalTokens` (custom model) is greater
than 0. It no longer sends a probe request to Anthropic: a connection's key is
tested in Agent Connections.

## Upstream docs

- [Anthropic API documentation](https://docs.anthropic.com/en/api)

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `anthropic.profile` | `string` | **Model**<br/>LLM model | `"claude-sonnet-4-6"` |
| `extendedThinking` | `boolean` | **Extended thinking**<br/>Enable Anthropic extended thinking (reasoning) for this node. Off by default. Applies to reasoning-capable models on the interactive chat path. | `false` |
| `model` | `string` | **Model**<br/>Anthropic model |  |
| `modelOutputTokens` | `integer` | **Output Tokens**<br/>Most tokens the model may write in one reply (at least 1,024). Leave it empty to keep the node's default. Reasoning models count their thinking against this limit: set it well above the reply you expect, or they can spend it all thinking and return nothing. It cannot exceed Tokens; a larger value is lowered to it. |  |
| `modelTotalTokens` | `number` | **Tokens**<br/>Total Tokens |  |

## Dependencies

- `langchain-anthropic`
- `anthropic`
- `langchain-core`
- `langchain`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_anthropic)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
