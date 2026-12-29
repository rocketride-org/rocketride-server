# generate_gemini

Three RocketRide media nodes on Google's Gemini API, in one package: **Gemini Images** (`image_generate_gemini`) draws images, **Gemini Speech** (`audio_generate_gemini`) speaks a text, and **Gemini Video** (`video_generate_gemini`) makes a short video with sound. Each takes a question's text as its description and returns what Gemini made as items of the answer and down its media lane. All three use the same Google connection, in its API key mode, as the Gemini LLM node.

## What it does

Each node takes a question on the `questions` lane and uses its text (the questions, then any text items) as the description. It calls Gemini's Interactions API (`client.interactions.create` in the `google-genai` SDK) with the call's model and settings, and hands the reply's parts to the shared media base in the model's order: any text the model wrote as text items, each image, clip or video as a media item. In the answer a media item is stored under the caller's `.tmp/` folder and given as its path and an HTTP link valid for an hour; a question that sets `mediaReturn` to `inline` gets it as base64 instead (under 16 MiB). The same bytes go down the node's media lane when a node is connected there; with only the lane connected nothing is stored and no answer is written. While Gemini works the node sends `media_status` events.

- **Gemini Images** returns the model's text and images in the order the model wrote them: a model that interleaves text and pictures gives text, image, text, image.
- **Gemini Speech** returns one WAV clip (24 kHz, mono, 16-bit PCM, as Gemini sends it), spoken in the chosen voice.
- **Gemini Video** asks Gemini to host the finished video (Google's delivery for a video over 4 MB), waits for Gemini to report the file ready, with no time limit while it says it is processing, then downloads it and returns it as an MP4.

A question with tools is refused before Gemini is called with `tools_unsupported`. A question with a conversation in `messages`, with no text, with a media item, or whose description is longer than 32,000 characters is refused before Gemini is called with `invalid_request`. A reply with nothing in it, one Gemini did not complete (any status but `completed`, `requires_continuation` included: see Waiting and cancelling), a medium whose file type is not of its kind (an image typed `text/html`), or a video file Gemini failed or reported in a state the node does not know, fails the request: the answer's `error` says what failed in the node's own words (`Gemini ended the request as failed: the run log holds its message`, `Gemini failed to prepare the video file (state FAILED)`), and Gemini's own words are in the run log, never in the answer, since they can name a project or a request. A status or file state is named only when it is one google-genai knows; any other is Gemini's own word, and the sentence says only that the node does not know it. Any other failure (a refused key) is answered as a `provider_error` naming only the failure's type (`the video provider call failed (ClientError)`).

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `questions` | `answers` | An answer with the model's text and media items, in the model's order: each item the stored file's path, link and link expiry, or the bytes inline when the question asks for `inline`. A refused or failed request answers with an `error` and no item. |
| `questions` | `image` | Gemini Images: each generated image as an image stream. |
| `questions` | `audio` | Gemini Speech: the speech as a WAV audio stream. |
| `questions` | `video` | Gemini Video: the video as an MP4 video stream. |

## As a tool

Connected to an agent's tool channel, each node offers one function, `generate_media`, the function every media node offers (as every agent node offers `run_agent`). Agents call it as `<node id>.generate_media` (for example `image_generate_gemini_1.generate_media`); its description tells the agent's model what the node makes, and its arguments are the node's.

| Function | Description |
| --- | --- |
| `generate_media` | Gemini Images: makes images (and any text the model writes with them) from `description`; takes `aspectRatio` and `imageSize`. Gemini Speech: speaks `description` (the words, with any direction of how to say them); takes `voice`. Gemini Video: makes a video with sound from `description`; takes `aspectRatio`, `resolution` and `duration`. |

`description` is required; the other arguments are optional and take the values listed below. The model is the call's or the node's: an agent may not choose it. Each media file is stored under the caller's `.tmp/` folder and given by its path and a link, never as data. The output is the answer's wire form, `{"answer": [{"type": "text", "value": "..."}, {"type": "image", "value": {"mimeType", "path", "url", "urlExpires"}}, ...], "tokens": {...}}`, in the model's order: the agent registers each file, and its model names a path in its final list to put that file in its answer. The call sends the same `media_status` events as a question does and sees the caller's cancel; with a node on the media lane, the media goes down it too. A setting an agent may not set, a value outside its choices or Gemini's failure fails the call with that reason.

## Profiles

Each node's model is its selector and a per-call parameter: a call names it as `params: {model: <id>}`, and the node's connection must allow it. The defaults are `models/gemini-nano-banana-3` (**Nano Banana 3**) for images, `models/gemini-3.8-flash-tts` (**Gemini 3.8 Flash TTS**) for speech and `models/gemini-omni-1.2-flash` (**Gemini Omni 1.2 Flash**) for video. The image models are the ones the Gemini LLM node used to list; its deprecated ones stay deprecated here, kept for a pipeline that moves to this node, and not offered for a new choice.

| Profile | Title | Node | Notes |
| --- | --- | --- | --- |
| `models/gemini-nano-banana-3` (default) | Nano Banana 3 | Gemini Images | |
| `models/gemini-nano-banana-2.1` | Nano Banana 2.1 | Gemini Images | |
| `models/gemini-3.1-flash-lite-image` | Nano Banana 2 Lite | Gemini Images | |
| `models/gemini-3-pro-image` | Nano Banana Pro | Gemini Images | Google names it for interleaved text and images. |
| `models/gemini-3.1-flash-image` | Nano Banana 2 | Gemini Images | Deprecated. |
| `models/gemini-3.1-flash-image-preview` | Gemini 3.1 Flash Image Preview | Gemini Images | Deprecated. |
| `models/gemini-3-pro-image-preview` | Gemini 3 Pro Image Preview | Gemini Images | Deprecated. |
| `models/gemini-2.5-flash-image` | Nano Banana | Gemini Images | Deprecated. |
| `models/gemini-3.8-flash-tts` (default) | Gemini 3.8 Flash TTS | Gemini Speech | |
| `models/gemini-3.8-flash-lite-tts` | Gemini 3.8 Flash-Lite TTS | Gemini Speech | Google: the replacement for the 3.1 preview. |
| `models/gemini-3.1-flash-tts-preview` | Gemini 3.1 Flash TTS Preview | Gemini Speech | Preview. |
| `models/gemini-2.5-pro-preview-tts` | Gemini 2.5 Pro Preview TTS | Gemini Speech | Preview. |
| `models/gemini-omni-1.2-flash` (default) | Gemini Omni 1.2 Flash | Gemini Video | 3 to 15 seconds, with sound. |

## Configuration

Pick a model; every other setting is also a per-call parameter, so one pipeline serves calls that ask for different shapes, voices or lengths. Gemini Images sends its aspect ratio and size only when they are set; left on the model's default, the model chooses.

### Aspect ratio

Gemini Images: one of `1:1`, `2:3`, `3:2`, `3:4`, `4:3`, `4:5`, `5:4`, `9:16`, `16:9`, `21:9`, `1:4`, `4:1`, `1:8` or `8:1`, or the model's default. Gemini Video: `16:9` (the default) or `9:16`. Not every image model takes every ratio; Gemini refuses one a model does not take, and the request fails, Gemini's reason in the run log.

### Image size

Gemini Images: `512`, `1K`, `2K` or `4K`, or the model's default.

### Voice

Gemini Speech: one of Gemini's 30 prebuilt voices (Zephyr, Puck, Charon, Kore, Fenrir, Leda, Orus, Aoede, Callirrhoe, Autonoe, Enceladus, Iapetus, Umbriel, Algieba, Despina, Erinome, Algenib, Rasalgethi, Laomedeia, Achernar, Alnilam, Schedar, Gacrux, Pulcherrima, Achird, Zubenelgenubi, Vindemiatrix, Sadachbia, Sadaltager, Sulafat). The default is `Kore`. A direction in the text itself ("say cheerfully: ...") steers the delivery.

### Resolution and length

Gemini Video: `360p`, `720p` (the default), `1080p` or `4k` (the last two upscaled by Gemini), and a length of 3 to 15 seconds (default 10).

## Authentication

The nodes hold no key. Each service declares a `google` credential in its **API key** credential mode, so the key is the Gemini API key held by an **Agent Connections** connection of the **Google** type in that mode, the same connection the Gemini LLM node uses. To set one up, add it in Settings → Agent Connections, choose **API key** as its credential and enter your Gemini API key (from Google AI Studio). Then name it in the node's settings; its default name is `Google API key` (the type's standard name then the title of the one mode these nodes take). The node fetches its key when the pipeline starts. A Google connection in another mode (signed in as a user, or a service account) is refused when the pipeline starts. The connection may limit the models it allows; a call naming another model is refused with an `invalid_request` error naming the connection.

