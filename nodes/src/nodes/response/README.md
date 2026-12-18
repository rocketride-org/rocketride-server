# response

A RocketRide infrastructure node that captures pipeline output and returns it to the requesting client as a structured JSON response.

## What it does

Acts as the terminal node in pipelines triggered via HTTP: it collects everything arriving on its input lanes and writes it into the request's JSON response body, with each lane's data stored under a configurable result key. It handles the response phase of the HTTP request-response cycle, so the client receives all pipeline results in a single standardized JSON object.

When an object finishes processing, the node also copies the object's name, path (the containing directory, with the file name stripped), and metadata (all keys except Tika-derived ones, which are filtered out) into the response. It also records a `result_types` map that ties each result key back to its original lane type.

Data handling per lane:

- **text** - chunks are accumulated (joined with blank lines) and appended as one string per object.
- **table**, **documents**, **questions** - appended as-is; documents and questions are serialized to plain dicts.
- **json** - appended as-is (one entry per write).
- **answers** - appended as parsed JSON when the answer is JSON, otherwise as plain text.
- **hash** - unlike the others, this is not lane data: **Return Fingerprint** reads the object's own `componentId` when the object completes and appends it under the configured key, whether or not the pipeline set one. Its `tags` lane (shown as **data** in the UI) only places the component in the pipeline; nothing arriving on it is read.
- **image**, **audio**, **video** - the three multimedia lanes are handled identically: streamed chunks are buffered via AVI_ACTION signals (BEGIN / WRITE / END), then the complete stream is base64-encoded and appended as `{"mime_type": ..., "<lane>": ...}`, where `<lane>` is the payload key (`image` / `audio` / `video`). When the stream's `BEGIN` carries a description, it is added as a `metadata` object exactly as its producer sent it - there is no projection and nothing is stripped, because a description has no fixed shape to project into. Expect the media detail that producer chose (mime, size, dimensions, duration, codec), `origin`, `stream_index` and any nested `source` chain. The `metadata` key is omitted when the stream arrived with no description at all. See the note below for what a caller may and may not rely on.

The node has no Python dependencies of its own (`requirements.txt` is empty); it relies on the separately installed AI module for document, question, and answer schemas and for image processing.

---

### Service variants

The same implementation is registered as eleven services. The generic **HTTP Results** service (`rocketride.response://`) accepts all nine lane types and lets you map each lane to its own result key. Ten single-lane variants accept exactly one lane each and expose a single `laneName` field:

| Service title      | Protocol                  | Lane        | Default result key |
|--------------------|---------------------------|-------------|--------------------|
| HTTP Results       | `rocketride.response://`             | all nine    | the lane type name |
| Return Answers     | `rocketride.response_answers://`     | `answers`   | `answers`          |
| Return Audio       | `rocketride.response_audio://`       | `audio`     | `audio`            |
| Return Documents   | `rocketride.response_documents://`   | `documents` | `documents`        |
| Return Fingerprint | `rocketride.response_hash://`        | `tags`      | `hash`             |
| Return Image       | `rocketride.response_image://`       | `image`     | `image`            |
| Return JSON        | `rocketride.response_json://`        | `json`      | `json`             |
| Return Questions   | `rocketride.response_questions://`   | `questions` | `questions`        |
| Return Table       | `rocketride.response_table://`       | `table`     | `table`            |
| Return Text        | `rocketride.response_text://`        | `text`      | `text`             |
| Return Video       | `rocketride.response_video://`       | `video`     | `video`            |

All variants are `classType: infrastructure` and register as a `filter`. The generic `rocketride.response://` service additionally carries the `internal` capability.

---

## Lanes

All lanes are inputs; the node produces no output lanes.

| Lane in     | Lane out | Description |
|-------------|----------|-------------|
| `text`      | -        | Captured under the configured key |
| `table`     | -        | Captured under the configured key |
| `json`      | -        | Captured under the configured key |
| `documents` | -        | Captured under the configured key |
| `questions` | -        | Captured under the configured key |
| `answers`   | -        | Captured under the configured key |
| `audio`     | -        | Captured under the configured key (base64-encoded stream + descriptor `metadata`) |
| `video`     | -        | Captured under the configured key (base64-encoded stream + descriptor `metadata`) |
| `image`     | -        | Captured under the configured key (base64-encoded stream + descriptor `metadata`) |
| `tags`      | -        | **Return Fingerprint** only; the payload is ignored - the object's `componentId` is captured under the configured key |

## Configuration

Choose the generic HTTP Results service when one response needs several lane types, and use a single-lane variant when a pipeline has one terminal output. The generated schema contains the field definitions; the guidance below covers the effect of the result-key setting.

### Lane name and result key

For HTTP Results, each `lanes` entry maps a lane identifier to a result key of one to 32 characters. Use distinct keys when a client needs to distinguish returned types without consulting `result_types`; leave a lane unmapped to use its lane type as the key. In a single-lane service, the top-level `laneName` takes precedence over the `lanes` mapping, so set it only when every arriving result should use the same key.

