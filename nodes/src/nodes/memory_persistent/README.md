# memory_persistent

A RocketRide filter node that carries a conversation across pipeline calls.
Each call names its conversation with the per-call parameter `session_id`.
In front of an LLM or agent, the node adds the session's newest turns to the
question's history. After it, the node records the answer. Use
`memory_internal` instead for temporary, instance-scoped agent scratch space.

## About Redis

Redis is an optional backend this node uses for a session's turns and
metadata. Select it for more sessions, longer turns or a retention policy of
your own; the default backend keeps the same data in the node's state, which
the server holds.

## What it does

A session is one conversation: a list of turns, oldest first. Each question
and each answer is one turn. On the `questions` lane, the node opens the
session named by `session_id` (it creates the session on first use). It adds
the session's newest turns to a copy of the question's `history`, before any
history the caller sent, and forwards the copy. Every LLM and agent node
already sends `history` to the model. The node then records the question's
text as the session's next turn. On the `answers` lane, the node records the
answer's text as the session's next turn and forwards the answer unchanged.
A call with no `session_id` passes its question or answer through unchanged
and keeps nothing.

The engine refuses one node on both sides of an LLM or agent, because that is
a cycle. So use two nodes: one in front, one after. A pipeline's `parameters`
map gives each node's `session_id` a public name, and one public name has one
target, so the caller sends the same id under both names:

```json
{
  "components": [
    { "id": "chat_1", "provider": "chat", "config": {} },
    { "id": "memory_in", "provider": "memory_persistent", "config": {}, "input": [{ "lane": "questions", "from": "chat_1" }] },
    { "id": "agent_1", "provider": "agent_rocketride", "config": {}, "input": [{ "lane": "questions", "from": "memory_in" }] },
    { "id": "memory_out", "provider": "memory_persistent", "config": {}, "input": [{ "lane": "answers", "from": "agent_1" }] },
    { "id": "response_1", "provider": "response_answers", "config": {}, "input": [{ "lane": "answers", "from": "memory_out" }] }
  ],
  "parameters": { "session": "memory_in.session_id", "session_out": "memory_out.session_id" }
}
```

```python
await client.chat(token=token, question=question, params={'session': 'user-42', 'session_out': 'user-42'})
```

Choose it over `memory_internal` when a conversation must continue across
calls, on any engine replica.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `questions` | `questions` | Add the session's newest turns to the question's history, record the question as a turn, then forward the copy. |
| `answers` | `answers` | Record the answer as the session's next turn, then forward it. |

## Profiles

Default: `memory` (**In-Memory (testing)**), which keeps the sessions in the
node's state.

| Profile | Backend | Session lifetime |
| --- | --- | --- |
| `memory` *(default)* | The node's state | Up to seven days after the last write. |
| `redis` | Redis at `localhost:6379` | 24 hours. |
| `connection` | The Redis of a connection chosen in Settings > Agent Connections | 24 hours. |

Start with `memory`, then select `redis` when fifteen sessions per caller are
not enough; change its host and port to reach a Redis instance other than
the default `localhost:6379`. Select `connection` to use a Redis connection
chosen in Settings > Agent Connections instead of the node's own Redis
settings.

## Configuration

Choose a backend first. The default keeps sessions in the node's state, which
the server stores for the caller, so any engine replica serves the next call;
it holds at most 15 sessions per caller and keeps a session at most seven days
after its last write. A Redis deployment needs its connection values and a
retention policy. The session ID, the history cap and the session TTL are
per-call parameters. The generated schema below is the complete field
reference.

### Backend

`backend` accepts `memory`, `redis` or `connection` and defaults to `memory`. The memory
backend keeps each session as one value of the node's state, plus one index
of the sessions, under the keys `memory_persistent.session:<id>` and
`memory_persistent.sessions`. A scope holds at most 64 state keys, shared by
every node of every pipeline that reaches it, so this node keeps at most 15
sessions per caller (a quarter of them), and the server, not the engine
process, holds them. Switch to `redis` for more sessions or for a retention
policy of your own; `connection` is the Redis backend on a Redis connection.

### Whose sessions

A session is one caller's conversation. A call with a caller (a chat, a
webhook) keeps its sessions in that caller's own scope, whichever rung
answered it: two people calling one team deployment with the same
`session_id` have two separate sessions. A run with no caller (a listener or
a scan) keeps them in the scope of the rung it was started from. The memory
nodes of one caller's pipelines share the caller's sessions when they use the
same backend: the same `session_id` sent to two pipelines continues one
conversation when both nodes use `memory`, or both use Redis (`redis` or
`connection`) and reach the same Redis server. A `memory` node and a Redis
node keep separate stores,
so the same `session_id` names two conversations there.

### Redis connection

`redis_host`, `redis_port`, and `redis_password` are used only with the Redis
backend. The Redis profile uses `localhost` and port `6379`; change the host
and port to reach a deployed server. A non-empty password is passed to the
Redis client, while an empty password becomes no password. Keep the memory
backend selected when no reachable Redis service is available.