## Notes

### Waiting and cancelling

Each Gemini call is one blocking request; the node sends a `media_status` event every 5 seconds while it waits. That request has no request timeout of ours, for every kind: it is the generation itself. It is sent once and never retried, by the node or by the SDK (whose own retry of a 429 or 5xx the node turns off): a request sent again could generate, and bill, twice, so a failure of it fails the request. Nor is it continued: when Gemini stops a request at its per-request output limit (`requires_continuation`), the SDK would by default send it again with the continuation token, each hop billed again; the node turns that off (`automatic_continuation=False`), so such a reply fails the request as `Gemini ended the request as requires_continuation`, its tokens booked and nothing returned. This needs google-genai 2.34.0 or later, the node's floor (`requirements.txt`: `google-genai>=2.34.0,<3`). Google documents no cancel for that request, so a caller's cancel takes effect when it returns, and the request then fails as cancelled with nothing stored. On Gemini's side the generation is not stopped: the SDK's `interactions.cancel` applies only to background interactions, which these nodes do not start, so the request runs to its end and its result is discarded. Google does not document whether a generation whose result is discarded is billed, and the usage that reply reports is not booked on the token counters. Gemini Video then waits on the hosted file, with no time limit while Gemini reports it `PROCESSING`: it reads its state every 5 seconds, says so in the status events, retries a status read that cannot reach Google (no connection, a 429 or 5xx, or no answer within the 60-second timeout every call on the hosted file carries) every 15 seconds and fails after 3 minutes without reaching it. `ACTIVE` ends the wait with the download, by the file's name on the Gemini API (the host the reply's link names is never contacted); `FAILED`, or any other state, fails the request. A cancel stops that wait at once and deletes the file at Gemini (`files.delete`), since nothing will download it.

