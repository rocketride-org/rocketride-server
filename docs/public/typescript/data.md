---
title: "Sending Data (TypeScript SDK)"
sidebar_label: Sending Data
description: "Send data to a running pipeline from TypeScript: one-shot sends, concurrent file uploads with progress, and chunked streaming."
sidebar_position: 5
---

# Sending Data

Get data into a running pipeline: one-shot sends, concurrent file uploads with
progress, and chunked streaming. Method tables in the
[API reference](/clients/typescript/reference#data).

`send()` / `sendFiles()` / `pipe()` target pipelines whose **source** is `webhook`
or `dropper`. If your pipeline source is `chat`, use
[`client.chat()`](/clients/typescript/chat) instead.

## One-shot: `send()`

Use when you have the full payload in memory. It opens a pipe, writes once, closes,
and resolves to the pipeline result:

```typescript
const result = await client.send(token, 'Hello, pipeline!', { name: 'greeting.txt' }, 'text/plain');
```

If the MIME type is omitted the payload is sent as `application/octet-stream` —
there is no auto-detection. An optional `onSSE` callback receives server-sent
events for the transfer.

## Files: `sendFiles()`

Uploads browser `File` objects through a worker pool capped at `maxConcurrent`
(default 5, validated positive integer). Results resolve in the same order as
`files`:

```typescript
const files = [new File([content1], 'a.md'), new File([content2], 'b.md')];
const uploadResults = await client.sendFiles(
	files.map((file) => ({ file })),
	token
);
console.log('Uploaded:', uploadResults.filter((r) => r.action === 'complete').length);
```

Each entry is `{ file, objinfo?, mimetype? }`. Watch progress by subscribing to
`apaevt_status_upload` events ([Events](/clients/typescript/pipelines#events))
— bodies carry `filepath`, `bytes_sent`, `file_size`.

## Streaming: `pipe()`

Use `pipe()` when data arrives incrementally or is too large to hold in memory. One
streaming upload is **open → write (one or more) → close**; `close()` resolves to
the processing result and is a no-op if already closed. Writes take `Uint8Array`
chunks.

```typescript
const pipe = await client.pipe(token, { name: 'large.csv' }, 'text/csv');
await pipe.open();
const rl = createInterface({ input: createReadStream('large.csv') });
for await (const line of rl) {
	await pipe.write(new TextEncoder().encode(line + '\n'));
}
const result = await pipe.close();
```

A large buffer you already hold goes faster as a stream of frames:
`await pipe.writeStreamed(buffer)` cuts it into frames and waits for an
acknowledgement per window of frames instead of one per chunk. One call is one write
to the pipeline, in its place among the pipe's other writes. It needs a server that
names `stream` in `serverFeatures`; `send()` checks that and streams by itself, so
call it only on a pipe of your own. See
[Streamed writes](/connect/websocket#streamed-writes-rrext_write_stream) for the protocol.

`close()` takes its turn among the pipe's writes: called while a write is still out (not
awaited, or one of a `Promise.all`), it is sent once that write has settled, so it never
reaches the server ahead of the write's data. If that write failed, `close()` still
releases the pipe and answers as the server left the object: after a streamed write that
did not finish it rejects with `PipeException` code `TASK_CANCELLED`, never a result.

A request has no timeout of its own: a write resolves when the pipeline has processed
it, however long that takes (a `requestTimeout` configured on the client still applies).
To stop one, call `cancel()` from a timer. Cancellation is cooperative and takes effect
at the next node boundary: the pending write rejects with a `PipeException` whose `code`
is `TASK_CANCELLED` once the node running its current step finishes, and a cancel during
the last node lets that write complete. `close()` still runs and releases the pipe.

A pipe's trace level is part of its transaction, like its object and MIME type: pass a
`PipelineTraceLevel` (`'none'`, `'metadata'`, `'summary'` or `'full'`) as `pipe()`'s last
argument and the engine binds that pipe at it, from `open()` to `close()`, so its FLOW
events follow it even on an engine every caller of a published pipeline shares. Without
one the control's own level applies, which is `none` on a published pipeline.

```typescript
const pipe = await client.pipe('acme.docBrain', { name: 'q1' }, 'text/plain', undefined, onSSE, undefined, undefined, 'full');
```

Getters: `isOpened` and `pipeId` (server-assigned after `open()`). `pipe()` and the
pipe itself accept an `onSSE` callback for server-sent events, and
`DataPipe.tool()` invokes a pipeline tool function through the pipe — see the
[reference](/clients/typescript/reference#datapipe).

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
pipe's slot). Close idle pipes promptly (for example in a `finally` block) or,
for spec runs, increase `threads`.

## Choosing

| You have | Use |
| --- | --- |
| A string or `Uint8Array` in memory | `send()` |
| Browser `File` objects, want per-file results + progress events | `sendFiles()` |
| Chunked/incremental data, or very large payloads | `pipe()` |
| A chat-source pipeline | [`chat()`](/clients/typescript/chat) |