The `connection` backend reaches Redis through a Redis connection chosen in
Settings > Agent Connections. The connection holds the server's host and
port, with a username, password and TLS switch where the server takes them.
On that backend the node's own `redis_host`, `redis_port` and
`redis_password` are not used: it connects with the connection's values only
and sends the password only to that server, while the session TTL and the
history settings stay the node's own. The `redis` backend asks for no
connection and runs as before, an empty password included (a server with no
authentication).

### Session TTL (hours)

`session_ttl_hours` controls the TTL assigned when a new session is created.
The default `0` means no expiry; a value greater than zero expires the
session's turns and metadata together. Set a positive value
when stale context should be discarded automatically. With the state backend
no value outlives the state store's seven-day ceiling: a session record is
written with its remaining TTL, and a session with no TTL (or a longer one)
lives seven days, less an hour, after its last write; the index of sessions
is rewritten before any record could outlive it. Redis aligns the backend
keys with the session metadata TTL.

### History retention

`max_history` (default `100`) is how many of a session's newest turns the
node keeps and adds to the next question's history. Each append drops the
oldest turns past it. Set the same value on both nodes: the node in front
reads at most its own value, and each node trims to its own value when it
appends. Every turn is sent to the model with each question, and agents send
the history again on every planning step, so a lower value costs less.

On the `memory` backend a session is one state value of at most 512 KiB as
JSON. A session keeps its newest turns that fit in it, within `max_history`.
Redis has no such limit.

`auto_summarize` is retired. It stays declared, hidden from the config panel,
so a pipeline saved with it still starts. Nothing reads it.

## Authentication

For the `redis` backend, provide `redis_password` only when the target Redis
server requires a password. The node passes that non-empty value directly to
the Redis client; the source does not configure any additional authentication
mechanism. For a login kept out of the pipeline, select the `connection`
backend: a Redis connection, chosen in Settings > Agent Connections, holds the
host, port, username, password and TLS switch, and the node uses it in place
of its own Redis settings.

## Notes

### Session handling

Set `session_id` with each call, through the pipeline's `parameters` map. It
is not a tool argument, so a model cannot choose whose conversation it reads.
Session IDs must be 1–128 ASCII letters, digits, hyphens or underscores.
Missing sessions are created on first use; two first calls of one session at
once both continue the one session.

A turn keeps only the question's text, or the answer's text from `getText()`.
The question's `context`, `documents` and `instructions` are not stored.

### Failure modes

- An invalid session ID fails the call, and the message names the rule.
- A session the store cannot create fails the call with the store's reason.
  The `memory` backend holds at most 15 sessions per caller; the 16th fails
  with "Maximum sessions (15) reached". Use Redis for more.
- On the `memory` backend, a single turn larger than 512 KiB as JSON fails the
  call, and the message names the limit. The session keeps its earlier turns.
  The turn is never cut.
- A turn-mode question (one that carries `messages`) with a session fails the
  call: its caller keeps the conversation itself.
- The node records the question before the model answers. A run that fails
  leaves that question with no answer, so the next call sees two questions in
  a row.
- Both nodes need the same session ID under their two public names. If the
  answers-side name is missing, the session keeps only questions, with no
  error.
- Two calls in one session at the same time interleave their turns. No turn
  is lost on either backend.

### Backend behavior

Redis stores each turn as JSON in one list per session, under the caller's
key prefix,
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
another. Redis appends a turn and trims the list in one transaction on the
server, so appends from two replicas both land. The state backend stores
JSON in the node's state, which the server keys by caller, and appends under
the session's state lock. The Redis connection is opened once per control and
closed when the control ends.

## Upstream docs

- [Redis documentation](https://redis.io/docs/latest/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `backend` | `string (selector)` | **Backend**<br/>Storage backend: redis (production), a Redis connection (its address and login are the connection's, chosen in Settings > Agent Connections; the session and history settings are still the node's own) or memory (testing)<br/>One of: `memory`, `redis`, `connection` | `"memory"` |
| `session_id` | `string` | **Session ID**<br/>The conversation this call continues: 1 to 128 letters, digits, hyphens or underscores. Expose it in the pipeline's parameters map and send it with each call. Empty: the call keeps no conversation, and its question and answer pass through unchanged. | `""` |
| `max_history` | `integer` | **Max History Entries**<br/>How many of a session's newest turns (each question and each answer is one) the node keeps and adds to the next question's history | `100` |
| `memory.session_ttl_hours` | `number` | **Session TTL (hours)**<br/>How long sessions persist before auto-expiry (0 = no expiry) | `0` |
| `redis.redis_host` | `string` | **Redis Host**<br/>Redis server hostname | `"localhost"` |
| `redis.redis_port` | `integer` | **Redis Port**<br/>Redis server port | `6379` |
| `redis.redis_password` | `string` | **Redis Password**<br/>Redis server password (leave empty for no auth) |  |
| `redis.session_ttl_hours` | `number` | **Session TTL (hours)**<br/>How long sessions persist before auto-expiry (0 = no expiry) | `24` |
| `connection.session_ttl_hours` | `number` | **Session TTL (hours)**<br/>How long sessions persist before auto-expiry (0 = no expiry) | `24` |

## Dependencies

- `redis`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/memory_persistent)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
