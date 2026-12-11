---
title: Error Handling
sidebar_position: 9
description: "What the RocketRide TypeScript SDK throws and when: authentication, connection, pipe and command errors, plus the exception hierarchy."
---

# Error Handling

What the SDK throws, when, and how to catch it.

## What actually throws

| Situation | Thrown |
| --- | --- |
| Bad API key / credentials during login or connect | `AuthenticationException` |
| Transport loss and connection failures (including during login) | `ConnectionException` |
| Data-pipe errors (open / write / close) | `PipeException` |
| A login superseded, logged out, or detached mid-flight | `LoginAttemptCancelledError` |
| A command the server refuses: `use()`, `validate()`, `restart()`, or any `call()` | `CommandException`; `code` says why, when the server sends one |
| A `submit()` the server refuses | `PipeException`, with the server's `code` |
| Argument errors, and a refused `terminate()` or `getTaskStatus()` | plain `Error` |
| `use()` or `submit()` with a pipeline file that does not exist | Node's `ENOENT` error (`code: 'ENOENT'`, `path`), with the message `Pipeline file not found: '<path>'. ...` |
| `sendFiles` with a non-positive `maxConcurrent` | `RangeError` |
| `Answer.getJson()` on non-JSON content | throws |

A request the server does not answer in time fails with the message `Request timed out after <n>ms`, where `<n>` is the timeout in milliseconds.

`disconnect()` gives up on an unanswered `deauth` after 5 seconds and closes the connection anyway; that timeout does not throw, though a failure while closing the connection still can.

```typescript
import { RocketRideClient, AuthenticationException, ConnectionException, LoginAttemptCancelledError } from 'rocketride';

try {
	await client.connect();
	const { token } = await client.use({ filepath: './pipeline.pipe' });
	await client.send(token, data);
} catch (e) {
	if (e instanceof AuthenticationException) {
		console.error('Bad credentials');
	} else if (e instanceof LoginAttemptCancelledError) {
		console.log('Login cancelled:', e.reason); // 'superseded' | 'logout' | 'detached'
	} else if (e instanceof ConnectionException) {
		console.error('Connection failed:', e.message);
	} else {
		console.error('Request failed:', e);
	}
}
```

`AuthenticationException` is thrown on DAP auth failure. In
[persist mode](/clients/typescript/configuration#reconnection) the client calls
`onConnectError` and does **not** retry authentication — fix credentials and call
`login()` or `connect()` again.

`LoginAttemptCancelledError` extends `Error` directly (intentionally not a
`RocketRideException`). Its `reason` is the `LoginAttemptCancellationReason` union
`'superseded' | 'logout' | 'detached'` — catch it when overlapping lifecycle
actions are expected. An unsolicited transport loss during login rejects with
`ConnectionException` instead. See
[Concurrent logins](/clients/typescript/connection#concurrent-logins).

## The hierarchy

The full hierarchy is exported from `rocketride`:

```text
DAPException                    # Base DAP protocol error
└── RocketRideException         # Base for all RocketRide errors
    ├── ConnectionException     # Connection/network issues
    │   └── AuthenticationException  # Bad API key or credentials
    ├── CommandException        # The server refused a command
    ├── PipeException           # Data pipe errors
    ├── ExecutionException      # Reserved: defined but not currently thrown
    └── ValidationException     # Reserved: defined but not currently thrown

LoginAttemptCancelledError      # extends Error directly (by design)
```

Exceptions in the hierarchy expose a `dapResult` record with the server's error
context (mirroring Python's `dap_result`), plus three fields:

- `code` — the server's machine-readable classification, absent when the failure
  has none. Task failures carry one: `TASK_NOT_REGISTERED` (the token names no
  live task — never started, terminated, replaced, or the engine restarted),
  `TASK_AMBIGUOUS`, `TASK_COMPLETED` (the run finished before the request
  could be served; a start of a scan or listener source whose run finished
  cleanly counts as started and throws nothing), `TASK_STOPPED`,
  `TASK_ENV_CHANGED` (a `use()` of a pipeline already running with other
  `ROCKETRIDE_*` values: the message names the variables and `names` lists
  them; restart the task or pass `useExisting: true`);
  a conditional store write or delete (`fsWriteJson`, `fsWriteJsonVersioned`
  or `fsDelete` with `ifVersion`) whose file moved on throws `CommandException`
  with `STORE_VERSION_MISMATCH` (the refused attempt wrote nothing; an earlier
  request whose answer was lost, or on S3 an earlier attempt of the same call,
  may already have stored the bytes, and another writer may since have
  replaced them. The message names the path, never a version: read the file
  again, see [File Storage](/clients/typescript/storage));
  a refused pipe throws
  `PipeException` with `OUT_OF_CREDITS` (the org is out of credit; clears when
  it tops up), and a published pipe your org has not subscribed to throws
  `PipeException` with `SUBSCRIPTION_REQUIRED` (from `submit()` too) (the message names the plan and the catalog URL;
  clears once the org subscribes). **Classify on `code`, not
  on `message`**, which is written for people and may be reworded.
- `hint` — troubleshooting text the SDK attached for a developer, absent when
  there is none. Kept out of `message` so an application can show the message
  to an end user without the developer checklist.
- `names` — the names the error carries, an empty array when the server sent
  none (optional in the type only so the exception stays assignable to
  contract floors frozen before the field; the SDK always sets it). A `TASK_ENV_CHANGED`
  refusal carries the `ROCKETRIDE_*` variables whose values differ (never a
  value), so you can list them instead of parsing the message; a server that
  predates the field sends only the message.

A `TASK_AUTH_REQUIRED` refusal (a run whose nodes have no connection they may
use) also carries `missing`, one `MissingCredential` per node (read it as
`err.missing ?? []`), with `pipelineKey` naming the agent and `authUrl` the
page where its connections are chosen. Each entry has `node`, `type`, `reason`
and `scopes`. When the node's chosen connection does not allow what it needs,
the entry also has `credentialId`, that connection's id, and `scopes` is what
the connection is missing. `credentialId` is absent when the connection chosen
for the node is not one the person can view (their credentials `list` does not
show it, or the run is another person's). `scopes` is then everything the node
needs, read from the pipeline. `text` is the node's sentence, as the refusal's
message words it (absent from an older server). A per-call node's `scopes` can
hold `/per-call`: a marker for any target its connection lists, never a name to
allow (the credentials `allow` command refuses it). For a connection the person
can view that lists no target, it is the whole of `scopes`: the connection must
list a target, or another be chosen. `authUrl` is absent on a server with no
public web address (`RR_APP_URL` unset), where a client opens its own connection
settings instead; `pipelineKey` is absent when the refusal names no agent, and
`authUrl` then opens the Agents page.

```typescript
try {
	await pipe.open();
} catch (err) {
	if (err instanceof PipeException) {
		if (err.code === 'TASK_NOT_REGISTERED') await restartPipeline();
		else console.error(err.message, err.hint);
	}
}
```

```typescript
try {
	await client.use({ pipeline });
} catch (err) {
	if (!(err instanceof CommandException) || err.code !== 'TASK_ENV_CHANGED') throw err;
	const changed = err.names?.length ? err.names.join(', ') : err.message; // the message when the server sent no names
	console.log(`Running with other values of: ${changed}`);
}
```

A command the server refuses throws `CommandException`, and a refused `submit()`
a `PipeException`; argument errors are plain `Error` — write handlers that catch
the specific classes above first and fall back to `Error`. `ExecutionException` and
`ValidationException` exist and are exported but the SDK does not currently throw
them; don't write handlers that rely on them.
