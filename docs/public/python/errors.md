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
| The server refuses a command: `use()`, `validate()`, `restart()`, or any `call()` | `CommandException` (also a `RuntimeError`); `code` says why, when the server sends one |
| The server refuses a `submit()` | `PipeException` (also a `RuntimeError`), with the server's `code` |
| `get_service('')` / unknown service name | `ValueError` / `RuntimeError` |
| `send_files` without an API key, or a missing file | `RuntimeError` / `ValueError` |
| `Answer.getJson()` on non-JSON content | `ValueError` |

A request the server does not answer in time fails with the message `Request timed out after <n>ms`, where `<n>` is the timeout in milliseconds.

`disconnect()` waits at most 5 seconds for the server to answer `deauth`, then closes the connection anyway; that timeout does not raise, though a failure while closing the connection still can. The 5 seconds start once `deauth` is sent, so on a stalled connection whose send buffer is full, sending it can take longer.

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
error context, plus `code`, `hint` and `names`:

- `code` is the server's machine-readable classification, or `None`. Task
  failures carry one: `TASK_NOT_REGISTERED` (the token names no live task —
  never started, terminated, replaced, or the engine restarted),
  `TASK_AMBIGUOUS`, `TASK_COMPLETED` (the run finished before the request
  could be served; a start of a scan or listener source whose run finished
  cleanly counts as started and raises nothing), `TASK_STOPPED`,
  `TASK_ENV_CHANGED` (a `use()` of a pipeline already running with other
  `ROCKETRIDE_*` values: the message names the variables and `names` lists
  them; restart the task or pass `use_existing=True`);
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
  clears once the org subscribes). **Classify on `code`, not
  on the message text**, which is written for people and may be reworded.
- `hint` is troubleshooting text the SDK attached for a developer, or `None`.
  It is kept out of `str(e)` so an application can show the message to an end
  user without the developer checklist.
- `names` is a tuple of the names the error carries, empty when the server sent
  none. A `TASK_ENV_CHANGED` refusal carries the `ROCKETRIDE_*` variables whose
  values differ (never a value), so you can list them instead of parsing the
  message; a server that predates the field sends only the message.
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
        await restart_pipeline()      # the task is gone; start a new one
    else:
        print(e)                      # safe to show
        if e.hint:
            log.debug(e.hint)         # developer detail
```

```python
from rocketride.core.exceptions import CommandException

try:
    await client.use(pipeline=pipeline)
except CommandException as e:
    if e.code != 'TASK_ENV_CHANGED':
        raise
    changed = ', '.join(e.names) or str(e)  # str(e) when the server sent no names
    print(f'Running with other values of: {changed}')
```

`PipeException` also subclasses `RuntimeError`, so a broad
`except RuntimeError` catches pipe failures too.

`ConnectionException`, `ExecutionException`, and `ValidationException` exist in
`rocketride.core.exceptions` but the SDK does not currently raise them: transport
failures surface as the builtin `ConnectionError`, a refused pipeline start
or validation as `CommandException`, and a refused `submit()` as
`PipeException`. Don't write handlers that rely on them.
