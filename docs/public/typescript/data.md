---
title: Sending Data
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

## Fields of your own: `customMetadata`

Put fields of your own (an owner, a sensitivity label, a source link) in the object
info under `customMetadata`, a map of names to JSON values. Every chunk made from the
document carries them in its metadata, and a vector store that keeps metadata stores
them with the chunk:

```typescript
await client.send(token, data, { name: 'a.pdf', customMetadata: { owner: 'alice', sensitivity: 'high' } });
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

## Choosing

| You have | Use |
| --- | --- |
| A string or `Uint8Array` in memory | `send()` |
| Browser `File` objects, want per-file results + progress events | `sendFiles()` |
| Chunked/incremental data, or very large payloads | `pipe()` |
| A chat-source pipeline | [`chat()`](/clients/typescript/chat) |
