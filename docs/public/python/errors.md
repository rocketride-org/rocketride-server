---
title: "Error Handling (Python SDK)"
sidebar_label: Error Handling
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
| The server refuses a command: `use()`, `validate()`, `restart()`, `fs_read()`, `fs_read_many()`, `get_server_info()`, or any `call()` | `CommandException` (also a `RuntimeError`); `code` says why, when the server sends one |
| The server refuses a `submit()` | `PipeException` (also a `RuntimeError`), with the server's `code` |
| `get_service('')` / unknown service name | `ValueError` / `RuntimeError` |
| `send_files` without an API key, or a missing file | `RuntimeError` / `ValueError` |
| `Answer.getJson()` on non-JSON content | `ValueError` |

With a `request_timeout` on the client or a timeout on the call, a request the server does not take and answer in time fails with the message `Request timed out after <n>ms`, where `<n>` is the timeout in milliseconds. The timeout covers sending the request as well as waiting for its answer, so a server that has stopped reading cannot hold a send past it; a streamed write's frames are held to the client's `request_timeout` the same way. With neither (the default), it waits for an answer.

**`connect()` times out or cannot connect.** The error is a `ConnectionError` whose message is the socket error (for example `timed out during opening handshake`), or `asyncio.TimeoutError` when the login request after the handshake exceeds your `timeout`; neither names the address. Print the `uri` you passed to `RocketRideClient`, and for a self-hosted engine check that it answers before you look at your code: `curl -s -o /dev/null -w '%{http_code}\n' http://<host>:<port>/version` (the host and port from that `uri`, https for a `wss://` uri) returns `200` when the engine is up (`/version` needs no key). If that works, the engine is up and the address is right; the problem is then the key, the client version, or a proxy in front of the engine that does not pass the WebSocket upgrade on `/task/service` (a proxy can answer `/version` and still refuse the upgrade). If it does not, start the engine or fix the address first. See [Start an engine and check it](/quickstart/sdk-integration#start-an-engine-and-check-it).

`disconnect()` waits at most 5 seconds for the server to take and answer `deauth`, then closes the connection anyway; that timeout does not raise, though a failure while closing the connection still can.

A refused login raises `AuthenticationException`, and the server ends that connection; the client closes it too, and the next `login()` or `connect()` opens a new one. The server takes at most five logins on one connection (`CONST_AUTH_MAX_ATTEMPTS_PER_CONN`): the sixth is refused, and that connection ends with it.

```python
from rocketride import RocketRideClient, AuthenticationException, CommandException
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
except CommandException as e:
    print(f'Server refused the command ({e.code}): {e}')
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
  never started, terminated, replaced, or the engine restarted),
  `TASK_AMBIGUOUS`, `TASK_COMPLETED` (the run finished before the request
  could be served; a start of a scan or listener source whose run finished
  cleanly counts as started and raises nothing), `TASK_STOPPED` (the run was
  stopped; when its engine ended while it had your request, `dap_result`
  carries `mayHaveRun: true`: the request may have run in part, and the
  server does not send it again), `TASK_ENGINE_UNAVAILABLE` (no engine took
  the request, and the message says what to do: send it again when its
  engine stopped before taking it; after an operator stopped the engine,
  call again by address on a new pipe; at the organization's limit of
  active runs, stop one or wait, then start again; while the server is stopping,
  call again once it is back; with `mayHaveRun: true` the run was withdrawn
  while your pipe was open on it, or the server's stop ended the run of a
  scan or listener source as it started: it may have run in part, and
  whether to send it again is your call),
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
- `missing`, `reason` and `authUrl` describe a `TASK_AUTH_REQUIRED` refusal (a
  run whose nodes cannot run on the connections they name); see
  [Connection refusals](#connection-refusals).
- `errors` describes a `TASK_PARAM_REJECTED` refusal (a call whose `params`
  the pipeline does not take); see [Parameter refusals](#parameter-refusals).

```python
except PipeException as e:
    if e.code == 'TASK_NOT_REGISTERED':
        await restart_pipeline()      # the task is gone; start a new one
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

## Connection refusals

A node names the connection it runs on in its config, in the pipeline file
(`"connection": "<name>"`); see [Connections](/clients/python/credentials).
A run whose nodes cannot run on the connections they name is refused with `code`
`TASK_AUTH_REQUIRED`. The exception carries:

- `missing`: a tuple with one `MissingCredential` per node, so all of them can be
  fixed at once; empty for any other failure.
- `reason`: set only when no node is to blame. `'publisher_left'`: the publisher
  of a personal publication's run with no person behind it (a schedule, a
  webhook, run-now) is not a member of the organization. `missing` is then
  empty.
