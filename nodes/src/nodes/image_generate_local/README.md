# image_generate_local

A RocketRide media node that draws an image from a text description with an open Stable Diffusion XL model, on the machine's own GPU or on the model server. Choose it when a pipeline should make pictures without a cloud provider, an API key or a per-image cost.

## What it does

The node takes a question on the `questions` lane and uses its text (the questions, then any text items) as the description of the image. It generates one PNG and returns it in an answer on the `answers` lane as an image item, and writes the same bytes down the `image` lane, each only when a node is connected there. In the answer the image is stored under the caller's `.tmp/` folder and given as its path and an HTTP link valid for an hour; a question that sets `mediaReturn` to `inline` gets the PNG as base64 instead (under 16 MiB). With only the `image` lane connected, nothing is stored and no answer is written. While it works the node sends `media_status` events, with real progress step by step when the model runs locally, and a caller's cancel stops it between steps.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `questions` | `answers` | An answer with one image item: the stored PNG's path, link and link expiry, or the PNG inline when the question asks for `inline`. A refused or failed request answers with an `error` and no item. |
| `questions` | `image` | The generated PNG as an image stream; its description carries the model, the width and height, and the stored file's path when one is written. |

## As a tool

Connected to an agent's tool channel, the node offers one function, `generate_media`, the function every media node offers (as every agent node offers `run_agent`). Agents call it as `<node id>.generate_media` (for example `image_generate_local_1.generate_media`); its description tells the agent's model it makes an image.

| Function | Description |
| --- | --- |
| `generate_media` | Generates one PNG from `description` and returns it stored under the caller's `.tmp/` folder, given by its path and a link; never as data. |

The input is `description` (required: what to draw, in words) and, optionally, `width`, `height`, `steps`, `guidance_scale`, `negative_prompt` and `seed`, with the bounds of the settings below. The model is the call's or the node's: an agent may not choose it, since a model change loads gigabytes of weights. The output is the answer's wire form, `{"answer": [{"type": "image", "value": {"mimeType": "image/png", "path": ".tmp/...", "url": "...", "urlExpires": "..."}}], ...}`: the agent registers the file, and its model names the path in its final list to put the image in its answer. The call sends the same `media_status` events as a question does and stops on the caller's cancel; with a node on the `image` lane, the image goes down it too. A setting an agent may not set, a value outside its bounds or a size the model cannot draw fails the call with that reason.

## Profiles

The model is the node's selector and a per-call parameter: a call names it as `params: {model: <id>}`. The default is `stabilityai/stable-diffusion-xl-base-1.0` (**Stable Diffusion XL Base 1.0**). Only these two models load; each is pinned to one revision and runs no repository code.

| Profile | Weights (fp16) | License | Notes |
| --- | --- | --- | --- |
| `stabilityai/stable-diffusion-xl-base-1.0` (default) | 6.46 GiB | openrail++ | The reference SDXL model: the best quality of the two. |
| `segmind/SSD-1B` | 4.16 GiB | apache-2.0 | A distilled SDXL: smaller and faster, a little less detail. |

## Configuration

Most pipelines only pick a model and a size. Every field is also a per-call parameter, so one pipeline serves calls that ask for different sizes, step counts or seeds. A setting outside its bounds is refused before any model is loaded, with an error that names the setting.

### Width and Height

Pixels across and down: each 512 to 1536 and a multiple of 8, and width times height at most 1024 x 1024 pixels. The default, 1024 x 1024, is the size the models were trained on. For other shapes keep the area near one megapixel: 1344 x 768 or 1216 x 832 for landscape, 768 x 1344 for portrait, 1536 x 640 for a banner. Smaller images are quicker but lose detail.

### Steps

The number of denoising steps, 1 to 100. Time grows with the steps; 30 (the default) is a good balance, 20 is quicker, and past about 50 little changes.

### Negative prompt

What the image should not show, as a short list: for example `blurry, low quality, text, watermark`. Leave it empty for none.

### Guidance

How literally the image follows the description, 0 to 20. The default, 5, suits both models; higher values follow the words more strictly and can look harsh, lower values give the model more freedom.

### Seed

The random seed, 0 to 4294967295. The same seed, description, model and settings make the same image, which is how to reproduce or refine one. The default, -1, draws a fresh seed for every image.

## Requirements

