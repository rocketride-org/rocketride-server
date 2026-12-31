# cloud_tts

A RocketRide audio node with OpenAI, ElevenLabs, and Rime registrations that converts text into MP3 audio. Pick it when pipeline text, documents, questions, or answers should be spoken through one of these cloud text-to-speech APIs.

## About OpenAI, ElevenLabs, and Rime

OpenAI, ElevenLabs, and Rime each publish a cloud text-to-speech API. This directory implements all three as separate registrations over one shared RocketRide engine, which selects the vendor from the node logical type and sends synthesis requests over HTTPS.

## What it does

Accepts content on any of four lanes, turns the resulting text into speech through the selected cloud vendor, and writes the returned MP3 bytes to `audio`. Choose the OpenAI registration for the OpenAI text-to-speech API, the ElevenLabs registration for the ElevenLabs text-to-speech API, or the Rime registration for the Rime text-to-speech API; their lane wiring is identical, while their model, voice, and connection are separate. Unlike a local TTS node, this node makes an HTTPS request to the vendor and needs a connection of the vendor's type before it can start.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `text` | `audio` | Synthesize non-empty text input as MP3 audio. |
| `documents` | `audio` | Join eligible document page content, then synthesize it as MP3 audio. |
| `questions` | `audio` | Join the question text entries, then synthesize them as MP3 audio. |
| `answers` | `audio` | Read answer text, then synthesize it as MP3 audio. |

## Profiles

The directory registers three providers and each keeps its own default: the
OpenAI service defaults to **GPT-4o mini TTS**
(`gpt-4o-mini-tts`), the ElevenLabs service to **Eleven Multilingual v2**
(`eleven_multilingual_v2`), and the Rime service to **Coda** (`coda`). All
three are marked below; which one applies depends on the service you added to
the pipeline.

| Profile | Vendor model | Default voice |
| --- | --- | --- |
| GPT-4o mini TTS **(default)** | `gpt-4o-mini-tts` | `alloy` |
| TTS-1 | `tts-1` | `alloy` |
| TTS-1 HD | `tts-1-hd` | `alloy` |
| Eleven v3 | `eleven_v3` | `OZ0L6eISlOejga3XjDFt` |
| Eleven Flash v2.5 | `eleven_flash_v2_5` | `OZ0L6eISlOejga3XjDFt` |
| Eleven Multilingual v2 **(default)** | `eleven_multilingual_v2` | `OZ0L6eISlOejga3XjDFt` |
| Turbo v2.5 | `eleven_turbo_v2_5` | `OZ0L6eISlOejga3XjDFt` |
| Coda **(default)** | `coda` | `astra` |
| Mist v3 | `mistv3` | `astra` |
| Arcana | `arcana` | `astra` |
| Mist v2 | `mistv2` | `astra` |

Deprecated models: `tts-1`, `tts-1-hd`, `eleven_turbo_v2_5`, `arcana` and
`mistv2`. The settings form does not offer them for a new choice. A pipeline
that already uses one keeps it, and the form shows it marked deprecated. Move
such pipelines to a current model, for example `gpt-4o-mini-tts` in place of
`tts-1`, `eleven_flash_v2_5` in place of `eleven_turbo_v2_5`, `coda` in place
of `arcana`, or `mistv3` in place of `mistv2`.

## Configuration

Select the registration first, then choose a model profile and a compatible voice for that vendor. The shared engine reads `model` and `voice` from the selected configuration and falls back to its vendor-specific default model and voice only when those values are blank.

| Registration | Node | Endpoint | Connection type |
| --- | --- | --- | --- |
| `services.tts_openai.json` | OpenAI TTS | `api.openai.com/v1/audio/speech` | `openai` |
| `services.tts_elevenlabs.json` | ElevenLabs TTS | `api.elevenlabs.io/v1/text-to-speech/{voice}` | `elevenlabs` |
| `services.tts_rime.json` | Rime TTS | `users.rime.ai/v1/rime-tts` | `rime` |

The per-vendor HTTPS call lives in `openai_tts.py`, `elevenlabs_tts.py`, and `rime_tts.py`; each returns MP3 bytes.

### OpenAI model and voice

The OpenAI registration offers the `gpt-4o-mini-tts`, `tts-1`, and `tts-1-hd` profiles, defaulting to `gpt-4o-mini-tts` with `alloy`. Choose a profile to change the `model` sent to OpenAI; choose a voice from the OpenAI voice list to change the `voice` in that request. The `marin` and `cedar` voice choices require a GPT-4o TTS model according to the field metadata, so do not pair them with a non-GPT-4o profile.

### ElevenLabs model and voice

The ElevenLabs registration offers the `eleven_v3`, `eleven_flash_v2_5`, `eleven_multilingual_v2` and `eleven_turbo_v2_5` profiles, defaulting to `eleven_multilingual_v2` with the `OZ0L6eISlOejga3XjDFt` voice ID. Select a profile to change the `model_id` sent to ElevenLabs and a listed voice ID to change the voice placed in the request URL. Keep the model and voice within the ElevenLabs registration: the engine dispatches only from the registration's logical type and does not translate settings between vendors.

