# response

A RocketRide infrastructure node that captures pipeline output and returns it to the requesting client as a structured JSON response.

## What it does

Acts as the terminal node in pipelines triggered via HTTP: it collects everything arriving on its input lanes and writes it into the request's JSON response body, with each lane's data stored under a configurable result key. It handles the response phase of the HTTP request-response cycle, so the client receives all pipeline results in a single standardized JSON object.

When an object finishes processing, the node also copies the object's name, path (the containing directory, with the file name stripped), and metadata (all keys except Tika-derived ones, which are filtered out) into the response. It also records a `result_types` map that ties each result key back to its original lane type.

Data handling per lane:

- **text** - chunks are accumulated (joined with blank lines) and appended as one string per object.
- **table**, **documents**, **questions** - appended as-is; documents and questions are serialized to plain dicts.
- **json** - appended as-is (one entry per write).
- **answers** - each answer is appended whole, in its items form: `{"answer": [items], "expectJson", "tokens", "stopReason", "error"}` (`stopReason` and `error` only when set). A text answer is one `text` item, a JSON answer one `json` item; an answer may hold several items, media among them (inline media is base64 text). An answer to a question sent with `messages` (the turn path) is the one exception: it is appended as `{"message", "stopReason", "error", "tokens"}` (only the fields that are set). Read either with the SDK's `Answer.fromEntry`.
- **hash** - unlike the others, this is not lane data: **Return Fingerprint** reads the object's own `componentId` when the object completes and appends it under the configured key, whether or not the pipeline set one. Its `tags` lane (shown as **data** in the UI) only places the component in the pipeline; nothing arriving on it is read.
- **image**, **audio**, **video** - the three multimedia lanes are handled identically. By value (the default): streamed chunks are buffered via AVI_ACTION signals (BEGIN / WRITE / END), then the complete stream is base64-encoded and appended as `{"mimeType": ..., "<lane>": ...}`, where `<lane>` is the payload key (`image` / `audio` / `video`). By reference (Return Image, Return Audio and Return Video only, see Configuration), and for any stream that reaches 16 MiB: the chunks are written to the caller's `.tmp` folder as they arrive and the stream is appended as `{"mimeType": ..., "path": ..., "url": ..., "urlExpires": ...}` (`url` and `urlExpires` only when the store can give a link; see Response format). When the stream's `BEGIN` carries a description, it is added as a `metadata` object exactly as its producer sent it - there is no projection and nothing is stripped, because a description has no fixed shape to project into. Expect the media detail that producer chose (mime, size, dimensions, duration, codec), `origin`, `stream_index` and any nested `source` chain. The `metadata` key is omitted when the stream arrived with no description at all. See the note below for what a caller may and may not rely on.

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
| `audio`     | -        | Captured under the configured key (base64-encoded stream, or a stored file's path and link, + descriptor `metadata`) |
| `video`     | -        | Captured under the configured key (base64-encoded stream, or a stored file's path and link, + descriptor `metadata`) |
| `image`     | -        | Captured under the configured key (base64-encoded stream, or a stored file's path and link, + descriptor `metadata`) |
| `tags`      | -        | **Return Fingerprint** only; the payload is ignored - the object's `componentId` is captured under the configured key |

## Configuration

Choose the generic HTTP Results service when one response needs several lane types, and use a single-lane variant when a pipeline has one terminal output. The generated schema contains the field definitions; the guidance below covers the effect of the result-key setting.

### Lane name and result key

For HTTP Results, each `lanes` entry maps a lane identifier to a result key of one to 32 characters. Use distinct keys when a client needs to distinguish returned types without consulting `result_types`; leave a lane unmapped to use its lane type as the key. In a single-lane service, the top-level `laneName` takes precedence over the `lanes` mapping, so set it only when every arriving result should use the same key.

A result key cannot be `result_types`, `name`, `path`, `metadata`, `objectId`, `error`, `status`, `tokens`, `controlId`, `address`, `traceId`, `token`, `resolved`, `engineKey`, `converged`, `ignored`, `team`, `version`, `appId` or `credentials`: the result object already holds those, so lane data under one of them would be overwritten or break the node. Rename any existing lane mapped to one of these keys before deploying or running against an upgraded server. Saving the node, or validating it on its own, refuses such a key. Validating a whole pipeline does not run node validators, so this check is not part of it: a pipeline file that maps a lane to such a key still starts, and a call then fails, naming the key, whenever its effective result key is reserved: always for a reserved key a lane actually uses in the `lanes` mapping, which a call cannot change (for a lane listed more than once, its last complete entry, one naming both the lane and a result key, is the one used and the one checked; an entry missing either is ignored, so it neither counts nor hides an earlier entry's reserved key); for a reserved `laneName`, unless the call sets its own `laneName` to an ordinary key. A call that sets its own `laneName` to a reserved key fails the same way.

### Returning media by value or by reference

Return Image, Return Audio and Return Video each have two more settings. Both are per-call parameters, so a pipeline can let each request choose; an agent cannot set them.

- **Return the image / audio / video** (`returnBy`): `value` (the default) or `reference`. By value puts the stream's bytes in the result as base64. By reference writes the stream to the caller's `.tmp` folder chunk by chunk as it arrives (it is never held whole in memory) and returns its path, with a link when the store can give one (a local store without a base URL cannot; the entry then holds the path alone). A caller with no `.tmp` (the files door refuses, as for a caller with no user identity) is refused by reference: the object fails with the door's error, and nothing falls back to by value. Choose by reference for large media, for a caller that saves or forwards the file, and whenever the result is kept (a saved conversation, a trace): the path costs a few hundred bytes where the base64 costs a third more than the file.
- **Link valid for** (`linkValidity`, shown for by reference only): 5 minutes (the default), 15 minutes or 1 hour, the server's cap. The file stays after its link expires: anyone holding the path mints a new link with the SDK's `fsGetUrl` / `fs_get_url`.

A pipeline lets each request choose them by declaring both in its `parameters` map, as the agent pipelines declare `model`: `"parameters": {"returnBy": "response_image_1.returnBy", "linkValidity": "response_image_1.linkValidity"}`. A call that passes `params={"returnBy": "reference", "linkValidity": 3600}` then gets that for this call only, over whatever the node has saved (saved, the link sits under its choice: `{"returnBy": "reference", "reference": {"linkValidity": 900}}`); a value the setting does not offer is refused before the call runs, naming the parameter.

By value is honoured only for a stream smaller than 16 MiB. A stream that reaches 16 MiB is switched to by reference at the chunk that reaches it, so the node never holds more than 16 MiB of one stream; this applies to the HTTP Results service's media lanes too, which have no setting of their own. When the caller has no `.tmp` to store it in (the files door refuses, as for a caller with no user identity), the stream stays by value, base64, and a warning is logged, up to 64 MiB: a stream that passes 64 MiB fails its object, and what was held is released. The 64 MiB is the object's, over all its streams held this way: streams each under it whose sum passes it fail the object too, and the earlier ones are taken out of the result. The refusal holds for the rest of the object: every stream it held this way is released, and any later chunk or end of a media stream of that object is refused, with nothing held and no entry made.

**No second copy.** A media node that stores its item from the start names the stored file in the stream's `BEGIN` description (`path`, beside `origin: "generated"` and `size`). By reference, such a stream is not written again when the media base of the same run stored that file (the record is the run's own, kept per engine process and forgotten when the run's binding ends; a run with no caller keeps none, and its stream gets its own copy): the node checks, at the stream's end, that every declared byte arrived, that the stored file holds exactly that many, and that the stream's bytes are the ones the media base stored (their SHA-256), then returns that file's path with a link of its own validity. Such a stream is only counted and hashed as it arrives, never held or written. A path the media base of this run did not store (any other file of the caller's, named by any other producer, or a name another run recorded) is not trusted: the stream gets its own copy. The check compares the stream with what the media base wrote, not with the file's bytes when it is returned: a node of the same run that rewrites the stored file in place, at the same size, is not detected. A node that changes a stream between the two describes its own output, with the producer's description nested under `source`, so a changed stream carries no top-level `path` and gets its own copy. Should a stream arrive under its producer's description with a different length or other bytes, or the file not be there or not be one this run can open, the object fails with an error saying the stored file is not this stream, and nothing is written. By value ignores the stored path.

The file is named `.tmp/<random id>.<ext>`, directly in the folder, with the extension of the stream's mime type (`.bin` when none is known). A stream that does not finish (cut short, its object failed, its request cancelled) is discarded: its partly written file is never committed and nothing is returned for it, as a by-value stream's buffer is dropped. Nothing deletes what is in `.tmp` yet; copy out a file that must be kept.

`returnBy` is not the question's `mediaReturn`: the two decide two different outputs. `mediaReturn` decides how media appears in an answer, and is read by the node that answers the question; `returnBy` decides how this node returns its raw media lane, and these services receive only the stream, never the question.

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

`tokens` holds the token counts of the answers in this result, summed over them: `input`, `output`, `cache_read` and `cache_creation`. Each answer also carries its own counts inside its entry. It is absent when no answer reported counts (a cached answer, a model that reports none), so a missing key means "not known", not zero. A count that is not a number, or is larger than 2,147,483,647 (the largest whole number the result holds), is left out of the sum. An answer of the turn path (an entry with `message`) carries its own `tokens` inside the entry and is not part of this sum. `tokens` is not a lane, so it has no entry in `result_types`.

An answers entry, in the items form:

```json
{
  "answer": [
    { "type": "text", "value": "Here is the chart." },
    { "type": "image", "value": { "mimeType": "image/png", "path": ".tmp/4f1c.png" } }
  ],
  "expectJson": false,
  "tokens": { "input": 120, "output": 18 },
  "stopReason": "end_turn"
}
```

A failed answer has no items and carries `error` (`{"code", "message", "reason"}`) instead.

For the multimedia lanes (`image`, `audio`, `video`) returned by value, each array element is a media entry with the same shape — its type under `mimeType`, as by reference, the base64 stream under the lane key, plus the stream descriptor:

```json
{
  "mimeType": "image/png",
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

Returned by reference, the entry is the media value of the item model, with the same `metadata`:

```json
{
  "mimeType": "image/png",
  "path": ".tmp/9b2e5d0c7a3f4e1b8c6d2a1f0e9b8c7d.png",
  "url": "https://...",
  "urlExpires": "2026-12-24T18:05:00Z",
  "metadata": { "...": "..." }
}
```

`path` is the caller's own path for the file. Read it through a handle: in Python `handle = (await client.fs_open(path))['handle']`, then `await client.fs_read(handle, offset)` until it returns empty bytes, then `await client.fs_close(handle)`; in TypeScript `const { handle } = await client.fsOpen(path)`, then `await client.fsRead(handle, offset)` until it returns an empty array, then `await client.fsClose(handle, 'r')`; `url` is a plain GET link valid until `urlExpires` (UTC). When the store cannot give a link (a local store without a base URL) the entry has the path only, with no `url` and no `urlExpires`, and a warning is logged: the path still reads the file, but that store mints no link from it either. The path names the caller's own `.tmp`; on a run with no caller the file is in the `.tmp` of whoever the run belongs to.

The `metadata` object is **what the producing node said about the stream, as it said it** — its own description, parsed from the media `BEGIN` and handed over unchanged. There is no projection and no sanitizing: a description has no fixed shape, so there is nothing to project it into, and whichever keys that producer chose is what a caller sees. Expect the media detail it knows (mime, size, dimensions, duration, codec), `origin`, `stream_index`, and the nested `source` chain, which chains back through each transform hop to the original media, nested to any depth. Expect them only from a producer that sends them: a node's own README states what it sends, and this node adds nothing of its own. `metadata` is omitted entirely when the stream arrives with no description at all.

This node filters nothing, so **a caller must not rely on any key being absent**. Identity fields - `objectId`, `chunkId`, `parent`, `permissionId`, `signature`, `nodeId` - reach a caller if a producer sends them. No producer in this repository does, and the end-to-end case asserts that on what reaches the wire, but that is a fact about today's producers rather than a guarantee of this node's: the description contract allows any key, and a filter here would be the fixed key list the contract does without.

### HTTP status codes

The status code comes from the HTTP door the request arrived on, not from this node. See the status table in the [Webhook node's notes](/nodes/webhook#notes). A `200` does not mean every item succeeded: check each entry under `data.objects`, not only the status code.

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
| `returnBy` | `string (selector)` | **Return the audio**<br/>By value puts the audio's bytes in the result as base64. By reference stores it in the caller's .tmp folder as it arrives and returns its path, with a link when the store can give one (a local store with no base URL cannot: the result then holds the path alone); a caller with no .tmp folder is refused by reference. Chosen by value, audio of 16 MiB or more is returned by reference all the same, unless the caller has no .tmp folder to store it in: then it stays by value up to 64 MiB, and the request fails past that.<br/>One of: `value`, `reference` | `"value"` |
| `reference.linkValidity` | `integer` | **Link valid for**<br/>How long the returned link opens the file. The file stays after the link expires; its path mints a new link. | `300` |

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
| `returnBy` | `string (selector)` | **Return the image**<br/>By value puts the image's bytes in the result as base64. By reference stores it in the caller's .tmp folder as it arrives and returns its path, with a link when the store can give one (a local store with no base URL cannot: the result then holds the path alone); a caller with no .tmp folder is refused by reference. Chosen by value, an image of 16 MiB or more is returned by reference all the same, unless the caller has no .tmp folder to store it in: then it stays by value up to 64 MiB, and the request fails past that.<br/>One of: `value`, `reference` | `"value"` |
| `reference.linkValidity` | `integer` | **Link valid for**<br/>How long the returned link opens the file. The file stays after the link expires; its path mints a new link. | `300` |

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
| `returnBy` | `string (selector)` | **Return the video**<br/>By value puts the video's bytes in the result as base64. By reference stores it in the caller's .tmp folder as it arrives and returns its path, with a link when the store can give one (a local store with no base URL cannot: the result then holds the path alone); a caller with no .tmp folder is refused by reference. Chosen by value, a video of 16 MiB or more is returned by reference all the same, unless the caller has no .tmp folder to store it in: then it stays by value up to 64 MiB, and the request fails past that.<br/>One of: `value`, `reference` | `"value"` |
| `reference.linkValidity` | `integer` | **Link valid for**<br/>How long the returned link opens the file. The file stays after the link expires; its path mints a new link. | `300` |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/response)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
