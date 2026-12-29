# image_generate_openai

A RocketRide media node that makes images from a text description with OpenAI's Images API. Pick it when a pipeline or an agent should generate pictures through an OpenAI account; for images made on your own GPU, use `image_generate_local`.

## About OpenAI

OpenAI builds and serves AI models through its API, among them language, vision, speech and image models. Its Images API turns a text prompt into one or more images, returned in the response.

## What it does

Takes a question on `questions`, sends its text to OpenAI as the prompt, and answers with one image item per image on `answers`, in the order OpenAI returned them. By default each image is stored in the caller's `.tmp` folder and the item carries its path and a link valid for an hour; a question that asks for `inline` gets the image as base64 instead, below 16 MiB. Each image also goes down the `image` lane when a node listens there, so a pipeline can hand it to background removal, a store or a Return Image node. It is the image counterpart of the OpenAI LLM node and takes the same OpenAI connection.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `questions` | `answers`, `image` | The question's text is the prompt. `answers` gets one image item per image (a path and link, or inline base64); `image` gets each image as a stream. Each is written only when a node listens there. |

## As a tool

Connected to an agent's tool channel, the node offers one function, `generate_media`, the function every media node offers (as every agent node offers `run_agent`). Agents call it as `<node id>.generate_media` (for example `image_generate_openai_1.generate_media`); its description tells the agent's model it makes images.

| Function | Description |
| --- | --- |
| `generate_media` | Generates images from `description` with OpenAI's Images API and returns each stored under the caller's `.tmp/` folder, given by its path and a link; never as data. |

The input is `description` (required: what to draw, in words) and, optionally, `size`, `quality`, `background`, `outputFormat` and `outputCompression`, with the values listed below. The model, the number of images, moderation and partial images are the call's or the node's: an agent may not set them. The output is the answer's wire form, `{"answer": [{"type": "image", "value": {"mimeType", "path", "url", "urlExpires"}}, ...], "tokens": {...}}`: the agent registers each file, and its model names a path in its final list to put that image in its answer. The call sends the same `media_status` events as a question does and is abandoned on the caller's cancel; with a node on the `image` lane, each image goes down it too. A setting an agent may not set, a value OpenAI does not take, a content-policy block or a refused key fails the call with that reason.

## Configuration

Every setting is a per-call parameter: a pipeline exposes the ones it wants in its `parameters` map, and a call may set them (`params: {model, size, ...}`). The model, the number of images, moderation and partial images are not offered to an agent's tool call (`tool: false`): they choose what is billed and how strictly OpenAI filters.

### Models

The node offers OpenAI's current image models, defaulting to `gpt-image-2.6-flare`:

- `gpt-image-2.6-flare`: image generation for fast iteration.
- `gpt-image-2.6-sunburst`: image generation for detailed visual work.
- `gpt-image-2.5-flare`: fast, high-quality everyday image generation.
- `gpt-image-2.5-sunburst`: the 2.5 generation's most capable model.

`gpt-image-2` is not offered: OpenAI has deprecated it (shutdown February 10, 2027) and it takes a different set of quality and background values. A call's model must also be one its OpenAI connection allows; another is refused before OpenAI is asked.

### Size, quality and format

- **Size**: `auto`, the three standard sizes, 2560 x 1440 and 4K, each landscape or portrait. OpenAI treats GPT-Image-2.5 sizes above 2560 x 1440 as experimental.
- **Quality**: `auto` (the default), `low`, `medium`, `high`, `xhigh` or `max`. Higher quality takes longer and costs more.
- **Format**: `png` (the default), `jpeg` or `webp`. **Compression** (0 to 100) is sent for `jpeg` and `webp` only.
- **Background**: `auto`, `opaque` or `transparent`. A transparent background needs `png` or `webp`; with `jpeg` the call is refused before OpenAI is asked.

### Images and partial images

**Images** (1 to 10) asks for several images in one request; they come back as several items, in order. **Partial images** (0 to 3) streams that many rough versions of the image while it is made: they show only as progress in the status events and are never part of the answer, and each one is billed as 100 more output tokens. OpenAI's documentation says nothing of streaming several images, so partial images need **Images** set to 1.

