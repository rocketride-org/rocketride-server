---
title: Error Handling
sidebar_position: 9
description: "What the RocketRide Python SDK raises and when: authentication, connection, pipe and command errors, plus the exception hierarchy."
---

# Error Handling

What the SDK raises, when, and how to catch it.

## What actually raises

| Situation | Raised |
| --- | --- |
| Bad API key / credentials during connect or login | `AuthenticationException` |
| Connection and transport failures | builtin `ConnectionError` (timeouts: `asyncio.TimeoutError`) |
| A request before connect or after a disconnect | `RuntimeError('Server is not connected')` |
| Data-pipe errors (open / write / close) | `PipeException` |
| `use()` argument problems (neither `filepath` nor `pipeline`; both; bad types) | `ValueError` |
| `use()` with a missing pipeline file | `FileNotFoundError` |
| A pipeline passed to `use()`, `submit()`, `validate()`, `restart()` or `deploy.add()` that holds `nan`, `inf` or `-inf` | `ValueError` naming where the number is (`components[0].config.threshold`), before anything is sent: JSON has no such number |
| The server refuses a command: `use()`, `validate()`, `restart()`, or any `call()` | `CommandException` (also a `RuntimeError`); `code` says why, when the server sends one |
| The server refuses a `submit()` | `PipeException` (also a `RuntimeError`), with the server's `code` |
| `get_service('')` / unknown service name | `ValueError` / `RuntimeError` |
| `send_files` without an API key, or a missing file | `RuntimeError` / `ValueError` |
| `Answer.getJson()` on non-JSON content | `ValueError` |

With a `request_timeout` on the client or a timeout on the call, a request the server does not take and answer in time fails with the message `Request timed out after <n>ms`, where `<n>` is the timeout in milliseconds. The timeout covers sending the request as well as waiting for its answer, so a server that has stopped reading cannot hold a send past it; a streamed write's frames are held to the client's `request_timeout` the same way. With neither (the default), it waits for an answer.

`disconnect()` waits at most 5 seconds for the server to take and answer `deauth`, then closes the connection anyway; that timeout does not raise, though a failure while closing the connection still can.

A refused login raises `AuthenticationException`, and the server ends that connection; the client closes it too, and the next `login()` or `connect()` opens a new one. The server takes at most five logins on one connection (`CONST_AUTH_MAX_ATTEMPTS_PER_CONN`): the sixth is refused, and that connection ends with it.

```python
from rocketride import RocketRideClient, AuthenticationException
from rocketride.core.exceptions import PipeException

try:
    async with RocketRideClient(uri=uri, auth=auth) as client:
        result = await client.use(filepath='pipeline.pipe')
        await client.send(result['token'], data)
except AuthenticationException:
    print('Bad credentials')
except (ValueError, FileNotFoundError) as e:
    print(f'Bad pipeline arguments: {e}')
except PipeException as e:
    print(f'Data transfer error: {e}')
except ConnectionError as e:
    print(f'Transport failure: {e}')
except RuntimeError as e:
    print(f'Server rejected the request: {e}')
```