- `authUrl`: opens the Agent Connections page. `None` on a server with no public
  web address (`RR_APP_URL` unset), where a client opens Settings > Agent
  Connections itself.

Each `missing` entry is `{node, type, label, name?, reason, level?, credentialId?, scopes?, text}`:

- `node`: the node's id in the pipeline; `type` and `label`: the connection type
  it takes and its label.
- `name`: the name the node gives; absent for `no_connection_name`.
- `level`: `user`, `team` or `org` when a connection was found.
- `credentialId`: the connection found, only when you may see it.
- `scopes`: for `not_allowed`, what is not allowed, as `[{field, value}]`.
- `text`: the sentence. The message reads
  `The pipeline needs a credential for "<node>" (<type>: <text>)`.

| `reason` | `text` | Fix |
| --- | --- | --- |
| `no_connection_name` | `has no connection yet: pick one in its settings, or add one` | Add `"connection": "<name>"` to the node's config. |
| `name_not_found` | `no <Label> connection called "<name>" is available to you` | Add a connection of that type with that name (your own, or ask an admin for the team or workspace), or name one you have. |
| `connection_disabled` | `<name> (<whose>) is disabled` | Its owner enables it, or add your own of that name (an override). |
| `sign_in_needed` | `<name> (<whose>) needs signing in again` | Its owner signs in again on the connection screen. |
| `not_allowed` | `<name> (<whose>) does not allow <what>` | Pick a value the connection allows, or its owner allows the value (`update` with `scopes`). |
| `connection_mismatch` | `<name> (<whose>) is for the <field> "<wanted>", not "<held>"` (or `is for another <field>`) | Name a connection for that value, or set the node to the connection's value. |
| `no_keyring` | `no keyring on this server` | The server has no keyring, or it did not answer: ask its operator. |
| `unavailable` | `the node has no connection of this type in this run` | The run is another person's; its owner fixes it. |
| `consent_needed` | `<name> (<whose>) has not been allowed for this agent` | Answer the consent question (allow this agent or trust this publisher). |
| `admin_consent_needed` | `<name> (<whose>) needs an admin's approval for this agent` | Send the request to the admins, or override with your own connection. |

`<whose>` is `yours`, `your team's` or `the organization's`. For the two consent
reasons, see [Consent](/clients/python/credentials#consent).

```python
from rocketride.core.exceptions import CommandException

try:
    await client.use(filepath='pipeline.pipe')
except CommandException as e:
    if e.code != 'TASK_AUTH_REQUIRED':
        raise
    if e.reason == 'publisher_left':
        print('The publisher of this pipeline left the organization.')
    for entry in e.missing:
        print(f'{entry["node"]}: {entry["text"]}')
    if e.authUrl:
        print('Set up connections at', e.authUrl)
```

## Parameter refusals

A call's `params` (`send`, `pipe`, `chat`, `submit`) name a pipeline's
parameters by their public names, the names its `parameters` map gives them. A
name the pipeline does not expose, or a value its setting does not take, is
refused before anything runs, with `code` `TASK_PARAM_REJECTED`. The message
names the refused parameters
(`params rejected on '<address>' (<place>): linkValidity`); the exception also
carries:

- `errors`: a tuple with one `ParamRejection` (from `rocketride.core.exceptions`)
  per refused parameter, so all of them can be fixed at once; empty for any other
  failure.

Each entry is `{name, reason}`:

- `name`: the parameter, by the public name the call gave it. Empty when `params`
  as a whole is refused (it is not a mapping).
- `reason`: why, naming the parameter by that public name and never by the
  setting inside the pipeline it targets: `"linkValidity" must be one of [300, 900, 3600]`,
  `"returnBy" is set to a value that is not one of its options ['reference', 'value']`,
  `not a parameter of this pipeline`. It names the choices, bounds or type the
  parameter takes, never the value sent.

```python
from rocketride.core.exceptions import PipeException

try:
    await client.send(token, data, params={'linkValidity': 7200})
except PipeException as e:
    if e.code != 'TASK_PARAM_REJECTED':
        raise
    for entry in e.errors:
        print(f'{entry["name"]}: {entry["reason"]}')
```

The `rocketride` command prints the same lines beneath its error.
