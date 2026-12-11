# face_detection

A RocketRide image node that finds faces in each frame with MediaPipe BlazeFace and returns face boxes, scores, and optional alignment keypoints. Choose it as a lightweight face-presence or face-framing stage rather than a general-purpose object detector.

## About MediaPipe

MediaPipe Tasks is the face-detection runtime behind this node, reached through the `FaceDetector` model facade (`ai.common.models`). With a model server configured the detector runs there, like every other model; without one the engine loads it once per threshold and shares it among the pipelines that use it. The face-detection model loader installs `mediapipe` wherever the detector runs. It uses MediaPipe's FaceDetector interface with a cached BlazeFace model artifact.

## What it does

The node consumes an image stream, detects faces in each completed frame, and emits a JSON array plus an annotated JPEG. Each detection has the `face` label, a confidence score, a bounding box, and a centroid; the optional landmark setting adds six coarse keypoints. Use a general object-detection node for arbitrary object classes, and use this node when face-specific boxes and alignment points are what the pipeline needs.

## Lanes

| Lane in | Lane out | Description |
| ------- | -------- | ----------- |
| `image` | `image` | JPEG copy of the input frame annotated with cyan face boxes, labels, and any emitted landmark dots. |
| `image` | `text` | JSON array of face detections with `label`, `score`, `box`, `centroid`, and optional `landmarks`. |

## Configuration

The short-range BlazeFace profile is the available model choice. Tune the threshold to match the acceptable false-positive rate, then enable landmarks only for consumers that need their extra alignment information.

### Confidence threshold

The node passes this `0.0`–`1.0` value to MediaPipe as the minimum detection confidence; the default is `0.5`. Raise it when textured backgrounds or image artifacts are incorrectly reported as faces. Lower it when genuine faces are missed, accepting that more weak detections may be returned. The detector downsizes the long edge to 1333 px for inference and rescales its coordinates back to the source image, so the JSON remains in source-image coordinates.

### Emit 6 alignment keypoints

When enabled, each detection can include named points for the right eye, left eye, nose tip, mouth center, and both ear tragions. Keep it on for face-aware crops or alignment; turn it off when only boxes and centroids are needed, so downstream consumers do not have to handle landmark data. These are coarse alignment points, not a dense facial-landmark mesh.

## Notes

### Local runtime and model setup

The implementation runs MediaPipe Tasks on CPU/XNNPACK; it does not enable a GPU delegate. On first use it downloads the pinned short-range BlazeFace model to the engine model cache and verifies its SHA-256 checksum before retaining it. On Linux, MediaPipe may need the system libraries `libGLESv2.so.2` and `libEGL.so.1`; missing-library errors identify the needed soname and give a Debian/Ubuntu package hint.

### Output and failures

The node writes its text and image results only if the corresponding output lane has a listener. If a frame cannot be decoded, or face detection or writing the outputs fails, the node raises an error that names the cause, and the engine marks the object as failed: the image, or the whole video the frame came from. The task goes on with the next object. Output already written is not withdrawn, such as the faces JSON when only the annotated image fails, or other frames of the same video.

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

- [MediaPipe Tasks documentation](https://ai.google.dev/edge/mediapipe/solutions/vision/face_detector)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `face_detection.emit_landmarks` | `boolean` | **Emit 6 alignment keypoints**<br/>Include coarse 6-point keypoints per face (eyes, nose, mouth, ear tragions) for face-aware framing and alignment. | `true` |
| `face_detection.profile` | `string` | **Model** | `"short"` |
| `face_detection.threshold` | `number` | **Confidence threshold**<br/>Minimum detection confidence (0.0-1.0). Default 0.5 - higher than object detect to suppress false faces on textured backgrounds. | `0.5` |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/face_detection)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
