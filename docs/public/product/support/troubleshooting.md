---
title: Troubleshooting
description: Symptom, cause and fix for common RocketRide problems, including connect() failures, an engine that refuses connections, slow first runs and runs already live.
---

# Troubleshooting

Common issues when building and running pipelines, and how to fix them.

## How errors are classified

Errors fall into two categories depending on when they occur:

- **Startup errors (init-time)** happen while the engine validates and
  initialises the pipeline, before any data flows: invalid configuration (a
  required field missing, a value out of range, a referenced profile that does
  not exist), a missing Python dependency, or a failed validation call (nodes
  like `llm_openai` make a test API call on startup to verify the key and
  model). The engine reports the error immediately and the pipeline does not
  run — no data is processed. Note that **lane mismatches** are reported by
  `validate` (`ccode` `40`; pass `--json` to `rocketride validate` to see
  `ccode`), whereas `deploy.add()` stores a registry version without running the
  pipeline and accepts the wiring mismatch, and startup through `use()` or
  `rocketride start` does not refuse it either: run `validate` before deploying
  or starting so a miswired pipeline does not emit data under an unexpected key.
- **Runtime errors** happen during execution: an LLM API error (rate limit,
  context overflow, outage), a vector store timeout, a malformed document that
  cannot be chunked, or an agent exceeding its iteration cap. A runtime error
  **fails the object being processed**: its result carries an `error` key and
  the pipeline stays up for the next object. An LLM provider error is the
  exception: in a plain question the failure text is the answer, starting with
  `**LLM error**`, and in turn mode it is the answer's own `error`, so check the
  answer as well. Nodes that already streamed output
  are not rolled back, and concurrent runs on the same pipeline are unaffected.
  Some failures do not raise at all; see
  [What a failed run returns](/guides/error-handling#what-a-failed-run-returns).

Either way the engine emits a structured error event over the
[WebSocket protocol](/connect/websocket) with the node ID, message and type,
and a stack trace for Python-level errors. The CLI prints these as they
arrive; SDK clients receive them on the event stream. The full schema is in
[WebSocket Events](/connect/websocket/observability), and recovery patterns
(retries, fallbacks, guardrails) live in
[Error Handling](/guides/error-handling).

## Can't connect to the engine

- **Connection refused / timeout.** Nothing is listening on the URI. Start a
  local engine (the [VS Code extension](/clients/vscode) or a
  [self-hosted](/operate/self-hosting) container on port 5565), or point
  `ROCKETRIDE_URI` at your [Cloud](/operate/cloud) endpoint. To tell a wrong
  address from a network problem by the exact message, see
  [connect() fails or times out](#connect-fails-or-times-out).
- **Unauthorized against Cloud.** Set `ROCKETRIDE_APIKEY` to a valid API token
  (`ROCKETRIDE_AUTH` is read only by the MCP servers, not the SDKs or CLI).
- **Silent insecure downgrade.** Against Cloud, an `http://`/`ws://` (or bare
  `host:port`) URI drops to an unencrypted connection. Use `https://` or
  `wss://`, see the [WebSocket protocol](/connect/websocket).
- **Which URI form.** Self-hosted: `ws://localhost:5565` (`http://localhost:5565`
  is the same endpoint). Cloud: `https://api.rocketride.ai` (`wss://` is the
  same). The client adds the `/task/service` path itself, so leave the path off.

## connect() fails or times out

The error text tells you whether the client reached the wrong place or could not
reach anything. In Python, `connect()` raises the built-in `ConnectionError`
with the underlying socket error as its message; a key the engine refuses raises
`AuthenticationException` instead. These messages were produced by the Python
client 2.0 with `websockets` 17 on macOS, the key rows against a local 4.0
development build (the operating system writes the socket part, so the numbers differ on
Linux and Windows, and the two addresses in the first row can come in either
order):

| Message | What it means | Fix |
| --- | --- | --- |
| `Multiple exceptions: [Errno 61] Connect call failed ('127.0.0.1', 5565), [Errno 61] Connect call failed ('::1', 5565, 0, 0)` | The host answered, and nothing listens on that port. The engine is not running, has exited, or is on another port. | Start the engine, or fix the port. On Docker, check `docker ps` and `docker logs rocketride-engine`. |
| `[Errno 8] nodename nor servname provided, or not known` | The host name does not resolve. | Fix the host in `ROCKETRIDE_URI`. |
| `did not receive a valid HTTP response` | Something accepted the connection but did not answer as an engine. On Docker Desktop this is what you get while the engine inside is not listening yet: Docker's published port accepts and then closes the connection. Otherwise another service or a proxy that does not pass WebSocket upgrades is on that port. | On Docker, wait for the engine (next section) and read `docker logs rocketride-engine`. Otherwise check the port and any proxy in between. |
| `timed out during opening handshake` | Nothing answered at all before the timeout: packets were dropped by a firewall or VPN, the address is unreachable, or the host is wrong. | Test the network path first (below). |
| `[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1016)` | The URI starts with `wss://` or `https://`, but the engine on that port speaks plain WebSocket. A local engine does not serve TLS itself. | Use `ws://` or `http://` for a local engine, or put a TLS proxy in front of it. |
| `AuthenticationException: Invalid API key` | The engine answered and refused the key. On a local engine the key must equal the `RR_APIKEY` it was started with. | Set `ROCKETRIDE_APIKEY` (or `auth`) to the engine's key. |
| `AuthenticationException: No authorization provided` | The engine answered, and the client sent no key: `auth` is empty and `ROCKETRIDE_APIKEY` is not set. | Set `ROCKETRIDE_APIKEY` or pass `auth`. |

The TypeScript client 2.0 (Node.js 26, macOS) reports the same cases this way.
`connect()` rejects with an `Error` for a socket problem and with
`AuthenticationException` for a refused key:

| Message | Same case as |
| --- | --- |
| `Failed to connect to ws://localhost:5565/task/service: connect ECONNREFUSED ::1:5565, connect ECONNREFUSED 127.0.0.1:5565` | Nothing listens on that port |
| `Failed to connect to wss://localhost:5565/task/service: write EPROTO ... wrong version number ...` | `wss://` or `https://` against a plain local engine |
| `AuthenticationException: Invalid API key` | Wrong key |
| `AuthenticationException: No authorization provided` | No key |

A refusal fails at once. A timeout waits the whole handshake timeout, which in
the Python client is 180 seconds unless you pass `timeout` (in milliseconds) to
`connect()`. So a call that hangs for minutes and then fails points at the
network, not at the engine.

Test the path without the SDK. The engine answers `GET /version` without a key:

```bash
curl -sS -m 5 http://localhost:5565/version
```

A reachable local engine replies
`{"status":"OK","data":{"version":"4.0.0.11247","hash":"ccc75edd","stamp":"2026-12-19T13:27:23Z"}}` (the
version, hash and stamp are your build's). A reply means the engine is reachable and the problem
is in the client settings (URI, scheme or key). A refused connection
(`curl: (7) Failed to connect to localhost port 5565 ... Couldn't connect to server`)
means nothing listens there.
`Empty reply from server` on a Docker port means the container is up but the
engine inside is not listening. A curl timeout means the network drops the
traffic.

## The engine refuses connections just after it starts

Until the engine's server is listening, a client cannot connect, and the error
looks like a wrong address. Without Docker it is the same refused connection as
when no engine runs at all. On a port published by Docker Desktop, Docker accepts the
connection and closes it, so the Python client raises `ConnectionError: did not
receive a valid HTTP response` and curl prints `Empty reply from server`. The
engine sends no "starting" reply, so a script that connects right after
`docker run` or right after the VS Code extension starts the engine can fail even
though the URI is right.

Wait for the version endpoint, which needs no key and is what the image's own
health check calls:

```bash
until curl -fsS http://localhost:5565/version > /dev/null; do sleep 2; done
```

```python
import time
import urllib.request


def wait_for_engine(url='http://localhost:5565/version', timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url, timeout=3)
            return
        except OSError:
            time.sleep(2)
    raise TimeoutError(f'Engine did not answer {url} within {timeout}s')
```

On Docker, `docker inspect --format '{{.State.Health.Status}}' rocketride-engine`
reads `starting` until the health check passes and `healthy` after it. Poll
instead of sleeping a fixed time: how long the engine takes to get ready depends
on the image and the machine.

If it never gets ready, read `docker logs rocketride-engine`. An engine that
exits at start prints why. Two refusals are common on a container:

- `Refusing to listen on '0.0.0.0' without RR_APIKEY` means the engine listens
  on every interface and has no key. Start it with `-e RR_APIKEY=<your key>`.
- `This server reads its API key from RR_APIKEY. ROCKETRIDE_APIKEY is the key a client sends`
  means the container was given only the client variable. Rename it to
  `RR_APIKEY`.

With `--restart unless-stopped`, Docker restarts an engine that exits like this,
so from the client it looks like an engine that never finishes starting.

## The first run is slow and shows no progress

The first time a pipeline uses a node, the engine may install that node's Python
packages, and a node that runs a local model (for example the transformers,
vision, OCR and GLiNER based nodes) downloads the model weights from Hugging
Face on first use. The run is not hung. Later runs reuse what was installed.

On an engine of your own (a run started with `--isolated` among its `args`),
the task status carries the current step in `status` while packages install
(`getTaskStatus` in TypeScript), and the engine repeats it every 5 seconds so a
long download does not look stalled. On a shared engine, where a `use()` run
usually goes, the status you read has no `status` message: follow the engine log
(`docker logs -f rocketride-engine`) where you have it.

```python
status = await client.get_task_status(token)
print(status['status'])  # for example: Downloading torch (2.7GiB)
```

`use()` returns only once the engine is running, so watch the download from a second client: on an engine of your own, list your tasks with `get_tasks()` and pass that task's token to `get_task_status()`; on any engine, follow `docker logs -f rocketride-engine`.

Package downloads show as `Downloading <package> (<size>)`. Model weight
downloads are not reported in the status, so for a model node watch the engine
log (`docker logs -f rocketride-engine`) and wait. Give the first request a
generous timeout. To pay the cost ahead of time, run the pipeline once after you
deploy the engine, or provision packages in advance on an offline host (see
[Self-hosting](/operate/self-hosting)).

## Pipeline is already running

A start fails with `CommandException` and:

```text
Pipeline is already running (task <id>); stop it and run again.
```

This error comes only from a deployment run: a pipeline started from a
published rung (`@me`, a team, `@org` or `@public`), which has one run per
address. A start that finds that run already live is refused. Stop the live
run, then start again: find its control id with `get_tasks()` (`getTasks()` in
TypeScript) or `rocketride list`, then call `terminate(<id>)` or run
`rocketride stop --token <id>`.

A development run (a pipeline you pass to `use()` yourself) never raises it:

- **The same pipeline again** returns the control that is already live. The
  result has `reused: true` and the same control id in `token`.
- **A changed pipeline** under the same `project_id` restarts your live control
  in place with the new pipeline: the result has `reused: true` and the same
  control id in `token`. The exceptions: a run of an app's own pipe refuses the
  change with an error; an isolated control keeps its pipeline for a request
  that is not isolated, and the result lists `pipeline` in `ignored`; and a
  control started from a different origin (another app, or by reference instead
  of sent) is not reused, so a new control starts beside it and the old one runs
  until you stop it or its idle time-to-live ends (15 minutes by default, set
  with `ttl` in seconds; `0` means never).
- **`use_existing=True`** (`useExisting: true` in TypeScript) attaches to your
  live control of that `project_id` whatever its settings. If those settings
  differ from what you sent, the result has `reused: true` and its `ignored`
  list holds `pipeline`: the run keeps its old settings. To apply new ones, call
  `restart()` or `terminate()` and `use()` again.

So if an edit seems to have no effect, check `reused` and `ignored` in the
`use()` result, and stop old controls you no longer need. Call `terminate()` in
a `finally` block so a script that fails does not leave its run behind, but only
when the script owns the run: `terminate()` removes the control for every holder
of its id, so a script whose `use()` returned `reused: true` while another copy
of it runs under the same key should leave the stop to that copy.

## Pipeline starts but no output comes back

- **Wrong source for the job.** A `chat` source expects `chat()`; a `webhook` /
  file source expects `send()` / `pipe()` (or [`upload`](/connect/cli)). Driving a chat
  pipeline with `send()` (or vice versa) produces nothing. Match the method to
  the source node.
- **Pipeline isn't actually running.** Uploads against a stale or terminated
  task token return nothing. Start the pipeline, then feed it.

## The response is empty or under the wrong key

- **Response key mismatch.** A `response` node with a custom `laneName` puts the
  result under that name, not the default. Read the key your pipeline actually
  emits (the result's `result_types` tells you which key carries which
  [lane](/concepts/execution-model)), or use the default response config.

## "Lane not supported" / "Lane mismatch" errors

The output [lane](/concepts/execution-model) of one node must match the input
lane of the next. `validate()` / `rocketride validate` reports lane mismatches
with `ccode` `40` (pass `--json` to `rocketride validate` to see `ccode`; the
default CLI output prints the message and component ID). `deploy.add()` stores a
registry version and accepts the wiring mismatch without running the pipeline,
and starting the pipeline via `use()` or `rocketride start` does not refuse it
either (the pipeline still runs and may return data under an unexpected key).
Check both ends against [Nodes](/nodes), fix the mismatched `input` connection,
and re-run `validate`.

## Agent pipeline fails to start

- **Missing control connections.** Agents need their helpers wired via
  `control` on the helper, not the agent. `agent_rocketride` requires exactly
  one LLM **and** one memory; `agent_crewai` / `agent_langchain` take no memory.
  See [Agents & tools](/concepts/agents-tools-skills).

## Resources leak / connections pile up

Always close the client when done (use the SDK's context manager / `terminate()`),
and start a long-lived pipeline **once** rather than per request.

## Related

- [Execution model](/concepts/execution-model): how lanes and control flow.
- [Pipeline JSON Reference](/reference/pipeline-reference): every field of a `.pipe`.
- [Glossary](/reference/glossary): terms used across the docs.
- [Debug a pipeline](/guides/debugging): where to look, in order.
