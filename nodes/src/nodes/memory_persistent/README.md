# memory_persistent

A RocketRide filter node designed to carry session memory across pipeline work
by `session_id`. Do not pick it for conversation memory until questions can
carry a `session_id`; use `memory_internal` for temporary, instance-scoped agent
scratch space.

Experimental: a `Question` has no metadata field today, so no `session_id`
reaches the node and it stores nothing. To continue a conversation, send the
history with each question.

## About Redis

Redis is an optional backend this node uses for session values, metadata, and
operation history. Select it when memory must outlive the Python process; the
default backend keeps the same data in the node's state, which the server holds.

## What it does

Intended behavior, once a question can carry a `session_id` (today nothing is
stored): on the `questions` lane, the node resumes or creates the session named in
question metadata and attaches its stored values as `memory_context` before
forwarding the question. On the `answers` lane, it writes the answer text to
`last_answer`, increments `answer_count`, and forwards the answer unchanged.
Once that works, choose it over `memory_internal` when this lane-based session
context, a Redis backend, or configurable expiry is needed.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `questions` | `questions` | Attach non-empty session context from memory, then forward the question. |
| `answers` | `answers` | Store the answer for its session, then forward it. |

## Profiles

Default: `memory` (**In-Memory (testing)**), which keeps the sessions in the
node's state.

| Profile | Backend | Session lifetime |
| --- | --- | --- |
| `memory` *(default)* | The node's state | Up to seven days after the last write. |
| `redis` | The Redis of a connection chosen in Settings > Agent Connections | 24 hours. |

Start with `memory`, then select `redis` when fifteen sessions per caller are
not enough, and name a Persistent memory (Redis) connection that holds the
Redis server's address and login.

## Configuration

Choose a backend first. The default keeps sessions in the node's state, which
the server stores for the caller, so any engine replica serves the next call;
it holds at most 15 sessions per caller and keeps a session at most seven days
after its last write. A Redis deployment needs a Redis connection and a
retention policy. The history cap, auto-summarization and session TTL are
per-call parameters. The generated schema below is the complete field
reference.

### Backend

`backend` accepts `memory` or `redis` and defaults to `memory`. The memory
backend keeps each session as one value of the node's state, plus one index
of the sessions, under the keys `memory_persistent.session:<id>` and
`memory_persistent.sessions`. A scope holds at most 64 state keys, shared by
every node of every pipeline that reaches it, so this node keeps at most 15
sessions per caller (a quarter of them), and the server, not the engine
process, holds them. Switch to `redis` for more sessions or for a retention
policy of your own.

### Whose sessions

A session is one caller's conversation. A call with a caller (a chat, a
webhook) keeps its sessions in that caller's own scope, whichever rung
answered it: two people calling one team deployment with the same
`session_id` have two separate sessions. A run with no caller (a listener or
a scan) keeps them in the scope of the rung it was started from. The memory
nodes of one caller's pipelines share the caller's sessions when they use the
same backend: the same `session_id` sent to two pipelines continues one
conversation when both nodes use `memory`, or both use `redis` and reach the
same Redis server. A `memory` node and a Redis node keep separate stores, so
the same `session_id` names two conversations there.

### Redis connection

The `redis` backend reaches Redis through a Persistent memory (Redis)
connection chosen in Settings > Agent Connections. The connection holds the
server's host and port (6379 when it names none), with a username, password
and TLS switch where the server takes them; an empty password is a server
with no authentication. The node connects with the connection's values only
and sends the password only to that server, while the session TTL and the
history settings stay the node's own. Keep the memory backend selected when
no reachable Redis service is available.

### Session TTL (hours)

`session_ttl_hours` controls the TTL assigned when a new session is created.
The default `0` means no expiry; a value greater than zero expires all data,
keys, history, and metadata for that session together. Set a positive value
when stale context should be discarded automatically. With the state backend
no value outlives the state store's seven-day ceiling: a session record is
written with its remaining TTL, and a session with no TTL (or a longer one)
lives seven days, less an hour, after its last write; the index of sessions
is rewritten before any record could outlive it. Redis aligns the backend
keys with the session metadata TTL.

### History retention

Each stored value, counter increment, and clear operation records an operation
entry rather than the value itself. `max_history` defaults to `100`. When
`auto_summarize` is on (the default), the node checks after successful writes
and increments; if history exceeds that limit, it keeps the newest half and
replaces the older entries with one summary containing operation counts and
touched keys. Raise the limit to keep more recent operation detail; lower it
to bound history earlier. A clear is recorded but does not itself trigger the
summarization check.

## Authentication

The login is the Redis connection's only; no password is a setting of the
node. Give the connection a password only when the target Redis server
requires one, and a username for a server with access control lists. The
`memory` backend holds no secret and takes no connection.

## Notes

### Session handling

A question or answer without a truthy metadata `session_id` passes through
without session storage, except that an answer can reuse the session ID seen on
the current question. Missing sessions are created on first use. Session IDs
must be 1–128 ASCII alphanumeric characters, hyphens, or underscores; keys
must be 1–256 characters from that set plus dots. Invalid session IDs are
logged and the affected question or answer is forwarded unchanged.

When a session has values, `questions` attaches every stored key and value as
`metadata['memory_context']`; an empty session adds no context. Answers use
`getText()` when available, otherwise their string representation, before
storing it as `last_answer`. Counter updates are lock-protected in memory and
use Redis `INCRBY` with the Redis backend.

### Backend behavior

Both backends return deep copies for stored values and history entries. Redis
serializes stored values as JSON under the caller's key prefix,
`rr:memory:@<namespace>`: the namespace is a random id the node creates on the
caller's first call and keeps in the caller's node storage, at
`.node-storage/memory_persistent/redis-namespace.json` in the caller's files,
so two callers whose calls reach the same Redis and name the same session ID
keep separate sessions. Deleting that file starts a new namespace, and the
sessions stored under the old one are no longer reachable. Versions before
the namespace kept Redis sessions under `rr:memory:<session id>`, one space
for every caller of the Redis server; after the upgrade each caller starts in
a namespace of their own, so those sessions are not continued. They stay in
Redis until their own TTL ends, and the node never reads them back: they were
every caller's, and reading them would hand one caller's conversation to
another. The state backend
stores JSON in the node's state, which the server keys by caller. The Redis
connection is opened once per control and closed when the control ends.

## Upstream docs

- [Redis documentation](https://redis.io/docs/latest/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `backend` | `string (selector)` | **Backend**<br/>Storage backend: redis (production: the address and login are the node's Redis connection's, chosen in Settings > Agent Connections; the session and history settings are still the node's own) or memory (testing)<br/>One of: `memory`, `redis` | `"memory"` |
| `max_history` | `integer` | **Max History Entries**<br/>Maximum history entries per session before auto-summarization | `100` |
| `auto_summarize` | `boolean` | **Auto-Summarize**<br/>Automatically summarize older history entries when limit is reached | `true` |
| `memory.session_ttl_hours` | `number` | **Session TTL (hours)**<br/>How long sessions persist before auto-expiry (0 = no expiry) | `0` |
| `redis.session_ttl_hours` | `number` | **Session TTL (hours)**<br/>How long sessions persist before auto-expiry (0 = no expiry) | `24` |

## Dependencies

- `redis`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/memory_persistent)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