The older premade voices (Rachel, Domi, Sarah, Antoni, Elli, Josh, Arnold, Adam and Sam) are deprecated. ElevenLabs ends its Default voices on [December 31, 2026](https://elevenlabs.io/docs/overview/capabilities/voices). The settings form does not offer the old voices for a new choice, and a pipeline that already uses one keeps it, so move it to a listed voice. The listed voices come from the ElevenLabs Voice Library, which needs a paid ElevenLabs plan for API use.

### Rime model and Speaker

The Rime registration offers the `coda`, `mistv3`, `arcana`, and `mistv2` profiles, defaulting to `coda` with the `astra` speaker. Rime speakers are model-specific, so each Rime profile carries its own `tts_rime.<model>.voice` enum and all of them merge under `voice` for the shared engine. Select a profile to change the `model` sent to Rime, then pick a speaker from that profile's own list; `astra` is valid across all four shipped models.

## Authentication

The node has no `apikey` field and holds no key. Each registration's service declares
its vendor's credential (`openai`, `elevenlabs` or `rime`), so the key is the one held by
an **Agent Connections** connection of that type: add one in Settings → Agent Connections
with the vendor's API key, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node fetches its key when the pipeline starts. A pipeline started while the node names no connection is refused with
`TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one").

The built-in live test cases run only when `ROCKETRIDE_TTS_OPENAI_KEY`,
`ROCKETRIDE_TTS_ELEVENLABS_KEY` or `ROCKETRIDE_TTS_RIME_KEY` is set: each test's
connection is the one it adds to the keyring and chooses for the node, with that key.

## Notes

### Input handling and output

Whitespace-only input produces no audio request. Documents are converted by joining `page_content` from entries that have content and are not `Image`, `Audio`, or `Video`; questions are joined from their question text, and answers use `getText()` when available. Every successful vendor response is written as one `audio/mpeg` clip with a begin/write/end sequence; this node does not split an input into multiple synthesis calls.

### Per-request input caps

Each record is sent to the vendor in a single request, so the vendor's per-request input cap applies to the whole record: OpenAI roughly 4096 characters, ElevenLabs roughly 5000, and Rime 1,000 for every model, `arcana` included (Rime serves `arcana` requests with Coda since it retired Arcana). Split long inputs upstream with a chunker node before this node; one record over the cap fails that record. The node checks the cap itself and fails the record with the character count, the limit, and what to do about it, because the vendor would otherwise return a bare `400` that never mentions length. Rime's cap is four to five times lower than the others, so a pipeline that worked on OpenAI can hit it simply by switching vendor.

### Request failures

Each vendor request has a 120-second HTTP timeout and raises for a non-success HTTP status. The whole MP3 clip is read from the response before it is written; the node does not stream audio. The lane handler logs a `Cloud TTS synthesis failed` warning and re-raises the exception, so a failed request does not emit a partial audio clip.

### What it says about a stream it sends

A media stream carries a description on its `BEGIN`: one JSON object, chosen by the
node that sends the stream. Nothing in the engine requires any key, so a consumer
reads each one with a default. This is what this node sends.

On the `audio` lane, for each clip the provider returns:

- `source_mime` — the emitted stream's own mime type
- `size` — the stream's byte length; always known: the clip is complete before it is sent
- `format` — container or codec short name; the part of the mime after its slash, e.g. `mpeg`. A mime with no slash gives the whole of it, and only an empty mime, or one ending in the slash, leaves the key out
- `origin` — how the stream came about; always `generated`
- `stream_index` — which stream of this object, on this lane, counting from 0; one text pass speaks ONE clip, so a number above 0 means this node was asked to speak more than once for the same object

## Upstream docs

- [OpenAI text-to-speech documentation](https://platform.openai.com/docs/guides/text-to-speech)
- [ElevenLabs text-to-speech API documentation](https://elevenlabs.io/docs/api-reference/text-to-speech)
- [Rime text-to-speech API documentation](https://docs.rime.ai/api-reference/endpoint/streaming-mp3)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### Text To Speech (ElevenLabs) (`services.tts_elevenlabs.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>ElevenLabs model<br/>One of: `eleven_v3`, `eleven_flash_v2_5`, `eleven_multilingual_v2`, `eleven_turbo_v2_5` | `"eleven_multilingual_v2"` |
| `voice` | `string` | **Voice**<br/>ElevenLabs voice (voice_id). The listed voices need a paid ElevenLabs plan for API use. | `"OZ0L6eISlOejga3XjDFt"` |

### Text To Speech (OpenAI) (`services.tts_openai.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>OpenAI TTS model<br/>One of: `gpt-4o-mini-tts`, `tts-1`, `tts-1-hd` | `"gpt-4o-mini-tts"` |
| `voice` | `string` | **Voice**<br/>OpenAI TTS voice. The newer voices (marin, cedar) require a GPT-4o TTS model. | `"alloy"` |

### Text To Speech (Rime) (`services.tts_rime.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>Rime TTS model<br/>One of: `coda`, `mistv3`, `arcana`, `mistv2` | `"coda"` |
| `coda.voice` | `string` | **Speaker**<br/>Rime voice for the Coda model. | `"astra"` |
| `mistv3.voice` | `string` | **Speaker**<br/>Rime voice for the Mist v3 model. | `"astra"` |
| `arcana.voice` | `string` | **Speaker**<br/>Rime voice for the Arcana model. | `"astra"` |
| `mistv2.voice` | `string` | **Speaker**<br/>Rime voice for the Mist v2 model. | `"astra"` |

## Dependencies

- `httpx`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/cloud_tts)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