A result key cannot be `result_types`, `name`, `path`, `metadata`, `objectId`, `error`, `status` or `tokens`: the result object already holds those, so lane data under one of them would be overwritten or break the node. Saving the node, or validating it on its own, refuses such a key. Validating a whole pipeline does not run node validators, so this check is not part of it: a pipeline file that maps a lane to such a key still starts, and a call then fails, naming the key, whenever its effective result key is reserved: always for a reserved key a lane actually uses in the `lanes` mapping, which a call cannot change (for a lane listed more than once, its last complete entry, one naming both the lane and a result key, is the one used and the one checked; an entry missing either is ignored, so it neither counts nor hides an earlier entry's reserved key); for a reserved `laneName`, unless the call sets its own `laneName` to an ordinary key. A call that sets its own `laneName` to a reserved key fails the same way.

---

## Notes

### Response format

The JSON object returned to the client has the following structure:

```json
{
  "name": "file.pdf",
  "path": "/some/directory",
  "metadata": { "...": "..." },
  "your_key": [ "...data..." ],
  "result_types": { "your_key": "answers" },
  "tokens": { "input": 107, "output": 13, "cache_read": 50, "cache_creation": 20 }
}
```

Each configured result key holds an array: one element per result produced for the object. `result_types` maps each configured key back to its original lane type, so clients can identify the kind of data each key contains even when custom key names are used. The `name`, `path`, and `metadata` fields are only present when the processed object carries those attributes; `metadata` excludes all Tika-derived keys.

`tokens` holds the token counts of the text and JSON answers in this result, summed over them: `input`, `output`, `cache_read` and `cache_creation`. It is absent when no such answer reported counts (a cached answer, a model that reports none), so a missing key means "not known", not zero. A count that is not a number, or is larger than 2,147,483,647 (the largest whole number the result holds), is left out of the sum. An answer that is a turn (an entry with `message`, `stopReason` or `error`) carries its own `tokens` inside the entry and is not part of this sum. `tokens` is not a lane, so it has no entry in `result_types`.

For the multimedia lanes (`image`, `audio`, `video`) each array element is a media entry with the same shape — the base64 stream under the lane key plus the stream descriptor:

```json
{
  "mime_type": "image/png",
  "image": "<base64-encoded bytes>",
  "metadata": {
    "source_mime": "image/png",
    "size": 583006,
    "width": 1280,
    "height": 720,
    "name": "clip.frame0.png",
    "source": { "source_mime": "video/mp4", "duration": 74.05, "...": "...(nested origin chain)" }
  }
}
```

The `metadata` object is **what the producing node said about the stream, as it said it** — its own description, parsed from the media `BEGIN` and handed over unchanged. There is no projection and no sanitizing: a description has no fixed shape, so there is nothing to project it into, and whichever keys that producer chose is what a caller sees. Expect the media detail it knows (mime, size, dimensions, duration, codec), `origin`, `stream_index`, and the nested `source` chain, which chains back through each transform hop to the original media, nested to any depth. Expect them only from a producer that sends them: a node's own README states what it sends, and this node adds nothing of its own. `metadata` is omitted entirely when the stream arrives with no description at all.

This node filters nothing, so **a caller must not rely on any key being absent**. Identity fields - `objectId`, `chunkId`, `parent`, `permissionId`, `signature`, `nodeId` - reach a caller if a producer sends them. No producer in this repository does, and the end-to-end case asserts that on what reaches the wire, but that is a fact about today's producers rather than a guarantee of this node's: the description contract allows any key, and a filter here would be the fixed key list the contract does without.

### HTTP status codes

The status code comes from the HTTP door the request arrived on (`POST /webhook/<address>` or `POST /task/data/<address>`), not from this node. This node fills in the result object for each item; the door sets the status:

| Status | When | Body |
|--------|------|------|
| `200 OK` | The request reached the pipeline and every item was sent. | `{"status": "OK", "data": {...}}` with one entry per item under `data.objects`. |
| `400 Bad Request` | The request failed as a whole: no task address, a reserved query parameter (`teamId`, `runKind`, `auth` or `token`), an address outside the API key's endpoint scope, or another error before any result. | `{"status": "Error", "error": {"message": "..."}}` |
| `401 Unauthorized` | No `Authorization` header, an empty one, or an API key the server rejects. | An access-denied page or text, not JSON. |

A `200` does not mean every item succeeded. Each entry under `data.objects` is either this node's result object with `"status": "OK"`, or, when sending that item failed, `{"status": "Error", "error": {"message": "...", "code": "..."}}`, where `code` is the server's error code when it gave one (for example `OUT_OF_CREDITS`). An error raised inside the pipeline while an item runs is also reported in the body, not as a status code: see [What a webhook call does](/examples/webhook-pipeline#what-a-webhook-call-does). Check each entry, not only the status code.

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### Return Answers (`services.answers.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `laneName` | `string` | **Identifier key within result** | `"answers"` |

### Return Audio (`services.audio.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `laneName` | `string` | **Identifier key within result** | `"audio"` |

### Return Documents (`services.documents.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `laneName` | `string` | **Identifier key within result** | `"documents"` |

### Return Fingerprint (`services.hash.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `laneName` | `string` | **Identifier key within result** | `"hash"` |

### Return Image (`services.image.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `laneName` | `string` | **Identifier key within result** | `"image"` |

### HTTP Results (`services.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `lanes` | `array` | **Lanes**<br/>Each lane maps pipeline data to a custom JSON key in the response. Select the data type (text, documents, answers, etc.) for Lane Name, and enter a custom JSON key name (1-32 characters) for Result Key. |  |
| `lanes[].laneId` | `string` | **Lane name** |  |
| `lanes[].laneName` | `string` | **Result key** |  |

### Return JSON (`services.json.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `laneName` | `string` | **Identifier key within result** | `"json"` |

### Return Questions (`services.questions.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `laneName` | `string` | **Identifier key within result** | `"questions"` |

### Return Table (`services.table.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `laneName` | `string` | **Identifier key within result** | `"table"` |

### Return Text (`services.text.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `laneName` | `string` | **Identifier key within result** | `"text"` |

### Return Video (`services.video.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `laneName` | `string` | **Identifier key within result** | `"video"` |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/response)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