### Tokens

When Gemini reports usage, the node books it on the LLM token counters under the provider `gemini`, as the Gemini LLM node does (cached input apart, thinking counted as output), and the answer carries it as `tokens`.

### Running the tests

The unit tests under `nodes/test/generate_gemini` run each node on a fake Gemini client and the media base's stand-ins; no key and no network are needed. The built-in live tests run only when `ROCKETRIDE_GEMINI_KEY` is set: one image, one short clip of speech (free on the Gemini API) and one short 360p video, each with only its media lane listening.

## Upstream docs

- [Gemini API: image generation](https://aistudio.google.com/docs/image-generation)
- [Gemini API: speech generation](https://aistudio.google.com/docs/speech-generation)
- [Gemini API: Omni video](https://aistudio.google.com/docs/omni)
- [google-genai Python SDK](https://github.com/googleapis/python-genai)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### Gemini Speech (`services.audio.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>The Gemini speech model<br/>One of: `models/gemini-3.8-flash-tts`, `models/gemini-3.8-flash-lite-tts`, `models/gemini-3.1-flash-tts-preview`, `models/gemini-2.5-pro-preview-tts` | `"models/gemini-3.8-flash-tts"` |
| `voice` | `string` | **Voice**<br/>One of Gemini's prebuilt voices. | `"Kore"` |

### Gemini Images (`services.image.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>The Gemini image model<br/>One of: `models/gemini-nano-banana-3`, `models/gemini-nano-banana-2.1`, `models/gemini-3.1-flash-lite-image`, `models/gemini-3-pro-image`, `models/gemini-3.1-flash-image`, `models/gemini-3.1-flash-image-preview`, `models/gemini-3-pro-image-preview`, `models/gemini-2.5-flash-image` | `"models/gemini-nano-banana-3"` |
| `aspectRatio` | `string` | **Aspect ratio**<br/>The image's width to height. Leave it on the model's default unless the image needs another shape. | `""` |
| `imageSize` | `string` | **Image size**<br/>The image's resolution. Leave it on the model's default unless the image needs another size. | `""` |

### Gemini Video (`services.video.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>The Gemini video model<br/>One of: `models/gemini-omni-1.2-flash` | `"models/gemini-omni-1.2-flash"` |
| `aspectRatio` | `string` | **Aspect ratio**<br/>Landscape (16:9) or portrait (9:16). | `"16:9"` |
| `resolution` | `string` | **Resolution**<br/>The video's resolution; 1080p and 4k are upscaled from the model's own. | `"720p"` |
| `duration` | `integer` | **Length (seconds)**<br/>How long the video runs: 3 to 15 seconds. | `10` |

## Dependencies

- `google-genai` `>=2.34.0,<3`
- `google-api-core`
- `google-auth`
- `googleapis-common-protos`
- `proto-plus`
- `protobuf`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/generate_gemini)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
