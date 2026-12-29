---
title: "Sending Data (Python SDK)"
sidebar_label: Sending Data
description: "Send data to a running pipeline from Python: one-shot sends, file uploads with progress, and chunked streaming."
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
files = ['doc1.md', 'doc2.md', ('doc3.json', {'tag': 'export'}, 'application/json')]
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

A large buffer you already hold goes faster as a stream of frames:
`await pipe.write_streamed(buffer)` cuts it into frames and waits for an
acknowledgement per window of frames instead of one per chunk. One call is one write
to the pipeline, in its place among the pipe's other writes. It needs a server that
names `stream` in `serverFeatures`; `send()` checks that and streams by itself, so
call it only on a pipe of your own. See
[Streamed writes](/connect/websocket#streamed-writes-rrext_write_stream) for the protocol.

`close()` takes its turn among the pipe's writes: called while a write is still out (on
another task, or not awaited), it is sent once that write has ended, so it never reaches
the server ahead of the write's data. If that write failed, `close()` still releases the
pipe and answers as the server left the object: after a streamed write that did not
finish it raises `PipeException` code `TASK_CANCELLED`, never a result.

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

**Concurrency slots:** each open pipe holds one of the engine data connection's
concurrency slots (`threads` in `use()` for spec runs, `threadCount` in engine
config, default `64`; published engines use the policy thread count and ignore a
caller's `threads` value) from `open()` until `close()` succeeds or a close that
reports `TASK_CANCELLED` finishes cleanup (once `close()` reaches the server,
the pipe leaves the idle reaper's map, so if a pipe-bound call stays blocked —
including when a client request timeout makes `close()` fail — the engine holds
the slot until that work finishes). Controls with the same shape share an engine and connection, so pipes opened through one control can
make requests through another wait. While open pipes hold all slots on an
engine, `send()`, `chat()`, standalone `client.tool()`, and further
`pipe.open()` calls wait silently (no busy status or warning) until a pipe
closes, the idle reaper reclaims an inactive pipe after 60 seconds of
inactivity, or a caller-configured timeout (a per-call `client.tool()` timeout
or client-wide request timeout) expires (`DataPipe.tool()` reuses its own open
pipe's slot). Close idle pipes promptly (prefer `async with`) or, for spec runs,
increase `threads`.

## Choosing

| You have | Use |
| --- | --- |
| A string or bytes in memory | `send()` |
| Files on disk, want per-file results + progress events | `send_files()` |
| Chunked/incremental data, or very large payloads | `pipe()` |
| A chat-source pipeline | [`chat()`](/clients/python/chat) |
