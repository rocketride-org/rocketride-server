---
title: "Error Handling (TypeScript SDK)"
sidebar_label: Error Handling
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
| A command the server refuses: `use()`, `validate()`, `restart()`, `terminate()`, `getTaskStatus()`, or any `call()` | `CommandException`; `code` says why, when the server sends one |
| An answer that is not valid JSON (a node's result holding `NaN` or an infinity) | the same exception as a refusal of that call, with the message `The answer is not valid JSON and could not be read`; the connection stays up. If its top-level `type` and `request_seq` are not within the first 1,048,576 characters and 100,000 JSON tokens, it is logged and dropped instead, and the call waits for its timeout, if it has one. The server may already have run the request, and a write may be committed: check before you send a write again |
| A `submit()` the server refuses | `PipeException`, with the server's `code` |
| Argument errors | plain `Error` |
| A pipeline passed to `use()`, `submit()`, `validate()`, `restart()` or `deploy.add()` that holds `NaN`, `Infinity` or `-Infinity` | plain `Error` naming where the number is (`components[0].config.threshold`), before anything is sent: JSON would carry it as `null` |
| `use()` or `submit()` with a pipeline file that does not exist | Node's `ENOENT` error (`code: 'ENOENT'`, `path`), with the message `Pipeline file not found: '<path>'. ...` |
| `sendFiles` with a non-positive `maxConcurrent` | `RangeError` |
| `Answer.getJson()` on non-JSON content | throws |

With a `requestTimeout` on the client or a timeout on the call, a request the server does not answer in time fails with the message `Request timed out after <n>ms`, where `<n>` is the timeout in milliseconds. With neither (the default), it waits for an answer. `getTaskStatus()` is the exception: its timeout defaults to 15 seconds, a number in `{ timeout }` replaces that default, and `{ timeout: false }` leaves only the client's `requestTimeout`.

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
`login()` or `connect()` again. The server ends a connection whose login it refused,
so the client closes it too and the next `login()` opens a new one. The server takes
at most five logins on one connection (`CONST_AUTH_MAX_ATTEMPTS_PER_CONN`): the sixth
is refused, and that connection ends with it.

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
context (mirroring Python's `dap_result`), plus two fields:

- `code` — the server's machine-readable classification, absent when the failure
  has none. Task failures carry one: `TASK_NOT_REGISTERED` (the token names no
  live task — never started, terminated, replaced, or the engine restarted),
  `TASK_AMBIGUOUS`, `TASK_COMPLETED` (the run finished before the request
  could be served; a start of a scan or listener source whose run finished
  cleanly counts as started and throws nothing), `TASK_STOPPED` (the run was
  stopped; when its engine ended while it had your request, `dapResult`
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
  clears once the org subscribes); data sent to a run whose source drives itself
  (a listener such as Telegram or Discord, or a scan) is refused at once with
  `TASK_INVALID_ARGUMENT` naming the source, since it takes no data: a pipe's
  open throws `PipeException`, an inline `submit()` its own refusal. **Classify on `code`, not
  on `message`**, which is written for people and may be reworded.
- `hint` — troubleshooting text the SDK attached for a developer, absent when
  there is none. Kept out of `message` so an application can show the message
  to an end user without the developer checklist.

A `TASK_AUTH_REQUIRED` refusal (a run whose nodes cannot run on the connections
they name) also carries `missing`, `reason` and `authUrl`; see
[Connection refusals](#connection-refusals). A `TASK_PARAM_REJECTED` refusal (a
call whose `params` the pipeline does not take) carries `errors`; see
[Parameter refusals](#parameter-refusals).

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

A command the server refuses throws `CommandException`, and a refused `submit()`
a `PipeException`; argument errors are plain `Error` — write handlers that catch
the specific classes above first and fall back to `Error`. `ExecutionException` and
`ValidationException` exist and are exported but the SDK does not currently throw
them; don't write handlers that rely on them.

## Connection refusals

A node names the connection it runs on in its config, in the pipeline file
(`"connection": "<name>"`); see [Connections](/clients/typescript/credentials).
A run whose nodes cannot run on the connections they name is refused with `code`
`TASK_AUTH_REQUIRED`. The exception carries:

- `missing`: one `MissingCredential` per node, so all of them can be fixed at
  once. Read it as `err.missing ?? []`; it is empty for any other failure.
- `reason`: set only when no node is to blame. `publisher_left`: the publisher of
  a personal publication's run with no person behind it (a schedule, a webhook,
  run-now) is not a member of the organization. `missing` is then empty.
- `authUrl`: opens the Agent Connections page. Absent on a server with no public
  web address (`RR_APP_URL` unset), where a client opens Settings > Agent
  Connections itself.

Each `missing` entry is `{ node, type, label, name?, reason, level?, credentialId?, scopes?, text }`:

- `node`: the node's id in the pipeline; `type` and `label`: the connection type
  it takes and its label.
- `name`: the name the node gives; absent for `no_connection_name`.
- `level`: `user`, `team` or `org` when a connection was found.
- `credentialId`: the connection found, only when you may see it.
- `scopes`: for `not_allowed`, what is not allowed, as `[{ field, value }]`.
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
reasons, see [Consent](/clients/typescript/credentials#consent).

```typescript
import { CommandException } from 'rocketride';

try {
	await client.use({ filepath: './pipeline.pipe' });
} catch (err) {
	if (!(err instanceof CommandException) || err.code !== 'TASK_AUTH_REQUIRED') throw err;
	if (err.reason === 'publisher_left') console.log('The publisher of this pipeline left the organization.');
	for (const entry of err.missing ?? []) console.log(`${entry.node}: ${entry.text}`);
	if (err.authUrl) console.log('Set up connections at', err.authUrl);
}
```

## Parameter refusals

A call's `params` (`send`, `pipe`, `chat`, `submit`) name a pipeline's
parameters by their public names, the names its `parameters` map gives them. A
name the pipeline does not expose, or a value its setting does not take, is
refused before anything runs, with `code` `TASK_PARAM_REJECTED`. The message
names the refused parameters
(`params rejected on '<address>' (<place>): linkValidity`); the exception also
carries:

- `errors`: one `ParamRejection` per refused parameter, so all of them can be
  fixed at once. Read it as `err.errors ?? []`; it is empty for any other failure.

Each entry is `{ name, reason }`:

- `name`: the parameter, by the public name the call gave it. Empty when `params`
  as a whole is refused (it is not an object of names to values).
- `reason`: why, naming the parameter by that public name and never by the
  setting inside the pipeline it targets: `"linkValidity" must be one of [300, 900, 3600]`,
  `"returnBy" is set to a value that is not one of its options ['reference', 'value']`,
  `not a parameter of this pipeline`. It names the choices, bounds or type the
  parameter takes, never the value sent.

```typescript
import { PipeException } from 'rocketride';

try {
	await client.send(token, data, {}, 'image/png', undefined, undefined, { linkValidity: 7200 });
} catch (err) {
	if (!(err instanceof PipeException) || err.code !== 'TASK_PARAM_REJECTED') throw err;
	for (const entry of err.errors ?? []) console.log(`${entry.name}: ${entry.reason}`);
}
```

The `rocketride` command prints the same lines beneath its error.
