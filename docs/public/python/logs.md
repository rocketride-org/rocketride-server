---
title: Run Logs (client.log)
sidebar_label: Run Logs
sidebar_position: 8
---

# Run Logs — `client.log`

Every task writes a **run log**: one continuous JSONL event stream per task
identity (`project_id` + `source`, plus the scope: a `team_id` addresses that
team's DEPLOY continuum ([deploy runs](/clients/python/deploy) log into the
team's tree, readable by any teammate with monitor rights) while omitting it
addresses your own stream, where the optional `run_kind` picks between your dev
stream (the default) and your personal deploy stream: `'deploy'` without a
`team_id` addresses that continuum, as does `team_id` set to your own `=user/<uid>`;
`team_id` also takes a deployment row's audience unchanged, so `=org/<oid>`
addresses the org's deploy stream; `owner` — the run's owner as a task row or a
`streams()` entry carries it, `=user/<uid>`, `=team/<tid>` or `=org/<oid>` —
addresses that tree directly and wins over `team_id`; `version` opens a pinned
run's continuum). Individual runs are
**chapters** (tracks) inside the stream; there are no per-run log files. The log
survives disconnects and server restarts, powers replay of past runs through the
same panels that render live monitoring, and is retained by size (the last ~1 GB
of the stream), by a history age (30 days) and by count (at
most 4,096 segments; every run end seals at least one, so once 4,096 runs or
fewer have ended the oldest go even under the size and age limits). The oldest
data goes first: a run larger than the budget keeps its newest part, and a read
from its beginning returns `truncatedAtSeq`. `chapters()` lists only the newest
512 runs, even when older runs' data is still held.

A status event that has grown past the per-event cap (64 KB) is stored cut: it
carries `__truncated: true`, its `pipeflow` is always replaced by
`{"__truncated": true}` (even when cutting the lists below would have made it
fit), it keeps the newest `errors` and `warnings`, and every message cut short
ends with `…[truncated]`. Every entry a list keeps is a
real message: the body's `__truncatedCount` says how many of each list's
oldest entries were left out (`{"errors": 985}`). A status still too large
after that keeps every count, its state and its other scalar fields, and loses
its largest lists (emptied, and counted in `__truncatedCount`) and maps
(`{"__truncated": true}`) until it fits.

Streams are addressed by the plain identity tuple, never by task token (tokens
are credentials and appear nowhere in the log system).

## The DVR session — `open_event_stream()`

Opens a **DVR session** over one source continuum. It is the recommended way to consume
a run log. The session thinks in *positions* on the timeline; storage details
(segments, keyframes, deltas) are invisible and every event it delivers is fully
reconstructed.

The protocol is **seed-then-stream**: `seek(pos)` positions the session, the
`get_*()` calls seed your panels with state *as of* that position, and
`play(pos, speed, cb)` streams events strictly *after* what the seeds covered, no
gap, no duplicate. Speed `0` delivers as fast as possible, `1` is real time, `10`
is 10×. Playing from a past position auto-pins to live on catching the wall clock;
live is just the position pinned to now (`seek('live')`), not a separate mode.

```python
# Own dev stream (run_kind='deploy' for your personal @me published run);
# pass team_id='team-prod' for a team's deploy continuum, or the
# owner of a streams() entry (an org stream: owner='=org/<oid>'), plus version=12
# for a pinned run of version 12.
session = client.log.open_event_stream('proj-1', 'chat_1')

# Canonical startup: position, seed the panels, then roll.
await session.seek('live')
status = await session.get_status()  # state as of the position
console_lines = await session.get_console(500)  # exactly what the console showed
traces = await session.get_traces(50)  # all in-flight + last 50 closed
await session.play(None, 0, lambda item: fold(item['event']))

# Replay a past run at 10x from its beginning.
chapters = await session.get_chapters()
await session.play(chapters[0]['beginTime'], 10, lambda item: fold(item['event']))

# Drill into one trace (a call tree; fetched sparsely from exactly
# the segments that contain it).
detail = await session.get_trace(traces['closed'][0]['beginSeq'])

session.pause()  # freeze the position
session.close_event_stream()  # dispose
```

`get_traces(n)` errors when `n > 50`: the session exposes all in-flight traces
plus a sliding window of the 50 most recently closed; any older trace is still
reachable by seeking to a position inside its lifetime. `get_trace(trace_id)`
resolves a trace by its begin event's continuum seq (pass the trace's own
`beginSeq` from its `get_traces` summary, not the chapter's). That seq is the permanent identity (slot
ids recycle; `beginSeq` never does). Hosts that own a live subscription feed
arriving events to the session via `ingest_live(event)`; while pinned, arrival
paces delivery.

## `flow_calls()`