`AuthenticationException` is raised on DAP auth failure. In
[persist mode](/clients/python/configuration#reconnection) the client catches it,
calls `on_connect_error`, and does **not** retry — fix credentials and call
`connect()` again.

## The hierarchy

```text
DAPException                    # Base DAP protocol error (has dap_result dict)
└── RocketRideException         # Base for all RocketRide errors
    ├── ConnectionException     # Reserved: transport failures raise builtin ConnectionError
    │   └── AuthenticationException  # Bad API key or credentials (actively raised)
    ├── CommandException        # The server refused a command (also subclasses RuntimeError)
    ├── PipeException           # Data pipe errors (also subclasses RuntimeError)
    ├── ExecutionException      # Reserved: defined but not currently raised
    └── ValidationException     # Reserved: defined but not currently raised
```

All exceptions in the hierarchy expose a `dap_result` dict with detailed server
error context, plus `code` and `hint`:

- `code` is the server's machine-readable classification, or `None`. Task
  failures carry one: `TASK_NOT_REGISTERED` (the token names no live task —
  never started, terminated, replaced, or the engine restarted — or its
  version was deleted: call the pipe by name without a version, by the place
  and name the answer gives, and stop the old run first if the answer says so;
  an address with the version, `acme.docBrain.webhook_1:1`, can be answered
  only `acme.docBrain has no version 1`, which names no place: call that
  address without its version),
  `TASK_AMBIGUOUS`, `TASK_COMPLETED` (the run finished before the request
  could be served; a start of a scan or listener source whose run finished
  cleanly counts as started and raises nothing), `TASK_STOPPED` (the run was
  stopped, or its engine ended while it had the request: see
  [A request that may have run](#a-request-that-may-have-run)),
  `TASK_PERMISSION_DENIED` (the address or control id names something you may
  not reach: a control id not yours or gone, a team or org root that is not
  yours, an address outside a scoped key's endpoints, a version you may not
  run; asking again does not help);
  a conditional store write or delete (`fs_write_json`,
  `fs_write_json_versioned` or `fs_delete` with `if_version`) whose file moved
  on raises `CommandException` with `STORE_VERSION_MISMATCH` (the refused
  attempt wrote nothing; an earlier request whose answer was lost, or on S3 an
  earlier attempt of the same call, may already have stored the bytes, and
  another writer may since have replaced them. The message names the path,
  never a version: read the file again, see
  [File Storage](/clients/python/storage));
  a refused pipe raises
  `PipeException` with `OUT_OF_CREDITS` (the org is out of credit; clears when
  it tops up), and a published pipe your org has not subscribed to raises
  `PipeException` with `SUBSCRIPTION_REQUIRED` (from `submit()` too) (the message names the plan and the catalog URL;
  clears once the org subscribes); data sent to a run whose source drives itself
  (a listener such as Telegram or Discord, or a scan) is refused at once with
  `TASK_INVALID_ARGUMENT` naming the source, since it takes no data: a pipe's
  open raises `PipeException`, an inline `submit()` its own refusal. **Classify on `code`, not
  on the message text**, which is written for people and may be reworded.
- `hint` is troubleshooting text the SDK attached for a developer, or `None`.
  It is kept out of `str(e)` so an application can show the message to an end
  user without the developer checklist.
- `missing` is a tuple of the nodes a `TASK_AUTH_REQUIRED` refusal names (a
  run whose nodes have no connection they may use), empty for any other
  failure. Each entry has `node`, `type`, `reason` and `scopes`. When the
  node's chosen connection does not allow what it needs, the entry also has
  `credentialId`, that connection's id, and `scopes` is what the connection is
  missing. `credentialId` is absent when the connection chosen for the node is
  not one the person can view (their credentials `list` does not show it, or
  the run is another person's). `scopes` is then everything the node needs,
  read from the pipeline. `text` is the node's sentence, as the refusal's
  message words it (absent from an older server). A per-call node's `scopes`
  can hold `/per-call`: a marker for any target its connection lists, never a
  name to allow (the credentials `allow` command refuses it). For a connection
  the person can view that lists no target, it is the whole of `scopes`: the
  connection must list a target, or another be chosen. `pipelineKey` names the
  agent and `authUrl` the page where its connections are chosen. `authUrl` is
  `None` on a server with no public web address (`RR_APP_URL` unset), where a
  client opens its own connection settings instead; `pipelineKey` is `None`
  when the refusal names no agent, and `authUrl` then opens the Agents page.

```python
except PipeException as e:
    if e.code == 'TASK_NOT_REGISTERED':
        await restart_pipeline()      # the task or its version is gone; start a new one
    else:
        print(e)                      # safe to show
        if e.hint:
            log.debug(e.hint)         # developer detail
```

`PipeException` also subclasses `RuntimeError`, so a broad
`except RuntimeError` catches pipe failures too.

`ConnectionException`, `ExecutionException`, and `ValidationException` exist in
`rocketride.core.exceptions` but the SDK does not currently raise them: transport
failures surface as the builtin `ConnectionError`, a refused pipeline start
or validation as `CommandException`, and a refused `submit()` as
`PipeException`. Don't write handlers that rely on them.

## A request that may have run

An engine can end while it has your request: it crashed, the system killed
it, or a stop cut the request. The call then raises `TASK_STOPPED`, and `e.dap_result.get('mayHaveRun')` is true
(`send_files` raises nothing and puts only the message in the file's result). The
same field comes with `TASK_ENGINE_UNAVAILABLE` when the run was unpublished or
disabled, or its team or organization deleted, under your request. The request
may have run in part. The server does not send it again: whether to repeat it is
yours to decide, and is safe when running it twice does no harm.

Your connection stays up, but an open pipe is lost. A new request waits for the
old engine to finish ending and runs on a new one, under the same control id,
unless the run completed, was stopped, or was unpublished, disabled or deleted.
After 20 seconds of waiting it is refused with `TASK_ENGINE_UNAVAILABLE`: send
it again.

```python
try:
    result = await client.submit(name='acme.docBrain', data=text)
except PipeException as e:
    if not (e.dap_result.get('mayHaveRun') and safe_to_repeat):
        raise  # another error, or one request too many would do harm
    result = await client.submit(name='acme.docBrain', data=text)
```