## Authentication

The node has no `apikey` field and holds no key. Its service declares the `openai` credential, the same type the OpenAI LLM and Vision nodes declare, so the key is the one held by an **Agent Connections** connection of that type: add one in Settings → Agent Connections with your OpenAI API key, then name it in the node's settings. The node fetches the key when the pipeline starts. OpenAI may ask an organization to complete its Organization Verification before it can use the image models.

The built-in live test runs only when `ROCKETRIDE_OPENAI_KEY` is set: it makes one small, low-quality image with only the image lane listening.

## Notes

### Waiting, status and cancel

One image request is one blocking call; complex prompts can take up to two minutes. While it runs, the node sends a `media_status` event every few seconds with the model, the time so far and, with partial images, the step reached. OpenAI has no cancel for an image request, so a cancel can only abandon it: the node closes the call's connection and the request fails as cancelled, but OpenAI may still finish the image and bill it. A request is never sent twice: the node does not retry, since a request lost on the way may already be generating.

### Tokens

When OpenAI reports usage, the node books it on the LLM token counters under the provider `openai` and the answer carries it as `tokens`.

### Errors

A failure is the answer's `error`, with no items, in the node's own words; OpenAI's own words (they can echo the key or name the organization) are written to the run log, sanitized, and never reach the answer. A prompt OpenAI's content policy blocks (`moderation_blocked`) is `invalid_request`, saying whether the description or the generated image was flagged (`OpenAI's content policy blocked this image: the description was flagged. Change the description and try again.`); OpenAI's categories for it are in the run log. Any other request OpenAI calls the caller's to fix (a size, quality or format the model does not take) is `invalid_request`, saying to check the node's settings against the model. A refused key, a model the key may not use, a rate or quota limit and a server error are `provider_error`, each one sentence naming the kind of failure and where to fix it (`OpenAI Images: OpenAI refused the key: check the connection chosen for this node in Agent Connections`). A prompt over 32,000 characters is refused before OpenAI is asked.

### What it says about a stream it sends

On the `image` lane, each image's `BEGIN` description carries the keys every media node sends (`source_mime`, `size`, `format`, `origin: "generated"`, `stream_index`, `name`, `model`, and `path` when the image is stored), plus `width` and `height` when OpenAI reported the size.

## Upstream docs

- [OpenAI image generation guide](https://developers.openai.com/api/docs/guides/image-generation)
- [Images API reference: create image](https://developers.openai.com/api/reference/resources/images/methods/generate)
- [OpenAI API keys](https://platform.openai.com/api-keys)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>The OpenAI image model<br/>One of: `gpt-image-2.6-flare`, `gpt-image-2.6-sunburst`, `gpt-image-2.5-flare`, `gpt-image-2.5-sunburst` | `"gpt-image-2.6-flare"` |
| `size` | `string` | **Size**<br/>The image's width x height in pixels, or auto to let the model choose. GPT-Image-2.5 treats sizes above 2560 x 1440 as experimental. | `"auto"` |
| `quality` | `string` | **Quality**<br/>Higher quality takes longer and costs more; auto lets the model choose. | `"auto"` |
| `background` | `string` | **Background**<br/>Transparent needs the png or webp format; auto lets the model choose. | `"auto"` |
| `outputFormat` | `string` | **Format**<br/>The image file's format. jpeg is faster than png. | `"png"` |
| `outputCompression` | `integer` | **Compression**<br/>Compression level, 0 to 100, for the jpeg and webp formats (100 is the API's default). Not sent for png. | `100` |
| `n` | `integer` | **Images**<br/>How many images one request makes, 1 to 10. Each is billed. | `1` |
| `moderation` | `string` | **Moderation**<br/>How strictly OpenAI filters what it makes: auto is its standard filtering, low is less restrictive. | `"auto"` |
| `partialImages` | `integer` | **Partial images**<br/>Stream up to 3 partial images while one image is made, for progress in the status events only (they are never part of the answer). Each partial image is billed as 100 more output tokens. 0 sends one plain request. | `0` |

## Dependencies

- `openai`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/image_generate_openai)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