`flow_calls(events)` (`from rocketride import flow_calls`) pairs a run's `apaevt_flow`
enter and leave events into one row per component call, with its time, result and
tokens. Pass `get_trace()`'s `events`, or a monitor's `flow` events as they arrive.
Trace the run with `pipeline_trace_level` on `chat()` or `pipe()`; any level
but `'none'` emits the events, and `'full'` adds `type` and `tokens`. An agent's model
and tool calls are rows with lane `invoke`.

```python
calls = flow_calls(detail['events'])
```

The run log cuts an event over 64 KB, so from `get_trace()` an agent's model calls
often come back with `truncated: True` and no `tokens`; read the monitor's live `flow`
events for tokens, where only a payload over 1 MB is cut. Calls to one component that
overlap in one request (parallel tool calls) can get each other's `end`, `seconds` and
`tokens`; per-component totals stay right.

## `streams()`

The continuum of one source in each scope you may read, each with its chapters: a
run of a pipeline you sent logs into your own tree, a team deploy (a scheduled run, for instance) into
that team's tree, an `@me` deploy into your tree again, an org run into the org's
tree (listed for org admins). `chapters()` reads one of them; `streams()` names them
all, tagged with the scope to pass on to `read()`. A pinned version's run
(`:<version>`) logs into a continuum of its own, which `streams()` does not list:
open it with `version`.

## `chapters()`

Returns the stream's timeline in one small read: each run's begin/end date-time,
starting sequence number and outcome, the activity spans for the timeline bar, the
retained window, and the retention horizon.

```python
timeline = await client.log.chapters('proj-1', 'chat_1')
for track in timeline['chapters']:
    print(track['beginTime'], track.get('endTime'), track.get('outcome'))
```

## `read()`

Ranged, paged event read over the continuum. Range forms: a sequence range
(`from_seq`/`to_seq`), a time range (`from_time`/`to_time`, omit `to_time` for "to
now"), or time-to-segment (`from_time` + `to_segment`). Responses are paged
(`max_events`/`max_bytes`, server-clamped): when `nextSeq` is present, pass it back
as `cursor` to continue. `types` filters event types server-side; a
`truncatedAtSeq` field means the request reached below the retention horizon.

```python
cursor = None
while True:
    page = await client.log.read('proj-1', 'chat_1', from_seq=0, cursor=cursor, types=['output'])
    for event in page['events']:
        print(event['body'].get('output', ''), end='')
    cursor = page.get('nextSeq')
    if cursor is None:
        break
```

Every event carries the continuum stamps in its **body**, the only place they
exist: `body['eventTime']` (epoch seconds, stamped once at engine ingress) and
`body['logSeq']` (catalog-seeded, a fresh stream starts at 1 and continues from
the recorded `lastSeq + 1` across runs and restarts; strictly monotonic):
identical live and on replay. The DAP envelope's own `seq` is per-connection
protocol bookkeeping and says nothing about the continuum.

## `segment()`

Fetches one segment's raw JSONL bytes, chunked by byte offset. This is the bulk replay
path. The server hands over the immutable segment content as-is, in
**whole-line-aligned chunks** (every response ends on a newline, so each chunk
parses standalone). Repeat with the returned `nextOffset` until `final`. The
segment table comes from `chapters()`.

```python
offset = 0
while True:
    chunk = await client.log.segment('proj-1', 'chat_1', 0, offset=offset)
    for line in chunk['data'].splitlines():
        if line.strip():
            handle_event(json.loads(line))
    if chunk['final']:
        break
    offset = chunk['nextOffset']
```

Prefer `segment()` over paged `read()` when consuming whole runs (replay, export);
use `read()` for filtered or narrow ranged queries.

## `delete()`

Destructive. `before_time` drops segments wholly older than the cutoff (chapters
trimmed, horizon advanced); `all` removes the entire stream including its control
file.

```python
await client.log.delete('proj-1', 'chat_1', before_time=time.time() - 86400)
await client.log.delete('proj-1', 'chat_1', all=True)
```

## Wire surface and permissions

All methods use the single `rrext_log` DAP command, dispatched by a `subcommand`
argument (`chapters`, `read`, `segment`, `delete`). Reads require `task.monitor`;
`delete` requires `task.control`. Those rights are checked against the OWNER the
request resolves to (`owner` when given, else `team_id`, else your own stream): your
own streams need them on your account; a team's (a team id or `=team/<tid>`) need
them among the permissions you hold on that team — a member with `task.monitor`
there reads its logs, deleting needs `task.control` there, and an org admin holds
every team permission; an org's (`=org/<oid>`, as `owner` or as `team_id`) are the
active org's admins'. Another user's personal streams, and another org's, are
refused, except to `sys.admin` and `internal` identities, which pass the owner
check. A key with an `endpoints` scope reaches only the streams of the addresses
inside it, whoever holds it. `open_event_stream()` is client-side
composition: it issues `chapters` and `segment` calls under the hood and
registers a live `rrext_monitor` subscription while open; it adds no wire
surface of its own.
