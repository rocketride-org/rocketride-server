---
title: Sending Data
sidebar_position: 5
---

# Sending Data

Get data into a running pipeline: one-shot sends, file uploads with progress, and
chunked streaming. Method tables in the
[API reference](/clients/python/reference#data).

`send()` / `send_files()` / `pipe()` target pipelines whose **source** is `webhook`
or `dropper`. If your pipeline source is `chat`, use
[`client.chat()`](/clients/python/chat) instead.

## One-shot: `send()`

Use when you have the full payload in memory. It opens a pipe, writes once, closes,
and returns the pipeline result:

```python
result = await client.send(token, 'Hello, pipeline!', objinfo={'name': 'greeting.txt'}, mimetype='text/plain')
```

If `mimetype` is omitted the payload is sent as `application/octet-stream` — there
is no auto-detection. An optional `on_sse` callback receives server-sent events for
the transfer.

## Files: `send_files()`

Uploads a list of files concurrently (at most `max_concurrent` at once, default 5) and returns
one `UPLOAD_RESULT` per file. Each entry is a path `str`, a `(path, objinfo)` tuple,
or a `(path, objinfo, mimetype)` tuple:

```python
files = ['doc1.md', 'doc2.md', ('doc3.json', {'name': 'doc3.json', 'customMetadata': {'tag': 'export'}}, 'application/json')]
upload_results = await client.send_files(files, token)
for r in upload_results:
    if r['action'] == 'complete':
        print('OK', r['filepath'])
    else:
        print('Failed', r['filepath'], r.get('error'))
```

Two things to know:

- `send_files` **requires an API key** on the client (it raises `RuntimeError`
  without one).
- A missing file raises `ValueError` (`'File not found: …'`).

Watch progress by subscribing to `apaevt_status_upload` events
([Events](/clients/python/pipelines#events)) — bodies carry `filepath`,
`bytes_sent`, `file_size`.

## Fields of your own: `customMetadata`

Put fields of your own (an owner, a sensitivity label, a source link) in the object
info under `customMetadata`, a map of names to JSON values. Every chunk made from the
document carries them in its metadata, and a vector store that keeps metadata stores
them with the chunk:

```python
await client.send(token, data, objinfo={'name': 'a.pdf', 'customMetadata': {'owner': 'alice', 'sensitivity': 'high'}})
```

- A value the engine, the node or the store sets wins over a field of the same name:
  `objectId`, `chunkId`, `parent`, `isDeleted` and the other metadata fields, a node's
  own fields (`page`), and the chunk text.
- Stores that keep each chunk's metadata store the fields too (for example Pinecone,
  Weaviate, Qdrant, Chroma and Milvus). Stores with fixed columns (for example Postgres
  and the RocketRide vector store) do not.
- Pinecone and Chroma take only flat values (Pinecone also takes a list of strings),
  so a nested object under `customMetadata` fails the write there.
- Do not use `vectorSize` or `modelName`: some stores read them as the embedding's
  size and model.
- An object info that names a field the engine sets (`version`, `instanceId`,
  `metadata`, `path`, ...) is refused with `objinfo field 'version' is set by the
  engine and cannot be sent`. Any other key that is not an object field is ignored.

## Streaming: `pipe()`

Use `pipe()` when data arrives incrementally or is too large to hold in memory. One
streaming upload is **open → write (one or more) → close**; `close()` returns the
processing result. The pipe reads files best in ~1 MB chunks and enforces `bytes`
payloads.

```python
pipe = await client.pipe(token, objinfo={'name': 'large.csv'}, mime_type='text/csv')
await pipe.open()
with open('large.csv', 'rb') as f:
    while True:
        chunk = f.read(64 * 1024)
        if not chunk:
            break
        await pipe.write(chunk)
result = await pipe.close()
```

`DataPipe` is also an async context manager — entering calls `open()`, exiting calls
`close()`:

```python
async with await client.pipe(token, mime_type='application/json') as pipe:
    await pipe.write(b'{"key": "value1"}')
    await pipe.write(b'{"key": "value2"}')
```

A request has no timeout of its own: a write returns when the pipeline has processed
it, however long that takes (a `request_timeout` configured on the client still
applies). To stop one, call `cancel()` from another task. Cancellation is cooperative
and takes effect at the next node boundary: the pending write fails with a
`PipeException` whose `code` is `TASK_CANCELLED` once the node running its current step
finishes, and a cancel during the last node lets that write complete. `close()` still
runs and releases the pipe.

A pipe's trace level is part of its transaction, like its object and MIME type: pass
`pipeline_trace_level` (a `PipelineTraceLevel`: `'none'`, `'metadata'`, `'summary'` or
`'full'`) to `pipe()` and the engine binds that pipe at it, from `open()` to `close()`, so
its FLOW events follow it even on an engine every caller of a published pipeline shares.
Without one the control's own level applies, which is `none` on a published pipeline.

```python
pipe = await client.pipe('acme.docBrain', mime_type='text/plain', on_sse=on_sse, pipeline_trace_level='full')
```

Properties: `is_opened` and `pipe_id` (server-assigned after `open()`). `pipe()` and
the pipe itself accept an `on_sse` callback for server-sent events, and
`DataPipe.tool()` invokes a pipeline tool function through the pipe — see the
[reference](/clients/python/reference#datapipe).

## Choosing

| You have | Use |
| --- | --- |
| A string or bytes in memory | `send()` |
| Files on disk, want per-file results + progress events | `send_files()` |
| Chunked/incremental data, or very large payloads | `pipe()` |
| A chat-source pipeline | [`chat()`](/clients/python/chat) |
