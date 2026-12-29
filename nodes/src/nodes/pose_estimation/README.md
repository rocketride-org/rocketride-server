# pose_estimation

A RocketRide image node that estimates human poses and produces a per-person set of COCO keypoints with an annotated skeleton. Choose it when a pipeline needs body position or joints, rather than only person detections or face locations.

## About RTMPose

RTMPose is the human-pose-estimation engine used here through the rtmlib ONNX wrapper. This node first detects people, then uses RTMPose to predict the keypoints for each retained person crop.

## What it does

For every input image frame, the node estimates people and emits a JSON array of person boxes with 17 COCO keypoints, as well as an annotated JPEG with skeleton lines and points. The configured threshold controls what is drawn, and the retained-person limit bounds crowded-frame processing. Use it instead of face detection when full human pose matters, and instead of object detection when downstream work needs joint locations.

## Lanes

| Lane in | Lane out | Description |
| ------- | -------- | ----------- |
| `image` | `image` | JPEG copy of the frame annotated with person boxes, skeleton edges, and qualifying keypoints. |
| `image` | `text` | JSON array of people, each with a `person` label, a box, and 17 named COCO keypoints containing coordinates and scores. |

## Configuration

Select a model first, then use the threshold and person cap to balance useful annotation against work on each frame. The schema declares each value's range and the node reads the values as they are, so a value outside its range is rejected when the configuration is validated rather than normalized at startup.

### Model

The Tiny, Medium, and Large models select their corresponding RTMPose modes; the default is Medium. Use a smaller model where response time matters more than pose detail, and a larger model where the available compute justifies it.

### Keypoint score threshold

This `0.0`–`1.0` threshold controls skeleton rendering: keypoints below it are not drawn, and an edge is omitted if either endpoint is below it. The default `0.3` gives a moderately permissive overlay. Raise it to remove uncertain joints from the image output; lower it to show more tentative joints. The text output still receives the estimator's keypoint array, so consumers that make their own confidence decision should use the scores in JSON rather than relying on the drawing.

### Max persons per frame

The node keeps at most this many people after sorting by detection score. The default is `20`; reduce it for crowd scenes when latency or memory usage matters, and increase it when every person in a dense image is important. The declared range is `1`–`200`.

## Requirements

This node declares GPU capability. It creates the pose-estimation facade with no fixed device: with a model server configured, inference is delegated there; otherwise it runs locally and serializes device access with a shared lock. Plan accelerator capacity for local high-throughput processing, especially when retaining many people per frame.

## Notes

### Output and failures

The text and image outputs are emitted only when their lanes have listeners. If a frame cannot be decoded, or pose estimation or writing the outputs fails, the node raises an error that names the cause, and the engine marks the object as failed: the image, or the whole video the frame came from. The task goes on with the next object. Output already written is not withdrawn, such as the poses JSON when only the annotated image fails, or other frames of the same video.

### What it says about a stream it sends

A media stream carries a description on its `BEGIN`: one JSON object, chosen by the
node that sends the stream. Nothing in the engine requires any key, so a consumer
reads each one with a default. This is what this node sends.

On the `image` lane, for the annotated image, as JPEG:

- `source_mime` — the emitted stream's own mime type; the mime this node encodes to
- `size` — the stream's byte length; always known: the image is encoded before it is sent
- `origin` — how the stream came about; always `extracted`
- `stream_index` — one more than the number the inbound stream carried, because this node forwards that stream on and emits its own beside it. It is NOT a count of this lane's streams: with inbound streams 0 and 1 the lane carries 0 and 1 forwarded and 1 and 2 emitted, so the number 1 appears twice and a consumer cannot use it alone to tell two streams apart. When the inbound stream named no number — nothing requires it to — this node falls back to a count of its own, which counts only the streams it had to number this way: an inbound 0 followed by an unnumbered stream gives 1 and then 0
- `width` — pixel width; best-effort, read from the bytes
- `height` — pixel height; best-effort, read from the bytes
- `name` — a name for this output; the input's name, kept; else derived from the object

A description this node received is nested under `source`, exactly as its producer sent
it: nothing is filtered out of it. The chain goes as deep as the pipeline is long, and
a key in there is that producer's statement about its own stream, not this node's. A
stream that arrived with no description, or with an empty one, gets no `source` key at all.

## Upstream docs

- [RTMPose documentation](https://mmpose.readthedocs.io/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `model` | `string (selector)` | **Model**<br/>One of: `rtmpose-tiny`, `rtmpose-medium`, `rtmpose-large` | `"rtmpose-medium"` |
| `threshold` | `number` | **Keypoint score threshold**<br/>Minimum per-keypoint confidence (0.0-1.0). Keypoints below this score are skipped when drawing the skeleton. | `0.3` |
| `max_persons` | `integer` | **Max persons per frame**<br/>Cap on persons retained per frame (sorted by detection score). Limits memory + compute on crowd scenes. | `20` |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/pose_estimation)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
