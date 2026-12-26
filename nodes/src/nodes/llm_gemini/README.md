# llm_gemini

A RocketRide LLM node that connects Google Gemini models to a pipeline.

## What it does

Connects Google Gemini models to your pipeline. Used primarily as an `llm` invoke
connection by agents and other nodes that need an LLM (`classType: llm`, capability
`invoke`). Can also be used directly via lanes: text arriving on the `questions` lane is
sent to the configured model and the generated text is emitted on the `answers` lane.

Uses the **google-genai** library (`genai.Client`) against the Gemini Developer API.
Prompts are sent with `client.models.generate_content` and the
plain text response is returned, with Gemini's finish reason as the answer's `stopReason`
(`STOP` is `end_turn`, `MAX_TOKENS` is `max_tokens`, a safety stop is `refusal`). Token counts for budgeting are estimated locally at
roughly 0.75 tokens per word: an approximation, not the model's native tokenizer.

A question may carry images, audio and video (items naming a file in the caller's `.tmp/`)
for a model that takes them: the file is read once and sent to Gemini as inline bytes
(`Part.from_bytes`) beside the question's text, with the system prompt as
`system_instruction`. A medium the call's model does not take is refused as
`invalid_request` before anything is read or sent. See [Media in a question](#media-in-a-question).

When you save the node configuration, it is checked against the node's schema. It no
longer sends a probe request to Gemini: a connection's key is tested in Agent
Connections.

## Lanes

| Lane in     | Lane out  | Description                                          |
| ----------- | --------- | ---------------------------------------------------- |
| `questions` | `answers` | Send a question directly, receive a generated answer |

## Configuration

Choose a model from the **Model** selector and choose a connection (see
Authentication). Each listed model
pins its model id, context window, and output limit, so most pipelines need no other
settings. The default is **Gemini Helium** (`models/gemini-helium`).

The model settings (the selector, a custom model id and its token limits) are per-call parameters: a pipeline can expose them in its `parameters` map, and each call then sends its own values to the same running node, which builds its client once from its connection and binds the call's values onto each request. A caller may choose the model and its limits; an LLM may not, through a tool call.

### Models

| Model | Model id | Context tokens | Output tokens |
| ----- | -------- | -------------- | ------------- |
| Gemini Helium **(default)** | `models/gemini-helium` | 1,048,576 | 65,536 |
| Gemini Neon | `models/gemini-4-neon` | 1,048,576 | 65,536 |
| Gemini Hydrogen | `models/gemini-4-hydrogen` | 1,048,576 | 65,536 |
| Gemini Carbon | `models/gemini-4-carbon` | 1,048,576 | 65,536 |
| Gemini 3.8 Flash | `models/gemini-3.8-flash` | 1,048,576 | 65,536 |
| Gemini 3.6 Flash | `models/gemini-3.6-flash` | 1,048,576 | 65,536 |
| Gemini 3.5 Flash-Lite | `models/gemini-3.5-flash-lite` | 1,048,576 | 65,536 |
| Gemini 2.5 Flash-Lite | `models/gemini-2.5-flash-lite` | 1,048,576 | 65,536 |
| Gemini Flash Latest | `models/gemini-flash-latest` | 1,048,576 | 65,536 |
| Gemini 3.7 Flash | `models/gemini-3.7-flash` | 1,048,576 | 65,536 |
| Gemini 3.5 Flash | `models/gemini-3.5-flash` | 1,048,576 | 65,536 |
| Gemini 3.1 Flash-Lite | `models/gemini-3.1-flash-lite` | 1,048,576 | 65,536 |
| Gemini 3.1 Flash-Lite Preview | `models/gemini-3.1-flash-lite-preview` | 1,048,576 | 65,536 |
| Gemini 3.1 Pro | `models/gemini-3.1-pro-preview` | 1,048,576 | 65,536 |
| Gemini 3.1 Pro Preview Custom Tools | `models/gemini-3.1-pro-preview-customtools` | 1,048,576 | 65,536 |
| Gemini 3 Flash | `models/gemini-3-flash-preview` | 1,048,576 | 65,536 |
| Gemini 3 Pro Preview | `models/gemini-3-pro-preview` | 1,048,576 | 65,536 |
| Gemini 2.5 Pro | `models/gemini-2.5-pro` | 1,048,576 | 65,536 |
| Gemini 2.5 Flash | `models/gemini-2.5-flash` | 1,048,576 | 65,535 |
| Gemini 2.0 Flash-Lite | `models/gemini-2.0-flash-lite` | 1,048,576 | 65,536 |
| Gemini 2.0 Flash | `models/gemini-2.0-flash` | 1,048,576 | 65,535 |
| Gemini Pro Latest | `models/gemini-pro-latest` | 1,048,576 | 65,536 |
| Custom model | _(user-specified)_ | editable | editable |

Gemini's image models (the **Nano Banana** models and the **Image Preview** models) are not offered here: they are the models of the **Gemini Images** node (`image_generate_gemini`), which returns the images they make. A pipeline whose Gemini node still names one of them is refused when it is validated (`"model" must be one of` this node's models); move that step to the Gemini Images node, or choose a text model here.

Deprecated models: `models/gemini-3.7-flash`, `models/gemini-3.5-flash`,
`models/gemini-3.1-flash-lite`, `models/gemini-3.1-flash-lite-preview`,
`models/gemini-3.1-pro-preview`, `models/gemini-3.1-pro-preview-customtools`,
`models/gemini-3-flash-preview`, `models/gemini-3-pro-preview`,
`models/gemini-2.5-pro`, `models/gemini-2.5-flash`, `models/gemini-2.0-flash-lite`,
`models/gemini-2.0-flash` and `models/gemini-pro-latest`. The settings form does
not offer them for a new choice. A pipeline that already uses one keeps it, and
the form shows it marked deprecated. Move such pipelines to a current model, for
example `models/gemini-helium` or `models/gemini-4-neon` in place of the 3 and 3.1
Pro models, `models/gemini-3.8-flash` in place of the 2.0, 2.5, 3, 3.5 and 3.7
Flash models, or `models/gemini-3.5-flash-lite` in place of the older Flash-Lite
models.

### Custom model

Select **Custom model** to enter a Gemini model id such as `models/gemini-3.6-flash`,
its combined input and output token limit, and its output token limit. The custom
defaults are 1,114,112 total tokens and 65,536 output tokens; set both to the actual
limits of the model you select. A custom model takes text only.

### Media in a question

Each model's branch names the media it takes (its `mediaInput` constant). Images, audio
and video are named only where Google's model pages state them as inputs: Gemini Helium,
Neon, Hydrogen and Carbon, Gemini 3.8 and 3.6 Flash, and Gemini 3.5 and 2.5 Flash-Lite
("Inputs: Text, Image, Video, Audio, and PDF" or the like, aistudio.google.com/docs/models).
Gemini Flash Latest (an alias whose inputs Google does not state), the deprecated models
and a custom model take text only. Media is sent inline, so a question's files may come to
at most 14,000,000 bytes in all: Google limits a request with inline data to 20 MB in all,
base64 included, and states no limit of one file. A question over it is refused as
`invalid_request` before the file that takes it over is read.

## Authentication

The node has no `apikey` field and holds no key. Its service declares a `google`
credential in its **API key** credential mode, so the key is the Gemini API key held
by an **Agent Connections** connection of the **Google** type in that mode: add one in
Settings → Agent Connections, choose **API key** as its credential and enter your Gemini
API key (create it in Google AI Studio), then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes its default name, `Google API key` (the type's standard name then the title of the one mode this node takes), when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node fetches its key when the pipeline starts.
The node takes only the API key mode: a Google connection in another mode (signed in
as a user, or a service account) is refused when the pipeline starts.
A pipeline started while the node names no connection is refused with `TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one").

Vertex AI is not used by this node; it targets the Gemini Developer API only.

## Notes

### Running the tests

The node ships a `test` block in `services.json` that runs against a local test server
with a mocked `google.genai`, so no real API key is required. Set `RR_MOCK` to
`nodes/test/mocks`; the test sends "What is 2+2?" on `questions` (model
`models/gemini-3.5-flash-lite`) and expects `answers` to contain "Mock LLM response". Its
`connection` is the Google connection, in API key mode, the test adds to the keyring
and chooses for the node, with a dummy key.

The unit tests under `nodes/test/llm_gemini` run the chat on a fake client: the token
counters, the image models' move to the Gemini Images node, the environment, and media in
a question (an image sent as inline bytes and read once, a kind the model does not take
refused with nothing sent, media over Google's request total refused before the last file
is read, a reply with no text answered with the node's own sentence, and the stop reason
on both paths).

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>Gemini LLM model<br/>One of: `models/gemini-helium`, `models/gemini-nano-banana-3`, `models/gemini-4-neon`, `models/gemini-4-hydrogen`, `models/gemini-4-carbon`, `models/gemini-nano-banana-2.1`, `models/gemini-3.8-flash`, `models/gemini-3.6-flash`, `models/gemini-3.5-flash-lite`, `models/gemini-3.1-flash-lite-image`, `models/gemini-3-pro-image`, `models/gemini-2.5-flash-lite`, `models/gemini-flash-latest`, `models/gemini-3.7-flash`, `models/gemini-3.1-flash-image`, `models/gemini-3.5-flash`, `models/gemini-3.1-flash-lite`, `models/gemini-3.1-flash-lite-preview`, `models/gemini-3.1-flash-image-preview`, `models/gemini-3.1-pro-preview`, `models/gemini-3.1-pro-preview-customtools`, `models/gemini-3-flash-preview`, `models/gemini-3-pro-image-preview`, `models/gemini-3-pro-preview`, `models/gemini-2.5-flash-image`, `models/gemini-2.5-pro`, `models/gemini-2.5-flash`, `models/gemini-2.0-flash-lite`, `models/gemini-2.0-flash`, `models/gemini-pro-latest`, `custom` | `"models/gemini-helium"` |
| `custom.customModel` | `string` | **Model id**<br/>Model id exactly as the provider names it |  |
| `custom.modelTotalTokens` | `number` | **Total Tokens**<br/>Maximum number of input + output tokens | `1114112` |
| `custom.modelOutputTokens` | `integer` | **Output Tokens**<br/>Maximum number of output tokens | `65536` |

## Dependencies

- `google-genai` `>=2,<3`
- `google-api-core`
- `google-auth`
- `googleapis-common-protos`
- `proto-plus`
- `protobuf`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/llm_gemini)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