- **GPU.** Locally the node runs on CUDA when there is one (fp16 weights), else on Apple Silicon (MPS) or the CPU (fp32 weights, twice the memory, and minutes per image). On CUDA, plan for the weights plus about 4 GB of working memory at one megapixel: about 10.5 GB for SDXL Base and 8.2 GB for SSD-1B. These working-memory figures are estimates, not measurements.
- **Downloads.** The first call for a model downloads its files from Hugging Face into the Hugging Face cache (about 7.1 GB for SDXL Base and 4.5 GB for SSD-1B on CUDA, twice that for the fp32 weights elsewhere), and the first local use installs `diffusers` and its dependencies. Both happen once; the node's status events say that the model is downloading for its first use and how many bytes are in, then that it loads.
- **Model server.** When the engine is started with `--modelserver`, the model runs there instead: nothing is downloaded or loaded in the engine, and the node imports no GPU library itself. The server sends one reply per image, so there are no step-by-step progress events, only elapsed-time ones, and a cancel stops the wait: the server still finishes that image and drops it, and the cancelled request pays for it (see [Status and cancel](#status-and-cancel)). The model server limits one request to 300 seconds.

## Notes

### Status and cancel

Status events have the type `media_status` and carry `kind`, `model`, `status`, `elapsed` (seconds so far) and a `message`, the sentence alone; a download also carries `bytesDone` and `bytesTotal`, and a generation `step` and `total`. On a model's first local use they say, in order:

| `status` | `message` |
| --- | --- |
| `loading` | Getting the image model ready. |
| `downloading` | Downloading the image model for its first use: 2.0 of 7.1 GB. Later images start right away. |
| `loading` | Loading the image model onto the GPU. (into memory off CUDA) |
| `generating` | Generating the image: step 12 of 30. |

With the model's files already in the cache there is no download, and once a model is loaded a call starts at `generating`. Under a model server the load is said once, "Loading the image model on the model server.", with no progress: the server's protocol reports none. The byte count moves file by file (`huggingface_hub` below 1.0 reports no progress inside one file), and the events come at the node's status interval, never one per file.

A cancel during the download ends the request at once, as cancelled: the file being fetched finishes in the background (`huggingface_hub` cannot stop it) and no further file is fetched; what was fetched stays in the cache and the next call downloads only the rest. A cancel while another call loads the same model ends that wait at once. A cancel while the weights load onto the device takes effect when the load ends; a cancel during generation stops it at the next step, and no file is left behind.

What a cancel during generation costs. Locally the run stops at the next step, and the request is charged the GPU time it used up to there. Under a model server the image cannot be stopped: the server draws it to the end and the reply is dropped, but its GPU time and memory, as the server reports them, are charged to the cancelled request as if it had finished. The request's figures wait for that reply for up to 330 seconds (the server's 300-second limit, and the way back); past that they are sent without it, and the engine logs a warning.

One cancelled image per caller. Under a model server each caller (an organization's user) may have one cancelled image that the server is still drawing. The caller's next image waits, unsent, until that one is done, or its 330 seconds have passed, and says so with the status `queued`: "Waiting for an earlier cancelled image to finish." A cancel during that wait ends the request with nothing sent. Other callers' images are not held back. Callers who share one identity share the count: every sender through one owner's endpoint key counts as that owner, so one sender's cancelled image can make another sender's image wait.

### Errors

A per-call model the node does not offer, or a value outside a field's limits, is refused by the server before the node runs (`TASK_PARAM_REJECTED`). A side that is not a multiple of 8, a size above 1024 x 1024 pixels in all and a description longer than 4000 characters are refused by the node as `invalid_request`, before any model loads. A question with a `messages` conversation, with media items or with no text is refused the same way. A question with `tools` is refused before any model loads with `tools_unsupported`. Any failure of the model itself (for example, out of GPU memory) is a `provider_error` naming only the exception's type.

## Upstream docs

- [Stable Diffusion XL Base 1.0](https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0)
- [Segmind SSD-1B](https://huggingface.co/segmind/SSD-1B)
- [Diffusers: Stable Diffusion XL](https://huggingface.co/docs/diffusers/using-diffusers/sdxl)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>The image model<br/>One of: `stabilityai/stable-diffusion-xl-base-1.0`, `segmind/SSD-1B` | `"stabilityai/stable-diffusion-xl-base-1.0"` |
| `width` | `integer` | **Width**<br/>Pixels across: 512 to 1536, a multiple of 8. Width times height is at most 1024 x 1024 (for example 1344 x 768 or 1536 x 640). | `1024` |
| `height` | `integer` | **Height**<br/>Pixels down: 512 to 1536, a multiple of 8. Width times height is at most 1024 x 1024. | `1024` |
| `steps` | `integer` | **Steps**<br/>Denoising steps. More steps take longer and add detail; 30 is a good balance. | `30` |
| `negative_prompt` | `string` | **Negative prompt**<br/>What the image should not show (for example: blurry, text, watermark). Leave it empty for none. | `""` |
| `guidance_scale` | `number` | **Guidance**<br/>How closely the image follows the description. Higher follows it more literally; 5 is the model's default. | `5` |
| `seed` | `integer` | **Seed**<br/>The random seed: the same seed, description and settings make the same image. -1 draws a fresh seed for each image. | `-1` |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/image_generate_local)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
