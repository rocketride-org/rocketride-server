---
title: Execution Model
sidebar_position: 5
description: A pipeline describes what to run; the execution model is how the engine runs it. Data lanes carry data between nodes; control links join agents to helpers.
---

# Execution model

A [pipeline](/concepts/pipelines) describes _what_ to run; the execution model
is _how_ the [engine](/concepts/runtime-engine) runs it. Two mechanisms move
work through the graph: **data lanes** carry data between nodes, and **control
connections** let agents invoke their helpers.

## Data lanes

A **lane** is a typed channel between two nodes. A node declares the lanes it
consumes in its `input` array; the engine routes each output lane to the inputs
that ask for it.

```json
"input": [{ "lane": "questions", "from": "qdrant_1" }]
```

This reads: _take the `questions` lane produced by `qdrant_1` as my input._

### Lane types

Lanes are typed, and the type must match across a connection. This is the
complete lane table: lanes are a closed set fixed by the engine, and a node
only chooses which of them it accepts (see each node's entry in [Nodes](/nodes)):

| Lane        | Carries                          | Accepted by                                              |
| ----------- | -------------------------------- | -------------------------------------------------------- |
| `questions` | Queries flowing toward a model   | LLMs, vector stores (for retrieval), agents              |
| `answers`   | Model responses flowing back     | `response` target, nodes expecting generated text        |
| `documents` | Vector-ready chunks              | Vector store `documents` input                           |
| `text`      | Plain text content               | Preprocessors                                            |
| `tags`      | Structured metadata / parameters | Parsers                                                  |
| `image`     | Image content                    | Vision nodes                                             |
| `audio`     | Audio streams                    | Audio nodes                                              |
| `video`     | Video streams                    | Video nodes                                              |
| `table`     | Structured / tabular data        | Extractors, table-aware preprocessors                    |
| `json`      | JSON payloads                    | `response` target                                        |
| `words`     | Word-level tokens                | Engine-defined; no catalog node consumes it today        |
| `classifications` | Classification results     | Engine-defined; no catalog node consumes it today        |
| `classificationContext` | Context for a classification pass | Engine-defined; no catalog node consumes it today |

### Lane flow rules

- **Type compatibility**: the output lane of one node must match the input lane
  of the next. A `text` output feeds a `text` input; mismatched lanes are a
  pipeline error.
- **Transformation**: many nodes change the lane type. A preprocessor turns
  `text` into `documents` (vector-ready chunks); a text embedding node enriches
  `documents` with vectors for a store (media embedding nodes turn `image`/
  `video` into `documents`); an LLM turns `questions` into `answers`.
- **Fan-in**: a node can consume the same lane from several upstream nodes by
  listing multiple entries in `input`. A `response` node, for example, can merge
  `answers` from several agents.

```json
"input": [
  { "lane": "answers", "from": "agent_rocketride_1" },
  { "lane": "answers", "from": "agent_crewai_1" }
]
```

### Media stream descriptions

A node that opens an `image`, `audio`, or `video` stream sends a flat JSON
description on `BEGIN` (no `{type, metadata}` envelope and no `type` lane
marker; keys such as `origin`, `stream_index`, and `resource_name` sit at the
top level, and `size` is omitted when unknown). The `response` node returns that
description verbatim in `metadata` (or omits `metadata` when none was sent or
the description is empty).
`RR_STREAM_DESCRIPTOR` and `ROCKETRIDE_STREAM_DESCRIPTOR` are removed and
ignored if set.

## Control connections

Data lanes are not the only wiring. Agents (and other nodes with an `invoke`
field) reach their LLM, tools, and memory through **control connections**
instead of lanes, see [Agents & tools](/concepts/agents-tools-skills). Control
connections form a side channel: the engine resolves them at startup so an
agent can call a tool mid-run without that tool ever sitting on a data lane.

## How a run flows

The engine streams; it does not run the graph stage by stage. Once a pipeline
starts:

1. Data enters at a **source** (a `webhook`, a `chat` stream, a file).
2. Each node processes data as it arrives and emits onto its output lanes.
   Independent branches run **concurrently** across threads.
3. Agents loop, calling their LLM and tools over one or more **waves** of
   reasoning, until they produce a result. For `agent_rocketride`, `max_waves`
   caps how many reasoning cycles it may take.
4. Results stream out through a **target** (typically a `response` node) back to
   the client as they are produced.

Because data streams rather than buffering, results can begin returning before
the whole input is consumed, which is what makes conversational `chat()` flows
feel live.

## How the engine parallelises

The engine is written in C++ and runs each engine process on its own thread pool,
bounded by the engine's concurrency cap (`threads` in `use()` for spec runs,
`threadCount` in engine config, default `64`; published engines use the policy
thread count and ignore a caller's `threads` value). Controls with the same
pipeline shape share an engine and its data connection, so their requests share
that connection's slot semaphore. Up to that cap, concurrent requests do not
queue behind each other — the engine spawns an independent execution context for
each incoming task, so a slow request (a large document going through OCR,
embedding, and an LLM call) does not block a fast one (a short question answered
directly by the LLM).

Every active data pipe holds one of those `threadCount` slots on the engine's
data connection from `pipe.open()` until `pipe.close()` succeeds or a close that
reports `TASK_CANCELLED` finishes cleanup (or until the idle reaper reclaims an
inactive pipe after 60 seconds of inactivity before close starts; once close
reaches the server, the pipe leaves the reaper's map, so if a pipe-bound call
stays blocked — including when a client request timeout makes `pipe.close()`
fail — the slot stays held until that work finishes). If open pipes occupy every slot on an engine — including pipes opened through
another control sharing the same engine — subsequent `send()`, `chat()`,
standalone `client.tool()`, and `pipe.open()` calls on that engine wait silently
(with no busy status or warning) until a pipe closes, is reaped, or a
caller-configured timeout (a standalone `client.tool()` per-call timeout or a
client-wide request timeout) expires (`DataPipe.tool()` reuses its own open
pipe's slot). Close idle pipes promptly or, for spec runs, start the run with a
higher `threads` count.

### Streaming execution

Nodes process data **as it arrives**, not after the full upstream output is
available. When a preprocessor splits a 100-page document into 200 chunks, the
embedding node starts embedding chunk 1 while the preprocessor is still
producing chunk 2. The vector store starts upserting while the embedder is
computing later chunks. This keeps memory usage low and reduces end-to-end
latency, especially for large documents.

### Vector store batching

Vector stores (Qdrant, Pinecone, Milvus, Weaviate, etc.) accumulate chunks and
flush them in batches rather than upserting one at a time. A batch flushes when
it reaches either a chunk-count limit or a payload-size limit, whichever comes
first. The exact thresholds are backend-specific: for example, Qdrant flushes at
500 points or its payload limit, while Pinecone and Milvus use different
chunk-count defaults.

For small documents that produce few chunks, the flush happens at pipeline
completion. For large document sets, flushing starts mid-run and reduces peak
memory. Tuning batch size is covered in [Performance](/guides/performance).

Every run is also recorded to a durable run log as it executes — chapters,
traces, and console output you can replay after the run is gone. The
[Observability guide](/guides/observability) covers that side of execution.

## Next steps

- [Agents & tools](/concepts/agents-tools-skills): control connections in
  depth.
- [Nodes](/concepts/nodes): what sits on each lane.
- [WebSocket protocol](/connect/websocket): how clients feed and read a run.
- [Observability](/guides/observability): the run-log DVR, trace levels, and every monitoring surface.
- [Pipeline JSON reference](/reference/pipeline-reference): the `input`, `lane`, and
  `control` fields.
