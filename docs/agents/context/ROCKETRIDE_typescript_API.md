---
description: "Agent reference for the RocketRide TypeScript SDK: connect, run pipelines, send data, monitor events, deploy and schedule, and the database sub-client."
---

# RocketRide Client SDK (TypeScript/JavaScript)

A TypeScript/JavaScript SDK for executing RocketRide pipelines using the Debug Adapter Protocol (DAP). This client provides a simplified interface for connecting to RocketRide DAP servers, executing pipelines, managing data transfer operations, and interacting with AI services.

## Features

- **DAP-based communication** for reliable pipeline execution, with full TypeScript type definitions
- **AI chat functionality** with structured JSON responses
- **Streaming data pipes** and parallel file uploads with progress events
- **Event monitoring** for real-time pipeline status; **automatic reconnection** with configurable persistence
- **Cloud file store** with handle-based and convenience read/write APIs
- **Deploy, schedule, and app-publish automation** via typed sub-clients
- **Run-log DVR** for replaying and live-tailing pipeline event streams
- **Command-line interface** for pipeline management

---

## 1. Install & Configure

### Version note: install the server-matched client

The npm registry's `rocketride` can lag the server you work against. Two
rules keep the client and server matched:

- **In an App Builder workspace, do nothing** — the platform vendors the
  connected server's own client to `.rocketride/client/rocketride.tgz`
  and scaffolded apps already pin it (`"rocketride": "file:../../
  .rocketride/client/rocketride.tgz"`). Never replace that pin with a
  registry version.
- **In a standalone script project**, install straight from your
  development server, which always serves its matching client:
  `pnpm add http://{host}:5565/client/typescript` (npm works the same
  way). Fall back to the registry only when you have no server yet.

### Using npm

```bash
npm install rocketride       # install from npm registry
npm install -D rocketride    # as dev dependency
npm install -g rocketride    # globally (for the CLI)
```

### Using pnpm

```bash
pnpm add rocketride          # install from npm registry
pnpm add -D rocketride       # as dev dependency
pnpm add -g rocketride       # globally (for the CLI)
```

### Uninstalling

```bash
npm uninstall rocketride     # npm (add -g for global)
pnpm remove rocketride       # pnpm (add -g for global)
```

The package includes the SDK library, the `rocketride` CLI tool, and the `rocketride/app-sdk` subpath for shell app development.

### Environment Variables

The client reads its defaults from environment variables:

```env
ROCKETRIDE_APIKEY=your-api-key-here
ROCKETRIDE_URI=https://api.rocketride.ai
```

**Important:** the SDK does **not** load `.env` files itself. Load them into `process.env` before constructing the client — for example start Node with `--env-file=.env`, or use a dotenv loader. In Node.js the client copies string values from `process.env` at construction; in the browser there is no ambient environment, so pass `env` explicitly.

Priority order: **constructor parameters** (`uri`, `auth`) → **`config.env`** (when provided it is copied and used *instead of* `process.env` — the two are never merged) → **`process.env`** (Node.js, when `config.env` is omitted) → the built-in default URI `https://api.rocketride.ai`.

```typescript
// Reads ROCKETRIDE_URI and ROCKETRIDE_APIKEY from process.env
const client = new RocketRideClient();

// Override explicitly
const client2 = new RocketRideClient({ auth: 'your-api-key', uri: 'https://api.rocketride.ai' });

// Fully self-contained environment (no process.env involvement)
const client3 = new RocketRideClient({
	env: { ROCKETRIDE_APIKEY: 'your-api-key', ROCKETRIDE_URI: 'https://api.rocketride.ai' },
});
```

The client reads `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` from this map only for its own connection; nothing from it is sent with a run. `setEnv()` replaces the map at runtime.

### Pipeline Settings and Secrets

Nothing fills a `${...}` placeholder: it is text like any other in its setting (a setting that takes a number refuses it). A value reaches a node one of three ways:

- **A secret is a field of the node's connection.** No node holds a key in its settings. A node that needs one names its connection in its config, `connection: 'OpenAI'`; the run finds that name, for the node's type, as the caller's own connection, else their home team's, else the workspace's (§`client.credentials`). A pipeline that writes an `apikey` in a node is refused at validate, start and publish, naming it as a setting the node does not declare.
- **Any other value is written in the node's setting.** That includes a setting the connection narrows, such as an LLM's `model` or Azure Blob Storage's `containers`: the value must be one the connection allows.
- **A per-request value is a pipeline parameter**, passed in `params` on `submit()` or `send()`. A narrowed setting may be one (Qdrant's `collection`): the node refuses a value its connection does not allow. `connection` never is.

**Example pipeline configuration (real providers):** the Qdrant node names its connection and its collection; the service's server and key are the connection's, kept in the keyring.

```typescript
const pipeline = {
	schema: 2,
	project_id: '{guid}', // Replace with your unique GUID
	source: 'webhook_1',
	components: [
		{ id: 'webhook_1', provider: 'rocketride.webhook', config: { hideForm: true, mode: 'Source', type: 'rocketride.webhook' } },
		{ id: 'parse_1', provider: 'rocketride.parse', config: {}, input: [{ lane: 'tags', from: 'webhook_1' }] },
		{
			id: 'qdrant_1',
			provider: 'rocketride.qdrant',
			// The Qdrant connection by name, and a collection it allows
			config: { connection: 'Qdrant', collection: 'my_documents' },
			input: [{ lane: 'documents', from: 'parse_1' }],
		},
	],
};

// The pipeline is sent as written; no environment values go with it
const result = await client.use({ pipeline });
```

---

## 2. Connection & Auth

### Credentials and the two `.env` pairs

You never construct an auth flow. A client your host hands you already
signed in is both the development and the deployment connection, so use it
for every verb family. In a local checkout the platform maintains the
workspace `.env`, and two variable pairs may exist, one per editor-managed
connection — build each client from the pair that matches the verb family:

```typescript
// Development server — run, validate, iterate (use/send/chat/monitors)
const dev = new RocketRideClient({
	uri: process.env.ROCKETRIDE_URI,
	auth: process.env.ROCKETRIDE_APIKEY,
});

// Deployment target — deploy.*, schedules, publishApp/submitApp, build logs.
// Its ABSENCE means .env configures no deploy target: stop and ask the user;
// never run lifecycle verbs against the development pair as a guess.
if (!process.env.ROCKETRIDE_DEPLOY_URI) {
	throw new Error('No deployment target configured - pick one in the editor.');
}
const deploy = new RocketRideClient({
	uri: process.env.ROCKETRIDE_DEPLOY_URI,
	auth: process.env.ROCKETRIDE_DEPLOY_APIKEY,
});
```

A cloud connection's credential is the same persistent key the editor
connects with — usage is identical to a self-hosted key. On
`AuthenticationException`: do not retry or invent a flow; the user signs in
again (in a local checkout, reconnecting in the editor rewrites `.env`). For headless
automation (CI, external schedulers, daemons), mint a key in Account → Keys
and store it in that system's secret store — never copy `.env` values into
anything long-lived.

### Constructor

```typescript
new RocketRideClient(config?: RocketRideClientConfig)
```

**Configuration options (`RocketRideClientConfig`):**

- `auth?: string` — API key/token; used when `login()` receives none, `setEnv()` gave no key, and no earlier login has stored a credential, and wins over `ROCKETRIDE_APIKEY` in the environment (an empty `auth` falls through to it). See the key order in ROCKETRIDE_CONCEPTS.md
- `uri?: string` — server URI (default: `https://api.rocketride.ai`; also `ROCKETRIDE_URI`)
- `env?: Record<string, string>` — environment dictionary; when provided it is copied and used instead of `process.env`
- `onEvent?: (event: DAPMessage) => Promise<void>` — handler for server events
- `onConnected?: (connectionInfo?: string) => Promise<void>` — called once after an accepted authentication (monitor restoration included)
- `onDisconnected?: (reason?: string, hasError?: boolean) => Promise<void>` — called at most once per connection that published `onConnected`
- `onConnectError?: (error: ConnectionException) => void | Promise<void>` — called per failed automatic reconnect attempt (persist mode)
- `onProtocolMessage?` / `onDebugMessage?: (message: string) => void` — protocol (credential-redacted) / debug logs
- `onTrace?: (traceType: TraceType, message: DAPMessage) => void` — invoked before every `call()` (`TraceType.Request`) and after completion (`Success`/`Error`); credential fields redacted
- `public?: boolean` — open a public (unauthenticated) connection; only `rrext_public_*` commands allowed
- `persist?: boolean` — automatic reconnection (default: false); `requestTimeout?: number` — default per-request timeout in ms (default: none)
- `maxRetryTime?: number` — **deprecated**; accepted but ignored (persistent reconnects retry until stopped)
- `wsPath?: string` — WebSocket path override (default: `/task/service`); `module?: string` — module name for client identification
- `clientName?` / `clientVersion?: string` — friendly client name/version sent during auth

**Reconnect behavior (persist mode):** capped **linear** backoff — the delay grows by 250 ms per failure up to a 15-second ceiling — and transport errors retry forever. An `AuthenticationException` stops retrying (fix credentials and reconnect); each failed attempt is reported through `onConnectError`.

### High-Level: connect() / disconnect()

#### `connect(credential?, options?): Promise<ConnectResult>`

Connect and authenticate in a single call — a wrapper around `attach()` + `login()`. `credential` is an API key string, an `rr_` user token, a Zitadel access token, **or** an OAuth PKCE object `{ code, verifier, redirectUri }`; `options` is `{ uri?, timeout? }` per-call overrides. Returns a `ConnectResult` with the full identity payload (user, organization, teams, apps, capabilities); throws `AuthenticationException` when the server rejects the credential. Credential resolution checks the argument, then a key `setEnv()` gave, then stored client state (seeded by `config.auth`, updated after each successful auth), then the configured environment (`ROCKETRIDE_APIKEY`); an empty value counts as not given.

```typescript
// API key
const info = await client.connect('your-api-key');

// OAuth PKCE (browser sign-in flows)
const info2 = await client.connect({
	code: authorizationCode,
	verifier: pkceVerifier,
	redirectUri: 'https://yourapp.example/callback',
});
console.log(info2.displayName, info2.organization?.name);
```

**The identity payload is the discovery call** — org, teams, and developer
id all arrive on connect; nothing needs a follow-up request. The fields
that drive deploy/publish decisions:

- `userId` / `displayName` / `email` — who authenticated
- `devTeam` — the HOME team: the first of `teamOrder`; runs of pipelines you
  send bill to it
- `teamOrder` — the team ids `@team` resolution walks, first to last
  (`account.setTeamOrder()` reorders it)
- `organization` — `null` without an org membership, else the ACTIVE
  org (a user may belong to several; `account.getProfile()` lists them
  as `memberships`, `account.setDefaultOrg(id)` switches, and
  `account.leaveOrg(id)` leaves one):
  - `id`, `name`
  - `defaultDevTeamId` — id of the org's default development team (the
    team invites pre-select), or null when it has none
  - `isLastAdmin` — true when the user is the org's only active admin
    (`leaveOrg` is refused until another member is promoted)
  - `permissions` — ORG-level grants (e.g. `'org.admin'`)
  - `developerId` — the org's publisher slug, the first segment of every
    app id; `null` until the org registers as a developer, always absent
    on OSS servers
  - `teams` — the user's team MEMBERSHIPS: `{ id, name, permissions }`
    each, with team-scoped permissions (`'team.admin'`, `'task.control'`,
    `'task.data'`, `'task.monitor'`, `'task.store'`). There is **no
    top-level teams list** — memberships live here, under the org.
- `capabilities` — `['oss']` or `['saas']`; `apps` — the user's desktop
  app entries; `serverVersion` — when the server sends it

`disconnect(): Promise<void>` deauthenticates and closes the connection (wrapper around `logout()` + `detach()`); `isConnected(): boolean` is true when the transport is connected regardless of authentication (equivalent to `isAttached()`).

### Lifecycle Primitives: attach / login / logout / detach

Lower-level primitives that `connect()`/`disconnect()` build on — open a transport, authenticate, and tear down independently.

Every login also names the wire protocol the SDK speaks: the auth arguments carry `protocol: 2`, and `getServerInfo()` reports the server's own value as `protocol`. That one number decides compatibility; package versions are never compared. A server refuses a login whose `protocol` it does not speak with the error code `TASK_VERSION_MISMATCH` and closes the connection, so `login()`/`connect()` throw `AuthenticationException`. A 1.x SDK sends no `protocol`: the server serves it as protocol 1 and translates the renamed wire fields (`pipe_id` beside `pipeId`) at the connection, until that support is retired.

- `attach(uri?: string, options?: { timeout?: number }): Promise<void>` — open the WebSocket transport without authenticating. If `uri` differs from the current one, the client detaches first; if already attached to the same URI this is a no-op. After attach, public (`rrext_public_*`) APIs are available
- `login(credential?, options?): Promise<ConnectResult>` — authenticate over an already-attached transport; same credential forms as `connect()`. If `options.uri` differs, it detaches and re-attaches first. Throws `AuthenticationException` on failure; the server ends a connection whose login it refused, so the client closes it too and the next `login()` opens a new one (a `persist` client re-attaches without logging in). A login superseded by a newer `login()`/`logout()`/`detach()` rejects with `LoginAttemptCancelledError` (`reason`: `'superseded' | 'logout' | 'detached'`)
- `logout(): Promise<void>` — deauthenticate (sends `deauth`) and clear client auth state. The transport stays attached, so public APIs keep working
- `detach(): Promise<void>` — close the WebSocket transport entirely and stop reconnection
- `isAttached(): boolean` — transport connected; `isAuthenticated(): boolean` — auth handshake succeeded on the current connection

```typescript
await client.attach();              // transport only — public APIs now available
await client.login('your-api-key'); // authenticate
await client.logout();              // drop auth, keep transport
await client.detach();              // close transport
```

### Identity & Connection Accessors

- `getAccountInfo(): ConnectResult | undefined` — the `ConnectResult` from the last successful authentication. Refreshed automatically when the server pushes an `apaext_account` event (e.g. after a plan or org change). Its `platformPlan?: { appId; status; plan }` is the organization's RocketRide plan (`status` `''` and `plan` `null` when it has none); it is absent on an open-source server, which sells no plans
- `getOrgId(): string | undefined` — the user's organization ID (shortcut for `getAccountInfo()?.organization?.id`)
- `getConnectionInfo(): { connected: boolean; transport: string; uri: string }` — connection snapshot
- `getApiKey(): string | undefined` — the current credential. After authentication this holds the server-issued `rr_` session token, which persist-mode reconnects replay
- `setEnv(env: Record<string, string>): void` — replace the client's environment map (seeded from `config.env` or `process.env`), read only for the client's own connection: `login()` consults its `ROCKETRIDE_APIKEY` when no credential is passed, ahead of the constructor `auth`. Nothing from it is sent to a run. The map is copied — later caller-side mutations have no effect
- `ping(token?: string): Promise<void>` — lightweight connectivity test; pass a task token to ping through a task context

With `persist: true`, a dropped connection reconnects automatically and replays all active monitor subscriptions; `onConnected`/`onDisconnected`/`onConnectError` report the lifecycle. Call `disconnect()` to stop reconnection.

### Static Methods

#### `RocketRideClient.getServerInfo(uri: string, timeout?: number): Promise<ServerInfoResult>`

Probe a server for its capabilities **without authenticating**. Opens a temporary public connection and returns `{ version, capabilities, platform?, apps?, stripePublishableKey?, posthogPublishableKey?, posthogHost?, endpoints }`. The PostHog pair is the environment's product-telemetry config (absent = telemetry off); the `endpoints` block is always resolved to absolute URLs (`api` = where clients open the WebSocket, `ui` = the environment's public web address) — never branch on presence.

```typescript
const info = await RocketRideClient.getServerInfo('localhost:5565');
if (info.capabilities.includes('saas')) { /* cloud server — show cloud sign-in options */ }
```

#### `RocketRideClient.normalizeUri(uri: string): string`

Normalize free-form user input into a fully-formed HTTP/HTTPS URL. Bare hostnames get `http://` prepended; non-cloud URIs without an explicit port default to `5565`.

#### `RocketRideClient.resolveEndpoints(endpoints, probedUri): { api: string; ui: string }`

Resolve a raw probe `endpoints` block against the probed URI: the `'origin'` sentinel (and any absent key) resolves to the probed address. `getServerInfo` already applies this — call it directly only when handling raw probe bodies yourself.

#### `RocketRideClient.withConnection(config, callback): Promise<T>`

Static factory for automatic connection management (equivalent to Python's `async with`):

```typescript
const result = await RocketRideClient.withConnection({}, async (client) => {
	// Client is already connected; empty config uses environment settings
	const pipelineResult = await client.use({ pipeline });
	return client.send(pipelineResult.token, 'data');
});
// Client automatically disconnects after the callback completes
```

#### `await using` (Symbol.asyncDispose)

```typescript
// Requires TypeScript 5.2+ and Node.js 20+
await using client = new RocketRideClient({ auth: 'your-api-key' });
await client.connect();
const result = await client.use({ pipeline });
// client.disconnect() runs automatically when leaving scope
```

---

## 3. Pipeline Execution

### `use(options): Promise<Record<string, unknown> & { token: string }>`

Start a RocketRide pipeline. Returns the server response body; `token` is the CONTROL ID — an opaque transient handle, valid for the life of the control, that every subsequent per-task call (`send`, `pipe`, `terminate`, `getTaskStatus`, the monitor verbs) takes. Never persist it: it dies with the control; a restart keeps the control and its id. The task address `developerId.pipelineId[.source]` rides beside it as `address`.

A pipeline you send runs as your own run, on `@me`; there is one kind of run. The server answers with what already serves that pipe for you:

- **Nothing serves it:** a new run of yours starts (`converged: 'started'`, `reused: false`).
- **Your run of the pipe runs the same pipeline:** it answers as it is; the same `token` comes back, and its ttl and trace level are unchanged.
- **Your run of the pipe runs another pipeline:** unless it is your Play run (below), it is restarted in place with the one you sent and this call's `ttl` and `pipelineTraceLevel`. It keeps its `token` and your monitors, requests already open finish on the engine they opened on, and the call returns once the run is running again. A run you reached by name from a published pipe becomes your own run of the pipeline you sent: a later call by name gets it until it ends, then the published version answers again.

The last two answer `converged: 'none'`, `reused: true`. Only your own run is ever changed by what you send; other people's runs of the same pipe are never touched. "The same pipeline" compares the resolved configuration, the roots, the parameters, the pipeline's shape and every node's version; the name, description, layout, notes, `ttl` and `pipelineTraceLevel` are not compared. With `useExisting: true` your run is attached as it runs, and the result's `ignored` lists `pipeline` when it runs another pipeline. `restart()` puts a new configuration on a run by its control id. No environment values go with a start: nothing fills a `${...}` placeholder in a pipeline, and a start that still carries a non-empty `env` (this client sends none) gets `env` listed in `ignored`.

**Engines, Play and limits.** Runs of the same pipeline shape and node versions share one engine across callers. A shared engine runs on standard settings: the `threads` and `args` you pass for a run on it are not applied and are listed in `ignored`. On a shared engine your run pays for the CPU its own requests used. A pipeline whose source drives itself (a scan or a listener) keeps an engine of its own, paid by its owner. The builder's Play runs on an engine of its own, where the task arguments and thread count apply; while your Play run of a pipe is live it answers your other calls for that pipe as it is, except a call by name that names a version (a call with another pipeline gets `pipeline` in `ignored`), and it is kept while you monitor or profile it. Every start and restart checks your organization's credit (`OUT_OF_CREDITS` when there is none). A call that would start a new run is refused with `TASK_ENGINE_UNAVAILABLE` when the organization already has as many active runs as its plan allows (the message names the limit; idle runs count until their ttl ends; open source sets no limit). An organization admin sees your runs of pipelines you send as they see your published ones.

**Options (all optional, but one of `pipeline`/`filepath` is required):**

- `pipeline?: PipelineConfig` — flat pipeline object (`components`, `source`, `project_id` at top level; an object wrapped as `{ pipeline: { ... } }` is unwrapped, as in the Python client). `project_id` is REQUIRED: a spec without one is refused with `invalid_argument` (`field: 'project_id'`)
- `filepath?: string` — path to a `.pipe` or JSON file (Node.js only); `{ "pipeline": { ... } }` wrappers are unwrapped automatically; a missing file rejects with Node's `ENOENT` error (`code: 'ENOENT'`, `path`) carrying the Python client's message, `Pipeline file not found: '<path>'. ...`
- `token?: string` — overrides the pipeline-id segment of the task address (the `project_id` of the spec): the run is addressed `developerId.<token>.source`. One segment of letters, digits, `_` and `-`. Pass a distinct value per instance to run the same pipeline more than once at a time, and terminate what you start. Not a credential, and not what the result's `token` carries: the developer id and the owner still come from your account
- `source?: string` — override the pipeline's source component
- `threads?: number` — number of execution threads, applied on the builder's Play engine of its own (an isolated run), where a value outside `1`..`64` is refused with `TASK_INVALID_ARGUMENT`; on a shared engine it is not applied and is listed in `ignored`. **No client default**
- `useExisting?: boolean` — validate and resolve the submitted pipeline, then attach to your run already live for this `(project_id, source)` as it runs, whatever its configuration (the result's `reused` flag says it happened; `ignored` lists `pipeline` when it runs another one)
- `args?: string[]` — extra command-line flags for the run's engine process (see the note below), applied on the builder's Play engine of its own; on a shared engine they are not applied and are listed in `ignored`. Not a data channel
- `ttl?: number` — idle time-to-live in seconds (server default when omitted; `0` = no timeout)
- `pipelineTraceLevel?: 'none' | 'metadata' | 'summary' | 'full'`: when set to anything other than `'none'`, the run emits flow events (`apaevt_flow`) and records per-object traces, from lane writes to invoke calls; read them with a `'flow'` monitor subscription or the run-log trace calls (the `use()` result has no `_trace` field).
  - `'metadata'` records components, lanes and sizes without payloads.
  - `'summary'` adds JSON sizes, classification counts and the final response.
  - `'full'` adds payloads such as model requests, tool input and output, and answers.
  - A `use()` your running run answers as it is (the same pipeline, or `useExisting: true`) keeps that run's trace level and ignores this one; a `use()` that restarts it in place with another pipeline takes this one
- `name?: string` — display name for the task (shown in dashboards); derived from the filename when `filepath` is used
- `env?: Record<string, string>` — deprecated and ignored, never sent: a pipeline reads no environment, so a value is typed into the node or comes from the connection the node names
- `appId?: string` — the app this pipeline is run for: its registry name `developerId.slug` (see "Running a pipeline for an app" below; in an app on the shell, the app's client adds it). Omit it outside an app
- `app?: AppPipeRef` — an app's OWN pipe, by reference, in place of `pipeline`/`filepath`: `{ appId, pipe, version }` (see "Running an app's own pipe by reference" below). No `token` or `appId` with it

#### Running an app's own pipe by reference (`app`)

`use({ app })`, `submit({ app })` and `validate({ app })` name one of the app's deployed `.pipe` files instead of sending a pipeline. The server loads it itself, so the run is verifiably the app's: each node finds the connection the pipe names among the caller's own, their home team's and their workspace's (an app published by another organization asks for consent first), and a body-sent run of the same app never shares its control.

```typescript
// In an app on the shell loaded from a deployed version: pass only the pipe. The app's
// client fills appId and the registry version the shell loaded, so the pipe always
// matches the UI that is running
const { client } = useShellConnection();
const started = await client!.use({ app: { pipe: 'pipelines/summarize.pipe' }, useExisting: true });
const answer = await client!.submit({ app: { pipe: 'pipelines/summarize.pipe' }, data: 'Summarize this' });

// In a dev preview (App Builder): the app names a deployed version itself
await client!.use({ app: { pipe: 'pipelines/summarize.pipe', version: 7 } });

// Anywhere else (a Node script, getClient()): pass all three
await client.use({ app: { appId: 'acme.brandy', pipe: 'pipelines/summarize.pipe', version: 7 } });
```

- **Dev previews.** The server serves an app's pipes by reference only from a deployed version, and holds no dev state: a dev preview's code (App Builder, an `rrdev` page) came from no registry version, so its client has no version to fill and refuses `app` without one, before any request. To run by reference from a preview, the app's code passes `app.version` itself: a deployed version the server serves you (its pipe is that version's, not your workspace's edits). A preview by an organization with no developer id loads as `local.<slug>`: it has no registry name (nothing it could have deployed), so it runs its pipes by body only (`use({ pipeline })`).

- `pipe` is the file's path in the app's deployed source: from the app's own folder (`pipelines/summarize.pipe`), or, for a file an `appManifest.include` brings in from outside it, its path from the workspace root the app was packed from.
- `version` must be a version the server serves you right now (the same check that decides whether the app's bundle loads for you; a subscription app's version needs the subscription). Anything else is refused with one message for a version that is not served to you and one that does not exist.
- The server runs the pipe only when it is one the version recorded at deploy and its bytes are unchanged; otherwise the call is refused (`TASK_INVALID_ARGUMENT`, `field: 'app'`, for a pipe the version did not ship). A version deployed before apps recorded their pipes is refused by reference until it is redeployed; a run that sends its pipeline (`use({ pipeline, appId })`) keeps working.
- The run is a spec run for the app (`address` in the app's namespace, `appId` in the result), with its own control: `useExisting` attaches only to a by-reference control of that app, never to a body-sent one. `restart()` refuses it (its pipeline is the app's version's): terminate it and `use({ app })` again.
- `source`, `useExisting`, `ttl`, `threads`, `args` and `pipelineTraceLevel` apply as on any spec call; `token` and `appId` are refused beside `app`.
- On an OSS server every deployed, built version of the app is servable to every caller (open serving on a single-organization server), so the version check there passes for any built version.

#### Running a pipeline for an app (`appId`)

An app that runs its own pipeline runs it with its own id, so the run is attributed to the app. It is attribution only: you pay for the run exactly as without it (your organization, you, your home team).

In an app on the shell the id is added for you. The client an app gets from `useShellConnection()` or `useClient()` stamps the app's registry name on a spec `use()` or `submit()` that sets no `appId` (a call's own `appId` wins; a name call is left alone). It stamps only a registry name: a preview by an organization with no developer id loads as `local.<slug>` and carries none, and neither do first-party apps, whose ids are bare. A client from `getClient()`, and any client outside the shell, adds nothing, so pass it yourself there, under the same rule:

```typescript
// Through the app's client: the id rides without being passed. The client is null while the
// shell is still connecting, so the effect starts the run once the connection is up (and
// again after a reconnect), keeping the control id for later calls. A refused start lands
// in `error`: show it with a Retry that bumps `attempt`, which runs the effect again
const { client, isConnected } = useShellConnection();
const [token, setToken] = useState<string | null>(null);
const [error, setError] = useState<string | null>(null);
const [attempt, setAttempt] = useState(0);
const retry = () => setAttempt((n) => n + 1);
useEffect(() => {
	if (!client || !isConnected) return;
	let cancelled = false;
	setError(null);
	client
		.use({ pipeline, useExisting: true })
		.then((started) => {
			if (!cancelled) setToken(started.token);
		})
		.catch((err: unknown) => {
			if (!cancelled) setError(err instanceof Error ? err.message : String(err));
		});
	return () => {
		cancelled = true;
	};
}, [client, isConnected, attempt]);

// Through getClient() in the app (a component reads the id): pass it, but only a registry
// name; a local.<slug> preview has none to pass (the server refuses a bare id)
const { activeAppId } = useWorkspace();
const appId = activeAppId.includes('.') && !activeAppId.startsWith('local.') ? activeAppId : undefined;
const again = await getClient()!.use({ pipeline, useExisting: true, appId });
```

A Node script has no workspace to read the id from: it passes the app's registry name (`acme.brandy`) from its own configuration.

- The id is the full registry name (`acme.brandy`), never the bare slug. Anything else is refused with `TASK_INVALID_ARGUMENT` (`field: 'appId'`). The grammar is the only check: the server does not look the app up, so there is no permission or subscription to hold for it.
- The spec runs in the **app's** developer namespace: `address` reads `<app developerId>.pipelineId.source`, and the result carries `appId`. An organization that has claimed no developer id can therefore run a store app's pipeline; without `appId` such a call is refused for the missing developer id.
- A control started for an app is that app's alone. The same spec without `appId`, or with another app's, is another control (the app never decides the engine: runs of one shape share it), and `useExisting` attaches only inside the same app. Keep the control id (`token`) `use()` returned: `getTaskToken()` and a bare address do not find a control started for an app, so recover it after a reload with the same `use({ ..., useExisting: true, appId })`.
- `appId` is for spec calls. A named pipeline's usage is attributed to its own publication whoever calls it, so `submit({ name, appId })` ignores the argument and lists it in `ignored`.

`use()` resolves once the run has started. A source that runs by itself (its service declares `sourceKind` `scan` or `listener`, or none, which is a scan) counts as started when its run already completed cleanly before it was seen running, as a scan of a small folder does: `use()` resolves as for any start. A request source whose run completed before it could take data rejects with code `TASK_COMPLETED`, and a run that failed rejects with its own failure.

```typescript
// From a .pipe file / from a flat config / reusing an existing pipeline:
const result = await client.use({ filepath: './chat.pipe' });
const result2 = await client.use({ pipeline: { components: [/* ... */], schema: 2, source: 'chat_1', project_id: '...' } });
const result3 = await client.use({ filepath: './chat.pipe', useExisting: true, ttl: 3600 });
console.log(`Pipeline started with token: ${result.token}`);
```

#### Runtime engine arguments (`args`)

`args` rides the start request as a plain string array and is appended to
the command line of the engine process that runs the task — each entry
becomes one argument (an entry containing spaces is split shell-style).
The arguments configure the run's ENGINE, not your components:

```typescript
// Verbose component tracing in the run's output feed (applied on an engine of your own):
const { token, ignored } = await client.use({ pipeline, args: ['--trace=debugOut'] });
// On a shared engine: ignored includes 'args', and the engine runs on standard settings
```

- Use them for engine runtime flags such as `'--trace=debugOut'`.
- They apply only where the run has an engine of its own, as the builder's Play does. Runs of one shape share an engine on standard settings, so there `args` (and `threads`) are not applied and the result's `ignored` lists them.
- They are **not** a data channel into the pipeline: components never
  receive them as input. Send data with `send()`/`chat()`, configure
  components in the pipeline config itself, and pass per-request values
  as pipeline parameters (`params`).
- They apply at task start only — attaching to an already-running task
  (`useExisting: true`) leaves the running process's arguments unchanged.

### `restart(options): Promise<void>`

Restart a running pipeline with a new configuration: the server puts it on the control `token` names IN PLACE, in one round trip. **A restart keeps the control and its id**: keep sending to the id you hold and keep your monitors. Nothing is started by the restart: when the new configuration needs another engine, the control's next request starts it, or joins it when another holder already runs it (until then the control reads stopped), and requests already open finish on what they opened on. A control the restart moves off its engine says so twice: its status reads stopped with `awaitingRequestAfterRestart: true` (see `getTaskStatus()`), and listeners of the `task` event class get an `apaevt_task` `end` with `reason: 'restart'`; its next request sends `begin`: the engine's own when it starts the engine, and one the server sends for the control, once, when it joins an engine already running (that one carries no `beginSeq`). A restart that is refused leaves the control as it was. The IDEs' Restart action is this call (Play is `use()`). Options: `token` (the existing control id; optional in the type, as it was in SDK 1.x, and required to run: a call without one throws before anything is sent, so resolve it with `getTaskToken()` first when you hold only project/source), `projectId`, `source`, `pipeline` (required); `teamId?` (address the team's DEPLOY run; omit for your own run of a pipeline you sent). A foreign `token` rejects with `permission_denied`.

No environment values go with a restart, as none go with `use()`. Resolves to nothing: the control keeps its id.

```typescript
const token = await client.getTaskToken({ projectId: 'proj-123', source: 'webhook_1' });
if (token) {
	await client.restart({ token, projectId: 'proj-123', source: 'webhook_1', pipeline });
	await client.send(token, 'next request'); // the same id; this request starts the new engine if one is needed
}
```

### `submit(options): Promise<SUBMIT_RESULT>`

One request through a named or inline pipeline: `use()` plus one `send()`, sharing one resolver. Options: exactly one of `name`, `pipeline`, `filepath` (Node only) or `app` (an app's own pipe by reference, as on `use()`), plus `source?`, `params?`, `data?`, `objinfo?`, `mimetype?`, `onSSE?`, `threads?`, `args?`, `ttl?`, `pipelineTraceLevel?`, `appId?` (the app a spec is run for, as on `use()`; spec calls only).

- **`name`** is the address `[<root>/]developerId.pipelineId[.source]`. A bare address is resolved rung by rung, in order: `@me` (your run of a pipeline you sent, or of your personal deployment; a name never starts a pipeline you sent), each team in your team order (a key scoped to endpoints uses its own team), your active organization's `@org`, then `@public`. On each rung your run there answers as it is, else that rung's publication starts one, before any later rung is looked at: your `@me` publication starts even while you have a live run on a team rung. A rooted address walks only its root's rung and never falls through: `@me/acme.docBrain`, `@public/...`, `@Production/...` (a team by name, any case) or `=team/<tid>/...` (by id; a scoped key's frozen team refuses any other), and `@org/...` or `=org/<oid>/...` (your active organization only); nothing there is `TASK_NOT_REGISTERED` naming that one rung. `=user/<uid>/...` is refused, and `@team/...` and `@user/...` are retired. A `:<version>` suffix (`acme.docBrain:12`) runs that registry version on the rung that answers (a pipeline you sent, your Play run included, never answers a call that names a version, and is left as it is for your calls that name none): the rung's published version is an ordinary call, any other version needs `task.control` on that rung (an org admin on `@org`), and `@public` serves only `ready` versions; a version whose deploy failed is `TASK_NOT_REGISTERED` on every rung; a pinned run is a control of its own. The per-call `team` option is retired: write the root instead. A rung's publication starts from its artifact. An address without a source (`acme.docBrain`) means the pipe's default source (the `source` of the version the rung publishes, or its one marked source): your live run of that source answers, or the publication starts it; another live source answers only by its full address, for every call that takes a name, monitoring included. A pipe with several sources and no default needs the source named (`TASK_SOURCE_REQUIRED` lists the live ones); so do several of your own live runs of a pipeline you sent, which has no publication and so no default. On a team rung, a pipe whose source runs on its own (a listener or a scan, not a webhook or other request source) is started by name only for a caller holding `task.control` on that team; with `task.data` alone the call is refused. A request source starts on `task.data`. `ttl` is ignored on a name call, and so are `threads` and `args` on a shared engine; each is listed in `ignored`.
- **`pipeline` / `filepath`** run as your own run on `@me`, by the rules of `use()`. `project_id` is REQUIRED (`invalid_argument`, `field: 'project_id'`). Your run of the pipe answers as it is for the same pipeline, and is restarted in place (same `token`) for another, except your Play run, which answers as it runs (`converged: 'none'` either way); with nothing serving you a new run starts (`converged: 'started'`). Only your own run is ever changed. On a shared engine `threads` and `args` are not applied and are listed in `ignored`; the builder's Play runs on an engine of its own, where they apply.
- Data up to `SUBMIT_INLINE_MAX` (1 MiB) travels inline in the one request; larger data streams through a pipe on the control the server answered with (a call with `onSSE` goes inline to a server whose login answer names `process` in `serverFeatures`; to any other it streams). Same result either way.
- No timeout of its own, on either side: the request runs until the pipeline answers or fails (a request timeout configured on the client still applies, as your own bound). To stop a request, stream it through your own `pipe()` and call `cancel()` on it. The pipeline stays up afterwards and expires on its idle ttl.
- **Paid pipes (SaaS).** On the hosted deployment, a published pipe whose store listing is `subscription` or `paywall` serves another org only while that org holds an active (or trialing) subscription to it; an OSS server has no store billing and serves every publication to every org. Without one, `submit` and a pipe's `open()` (from `send` or `pipe`) reject with a `PipeException` whose `code` is `SUBSCRIPTION_REQUIRED`, and a standalone `tool` call reject with an error whose message names the subscription, before anything runs; the HTTP endpoints (`/webhook`, `/task/data`) answer `400` with the code at `error.code` (a form of which only some parts were refused answers `200`, with the code at `data.objects.<name>.error.code`); the message names the plan and the catalog URL to subscribe at. The publisher's own org, a pipeline you sent and your own `@me` rung are never asked; a `free` pipe never is. A key scoped to endpoints is refused on every pipe that is not free (`permission_denied`, the message names the account key it needs): call a paid pipe with your own account key.

Returns the pipe close body plus the stamps `token` (the control id that answered: opaque, transient, valid for the life of the control; never persist it), `address` (the address that answered), `resolved` (`'@me'`, `'@team'`, `'@org'`, `'@public'`; a pipeline you sent answers on `'@me'`), `team` (on `@team`), `version` (not on a pipeline you sent), `engineKey`, `converged` (`'none'`, `'started'`), `ignored` (what a name call passed that the server did not apply: `threads` and `args` on a shared engine, `env`, `ttl`, `appId`; on a spec call, `threads` and `args` on a shared engine, and `pipeline` when your Play run answered) and, for a spec run started for an app, `appId`.

```typescript
const result = await client.submit({ name: 'acme.docBrain', data: 'What is in this file?' });
console.log(result.resolved, result.answers);

// The zero-publish loop: your own run of a local spec (an edited file restarts it in place)
await client.submit({ filepath: './docBrain.pipe', data: '...' });
```

### `terminate(token: string): Promise<void>`

Terminate a running pipeline. `token` is the control id; the control is removed at once and its id is dead afterwards. Termination is immediate and final. When no other control holds the pipeline's engine, the server stops the engine at once: it signals the engine process to stop and kills it if it has not exited within 5 seconds. Nothing waits for items in flight, and an object still open on the control (an upload, for example) can no longer be written or closed. When other controls hold the same engine, only this control goes and the engine keeps serving them. Start a new pipeline for further processing.

### `getTaskStatus(token: string, options?: { timeout?: number | false }): Promise<TASK_STATUS>`

Get the current status of a running pipeline. `token` is the control id; the body carries `controlId` beside the status fields. The call is bounded to **15 seconds by default** so callers do not hang if the engine stops responding; pass `{ timeout: false }` to fall back to the client-level request timeout only, or a number of milliseconds to override.

A control a `restart()` moved off its engine reads stopped until its next request: `state` CANCELLED, `completed` true, `status` `'Stopped'`, `engine.availability` `'stopped'`, and `awaitingRequestAfterRestart: true` (`TASK_STATUS.awaitingRequestAfterRestart?: boolean`), which tells it apart from a run that ended. The field is absent from every other status. The same body reaches `summary` monitors as an `apaevt_status_update` when the restart moves the control.

```typescript
// status.state is a TASK_STATE number (3 = RUNNING, 5 = COMPLETED, ...)
// Prefer status.completed — it flips true once the task finishes. Only a run
// that ends by itself (a scan) finishes alone: a webhook, chat or dropper
// source keeps running until terminate() or its idle ttl, so do not wait on
// completed for one of those. A control a
// restart() moved reads completed before its next run has started, so keep
// polling while awaitingRequestAfterRestart is set.
for (;;) {
	const status = await client.getTaskStatus(token);
	if (status.completed && !status.awaitingRequestAfterRestart) break;
	await new Promise((resolve) => setTimeout(resolve, 1000));
}
```

### `getTaskToken(options): Promise<string>`

Resolve a running task's control id from its project ID and source component — the id `terminate()`, `restart()`, `send()` and the status verbs take. Use it to find a control another session started (the id `use()` or `submit()` gave you stays valid across a restart). **Throws** when there is no such run, and when there is one you may not see: the server resolves the run and checks `task.monitor` through one path, so a missing run and a refused one both come back as an error rather than as a value. There is no "not found" return to read -- a successful answer always carries the control id. Options: `projectId`, `source`; `teamId?` resolves the team's DEPLOYED run (the scope IS the kind). Omit it and you get the first run that answers: your own run of a pipeline you sent, your own deployment's, your teams' in team order, your organization's, then yours on the store; on your own place, a team's and the organization's, a scheduled run you may watch answers when you have none there. So without it the id may be a deployment's: check before you stop it. `projectId` is the pipeline's own id, or its full name `developerId.pipelineId` as a deployment row has it; your run of another publisher's store pipeline is found by the full name only. A deployment row's `teamId` is passed back unchanged: a team's (`=team/<id>`), your own (`=user/<id>`), your organization's (`=org/<id>`) or the store's (`@public`) finds the run on that place and no other (on the store's, your own run; one a schedule or a run-now started there is found only on a local install, where you and the organization have one id).

```typescript
const token = await client.getTaskToken({ projectId: 'proj-123', source: 'webhook_1' });
```

### `getTaskPipeline(token: string): Promise<Record<string, unknown> | undefined>`

Return the pipeline configuration for a running task, exactly as stored. **Throws** when there is no such task, and when there is one you may not see, for the reason above. `undefined` means something else: the control carries no pipeline, which is a control's state rather than a lookup failure. A run that serves through a publication runs its publisher's pipeline, and only the publisher's organization reads it: for your run of another organization's published agent the call is refused (a `PermissionError` from the server), and the `rrext_get_tasks` row of that run carries `pipeline: null`.

### `interfaces(address: string): Promise<PipeInterfaces>`

What the publication that answers `address` offers a front end: its callable nodes by address and catalog `classType`. ONE pure read — no engine is started, no hold is taken, nothing is billed. The address resolves the way `submit()` resolves a name (your `@me` publication, your teams in team order, the publisher's `@public` one; a rooted address such as `@Production/acme.docBrain` reads only that rung); the pinned version's spec is projected server-side and never leaves the server. Sources sit under their own address (`acme.docBrain.chat`), every other node under the pipe address (`acme.docBrain`, the default source). Filter with plain equality on the classType word (`chat`, `dropper`, `database`), then call the node with `tool({ address, nodeId, tool, input })` — a standalone tool call starts a dormant engine. Your own live run of a pipeline you sent (Play in the Builder, or a `use()`) answers first on `me`, with the spec it runs and `version: null`; nothing has to be running on any rung. When a team's publication or run answers, `teamId` is the team as a deployment row names it (`=team/<id>`, passed back unchanged) and `handle` is the name to show you (`@Development`). Throws `TASK_NOT_REGISTERED` when no rung serves you.

```typescript
const { rung, version, interfaces } = await client.interfaces('acme.docBrain');
const databases = interfaces['acme.docBrain']?.database ?? [];   // [{ nodeId: 'db_main', name: 'Ops DB' }]
const dialect = await client.tool({ address: 'acme.docBrain', nodeId: databases[0].nodeId, tool: 'dialect' });
```

The answer also carries `parameters`: the pipeline's per-call parameters as a caller sees them, in the publisher's order. Each is `{ name, default, type?, title?, description?, enum?, minimum?, maximum?, items? }`: `name` is the key a call sets in `params`, `default` is what a call gets when it omits it (the publisher's configured value, else the node's default), and `items` (`{ type }`) is the item type of a list parameter whose items are single values. The node and field behind a name are not told.

```typescript
const { parameters = [] } = await client.interfaces('acme.docBrain');
// [{ name: 'maxEdge', default: 1024, type: 'integer', minimum: 256, maximum: 4096, description: 'Largest input edge' }]
```

It also carries `sources` (`PipeSourceMap`): what each source IS, by the source's own address, from its service's declaration (the classType words cannot tell a Telegram bot from the local file system; both carry `source` alone). Each is `{ nodeId, name, title, kind, entry, lanes }`: `kind` is the service's `sourceKind` (`request`: every unit arrives as a caller's request; `listener`: it listens on an outside channel; `scan`: it reads a store on its own; a service that declares none is a scan), `entry` is `tool` for a source that hosts tools or is one, else `data`, and `lanes` are the lanes it declares on `_source`. Only a `request` source is sent to.

```typescript
const { sources = {} } = await client.interfaces('acme.docBrain');
// { 'acme.docBrain.chat': { nodeId: 'chat', name: 'chat', title: 'Chat', kind: 'request', entry: 'data', lanes: ['questions'] } }
```

### `validate(options): Promise<ValidationResult>`

Validate a pipeline configuration without starting it — a pre-flight check before `use()`. Options: exactly one of `pipeline` or `app` (an app's own pipe by reference, loaded as `use({ app })` loads it); `appId?` (the app the pipeline is run for, `developerId.slug`, as on `use()`); `source?` override, resolved with the same logic as `use()` (explicit option → pipeline's `source` field → the single component whose `config.mode` is `'Source'` → with none marked, the single source node whose schema has no `mode`, such as `telegram` or `filestore_source`; its schema refuses `hideForm` and `mode`, so give it only `type`, and name it in `source` when the pipeline has more than one start); `structureOnly?: boolean` (when `true`, validates structure, wiring, config, and static credential declarations without looking up any connection, so the result has no `credentials`; useful in CI against fresh engines with empty keyrings). It checks what `use()` checks, then checks a whole pipeline against the services it names: each provider is a service on the engine, each control entry sits on the node being called, and each input's lane is one its upstream node produces and its node takes. A node with no lanes, such as a tool, is not checked for the lanes it takes, and a `"*"` in a node's lanes matches any lane. `use()` does not make those last checks, so a pipeline with a wiring error can still start, then fail or lose data. Returns `{ errors, warnings, credentials, ... }`; treat any `errors` as a reason not to run. `warnings` are non-fatal: a deprecated setting or choice in use is one (`<Title> is deprecated`). `credentials` has one `CredentialBinding` per node that takes a connection with this config: `{ node, type, label, name, status, reason?, message?, level?, connection?, missing? }`, `status` `bound` (found, active, allows the node's values), `unbound`, `insufficient` (`not_allowed`, `connection_mismatch`) or `unchecked` (`no_keyring`), with the `reason` and sentence of a refused start (§Error Handling). With `app`, the pipe is the publisher's: the result holds only `errors` and `warnings`, no `credentials`, and each credential error names only its component (`<component>: its credentials declaration is not valid for this caller`). Validation writes nothing, needs no project id, checks the single-component form the same way, and never reports consent.

`pipeline` also accepts the single-component form `{ version, component }` — the shape a node editor sends when it validates one component on save. That payload is passed through unwrapped so the engine's single-component validator runs. It checks the component's provider but skips the control and lane checks, which need the whole pipeline.

```typescript
const result = await client.validate({ pipeline });
if (result.errors.length > 0) {
	console.error('Pipeline invalid:', result.errors);
} else {
	const { token } = await client.use({ pipeline });
}
```

A whole pipeline without its format marker (`"schema": 2` at its root: a number with an integer value of at least 2, so `2.0` is the same marker; a fraction, a number below 2, a boolean, a string and `null` do not count) is refused: the call fails with `This pipeline was saved without its format marker: add "schema": 2 to the pipeline`. Nothing converts a pipeline saved in the old node-config format any more; the single-component form carries no marker.

### `getServices()` / `getService(service)`

`getServices(): Promise<ServicesResponse>` returns the server's service catalog: every entry is a summary (title, classType, lanes, capabilities bitmask, ...) **without** its configuration schema, plus a deduplicated `icons` table (icon id → raw SVG) that each summary's `icon` id points into. A summary also carries `credentials` (`ServiceCredentials`, `{ type, label?, scopes?, when? }`) on a node that takes a connection of that type: `scopes` names the node's settings a connection may narrow, and `when` (`{ authType: ['connection'] }`) the config under which the node takes one at all. So the list alone answers which nodes need a connection, and of which type. `secrets` (`ServiceSecretField[]`, `{ path, title, required }`) names a setting of a node's own config marked secret, on a node that declares one (a node RocketRide ships declares none: its secrets are its connection's). A property of a full definition may carry `deprecated: true` (`ServiceProperty.deprecated`): it still works where it is used, but is never offered and never a default. A node's full definition is requested singly: `getService(service: string): Promise<ServiceDefinition>` returns one service's FULL definition by name (e.g. `'rocketride.ocr'`, `'rocketride.chat'`): the summary fields plus the dynamic configuration sections (schema + UI schema per section). An unknown service name is an error, not an `undefined` result.

```typescript
const { services, icons } = await client.getServices();
console.log(Object.keys(services)); // available provider names
const ocr = await client.getService('rocketride.ocr');
```

---

## 4. Sending Data

### `send(token, data, objinfo?, mimetype?, onSSE?, team?, params?): Promise<PIPELINE_RESULT | undefined>`

Send data directly to a pipeline in one shot (internally: open pipe → write → close). A string payload is sent as `text/plain` and binary as `application/octet-stream` unless `mimetype` says otherwise. `token` is the control id, or an address (`[<root>/]developerId.pipelineId[.source]`, a root such as `@Production/` naming one rung) that the open resolves the way `submit()` resolves a name, rung by rung (your run on a rung, else that rung's publication started); the pipe's later frames name the control id the open answered with. The positional `team` slot is retired and stays only until 2.0: pass `undefined` (any value throws); a rooted address names the rung.

```typescript
send(token: string, data: string | Uint8Array, objinfo?: Record<string, unknown>, mimetype?: string, onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>)
```

**Important:** use this with pipelines whose source component is `webhook` or `dropper`. For chat/Q&A systems, use `chat()` with a `chat` source component instead.

### `sendFiles(files, token, maxConcurrent?): Promise<UPLOAD_RESULT[]>`

Upload multiple files with bounded parallelism. `maxConcurrent` defaults to **5** and must be a positive integer. Results come back in input order; a single file's failure never kills the batch (it becomes an `action: 'error'` entry). Each file entry is `{ file: File; objinfo?: Record<string, unknown>; mimetype?: string }` — `objinfo.filepath` lets Node stat the real size, and `mimetype` falls back to `file.type`, then `application/octet-stream`.

**Progress events** are emitted through the event system as `apaevt_status_upload` events (actions: `open`, `write`, `close`, then `complete`/`error`), not through a callback parameter — subscribe with the `onEvent` constructor callback.

```typescript
const client = new RocketRideClient({
	auth: 'your-api-key',
	onEvent: async (event) => {
		if (event.event === 'apaevt_status_upload') {
			const body = event.body;
			console.log(`${body.filepath}: ${body.action} - ${body.bytes_sent}/${body.file_size} bytes`);
		}
	},
});
await client.connect();

const results = await client.sendFiles(
	[{ file: fileObject1 }, { file: fileObject2, mimetype: 'application/json' }, { file: fileObject3, objinfo: { custom: 'metadata' } }],
	'task-token',
	10 // at most 10 files in flight at once (default 5)
);
```

### `pipe(token, objinfo?, mimeType?, provider?, onSSE?, team?, params?, pipelineTraceLevel?): Promise<DataPipe>`

Create a streaming data pipe for sending large datasets. `mimeType` defaults to `application/octet-stream`. `token` takes a control id or an address (bare or rooted), as for `send()`; the positional `team` slot is retired (pass `undefined`). `pipelineTraceLevel` (`PipelineTraceLevel`: `'none' | 'metadata' | 'summary' | 'full'`) is the trace level of the pipe's transaction: it rides the open and the engine binds the pipe at it, so its FLOW events follow it even on an engine shared by every caller of a published pipeline; omitted, the control's own level applies (`none` on a published pipeline).

### DataPipe

A stream-like interface over one server-side data pipe.

- `open(): Promise<DataPipe>` — open the pipe; must be called before `write()`. Throws `PipeException` when the server rejects the open (wrong token, terminated task, source not `chat`/`webhook`/`dropper`, or MIME type not matching a source lane)
- `write(buffer: Uint8Array): Promise<void>` — write one chunk; call repeatedly to stream large datasets
- `writeStreamed(buffer: Uint8Array): Promise<void>` — write one buffer as a stream of frames (`rrext_write_stream` events, an acknowledged `write` per window of 32, the last frame a `write` with `streamEnd`). One call is one write to the pipeline. Only for a server that names `stream` in `serverFeatures`; `send()` checks that and uses it by itself for a payload it streams through a pipe. One write of a pipe runs at a time, so overlapping calls never mix their frames. A `close()` on a streamed write the server did not take whole fails and finishes no object. After a stream fails the SDK also asks the server to cancel the pipe's request, as a best effort: a refusal is ignored
- `close(): Promise<PIPELINE_RESULT | undefined>` — close the pipe and get the processing result; a closed pipe cannot be reopened. After an accepted `cancel()`, `close()` rejects with `PipeException` code `TASK_CANCELLED` instead of returning a result (the object counts as failed); it still releases the pipe
- `cancel(): Promise<void>` — cancel the request in flight. The pending `write()` (or `tool()`) rejects at the next node boundary with a `PipeException` whose `code` is `TASK_CANCELLED`. The pipe stays open: call `close()` afterwards to release it. After an accepted cancel, `close()` finishes nothing (what the pipe still held is dropped, and no node's close-time work completes the object) and rejects with a `PipeException` whose `code` is `TASK_CANCELLED`. A cancel is accepted until the engine's close pass begins: while `close()` frames the end of the object and while the nodes' flush pass runs (where a text body is worked on and the nodes finish their output), it still lands. A cancel sent once the close pass has begun is refused with a `PipeException` saying it is too late, because a node may already have committed the object, and `close()` then returns the object's result as usual. Work a node finished before the cancel landed is not undone. Cancellation is cooperative: a node in the middle of its step finishes it first, and a cancel that arrives while the last node runs lets that write complete. Neither the SDK nor the server adds a deadline of its own: this is how a caller stops a request
- `tool<T>(tool: string, nodeId?: string, input?: Record<string, unknown>): Promise<T>` — invoke a `@tool_function` on a pipeline node **through this open pipe**, reusing its pipeline instance (no pool borrow). An empty `nodeId` broadcasts to all tool-lane nodes; the first owner of the tool handles it
- Properties: `isOpened: boolean` (true between a successful `open()` and `close()`), `pipeId: number | undefined` (the server-assigned SLOT, reused across bindings), `traceId: string | undefined` (the request tree the pipe started, `nodeId.engineId.n`; never reused, opaque; what every event of the request carries)

```typescript
const pipe = await client.pipe('task-token', { name: 'data.json' }, 'application/json');
await pipe.open();
await pipe.write(new TextEncoder().encode('{"message": "Hello World"}'));
const result = await pipe.close();
```

### `tool(options): Promise<T>` (client-level)

Invoke a `@tool_function` on a pipeline node without an open pipe — the server borrows a pipeline instance from the pool, dispatches the call, and returns the result directly (no Question/Answer/SSE overhead).

```typescript
const rows = await client.tool({
	token,
	tool: 'search',
	nodeId: '',        // '' broadcasts; first node owning the tool handles it
	input: { q: 'invoices 2026' },
	timeout: 30000,    // optional per-request timeout in ms
});
```

### Streaming callback (`onSSE`)

`pipe()`, `send()`, and `chat()` accept a trailing `onSSE` callback that fires for each server-sent event (e.g. token-by-token AI output) while the request is in flight. It is the last positional parameter on `pipe()` and `send()`, and a field on the `chat()` options object; the signature is the same in every case:

```typescript
onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>
```

```typescript
const response = await client.chat({
	token,
	question,
	// `type` is the SSE event name; `data` is the event payload.
	onSSE: async (type, data) => console.log('sse', type, data),
});
```

---

## 5. Chat & Question

### `chat(options): Promise<PIPELINE_RESULT>`

Ask a question to RocketRide's AI and get an intelligent response.

```typescript
chat(options: { token: string; question: Question; onSSE?: (type: string, data: Record<string, unknown>) => Promise<void> })
```

One options object, never positional arguments: `token` is the control id a `use()`/`submit()` result returns as `token`, or the pipeline's address; `question` is a `Question`, never a plain string. The answers are under `answers` by default (a response node's `laneName` can rename the key; `result_types` maps each key to its lane type): a list with one entry per answer (a string, or parsed JSON for an `expectJson` question). A node failure found when the object closes adds an `error` key; a node that raises while the question is written, or a request the server refuses, rejects the call with `PipeException`. Check `error` on the result and catch `PipeException` around the call.

**Important:** use this with pipelines that have `chat` as the source component — for ALL conversational interfaces (web, console, API, mobile). For document processing/uploads, use `send()`/`sendFiles()` with a `webhook` source instead.

```typescript
import { Question } from 'rocketride';

const question = new Question();
question.addQuestion('What are the key findings?');
const response = await client.chat({ token: 'chat-token', question });
```

### Question

Question builder for AI chat operations.

**Constructor:**

```typescript
new Question(options?: {
	type?: QuestionType;    // QUESTION (default) | SEMANTIC | KEYWORD | GET | PROMPT
	filter?: DocFilter;     // document search/pagination controls
	expectJson?: boolean;   // request a strictly-JSON answer (default false)
	role?: string;          // optional role/system preamble
})
```

Document filtering is configured via the constructor, not a method: `new Question({ filter: { limit: 50 } })`.

> The `add*` builder methods mutate the `Question` in place and return `void`: they do **not** support chaining (e.g. `q.addQuestion(...).addContext(...)` will not compile).

- `addQuestion(question: string): void` — add the main question text (call multiple times for multi-question prompts)
- `addInstruction(title: string, instruction: string): void` — add a titled instruction to guide the response
- `addExample(given: string, result: string | object | unknown[]): void` — an example of the desired response format (objects are JSON-stringified)
- `addContext(context: string | object | string[] | object[]): void` — contextual information (single values or arrays)
- `addHistory(item: QuestionHistory): void` — one conversation-history message: `{ role: 'user' | 'assistant' | 'system'; content: string }`
- `addGoal(goal: string): void` — a high-level goal for the AI to work towards
- `addDocuments(documents: Doc | Doc[]): void` — documents for the question context. A `Doc` carries `page_content`, optional `score`, `tokens`, `metadata`, etc.
- `toDict()` / `Question.fromDict(data)` — serialize / deserialize

### Common Patterns

Start the chat pipeline once, globally — `client.use()` is time-consuming, so start/ask/stop per question is an anti-pattern.

#### Basic Questions

```typescript
import { RocketRideClient, Question } from 'rocketride';

const client = new RocketRideClient(); // configuration from the environment
await client.connect();
const { token } = await client.use({ filepath: 'chat_pipeline.pipe' });

async function myChat(myQuestion: string): Promise<string> {
	const question = new Question();
	question.addQuestion(myQuestion);
	const response = await client.chat({ token, question });
	// `answers` is a dynamic field — present only when the pipeline's
	// result_types maps it. Treat it as optional.
	return response.answers?.[0] ?? 'No answer received';
}

console.log(await myChat('What are the main themes in these documents?'));
```

#### Structured JSON Responses

```typescript
const question = new Question({ expectJson: true });
question.addQuestion('Extract email addresses and phone numbers');
question.addExample('Find contacts', { emails: ['john@company.com'], phones: ['555-1234'] });
question.addContext(sourceDocument);
const response = await client.chat({ token, question });
// For expectJson=true the answer is already parsed as an object
const extracted = response.answers?.[0] ?? {};
```

---

## 6. Cloud File Store

Every authenticated account has a private server-side file store. All paths are **relative** (no leading slash), must not contain `..` segments, and must avoid the metacharacters `* ? < > | "` and control characters — the client validates before any wire traffic.

### Handle-Based Operations

- `fsOpen(path: string, mode?: 'r' | 'w'): Promise<{ handle: string; size?: number }>` — open a handle for reading (default) or writing; read mode also returns the file `size`
- `fsRead(handle: string, offset?: number, length?: number): Promise<Uint8Array>` — read from an open read handle; `length` defaults to 4 MB, an empty result indicates EOF
- `fsWrite(handle: string, data: Uint8Array): Promise<number>` — write bytes; returns bytes written
- `fsClose(handle: string, mode: 'r' | 'w'): Promise<void>` — close a handle (`mode` must match `fsOpen`)

### Whole-File & Directory Operations

- `fsDelete(path: string, options?: { ifVersion?: string }): Promise<void>` — delete a file; with `ifVersion`, only while the file is at that version (else `STORE_VERSION_MISMATCH`: this request deleted nothing; a file that is gone is a mismatch too). On S3 the version is checked and then the file deleted, not in one atomic step: a writer that replaces the file between the two can have its file deleted. An empty `ifVersion` or `null` is refused with an `Error` before anything is sent (`null` means "must be absent", a write's condition only)
- `fsListDir(path?: string): Promise<{ entries: Array<{ name: string; type: 'file' | 'dir'; size?: number; modified?: number }>; count: number }>` — list immediate children (default: account root)
- `fsMkdir(path: string): Promise<void>` — create a directory
- `fsRmdir(path: string, recursive?: boolean): Promise<void>` — remove a directory; `recursive: true` deletes contents (default false — non-empty directories fail)
- `fsStat(path: string): Promise<{ exists: boolean; type?: 'file' | 'dir'; size?: number; modified?: number }>` — metadata (`modified` is epoch seconds)
- `fsRename(oldPath: string, newPath: string): Promise<void>` — rename/move (copy + delete on object stores; directories move recursively)
- `fsGetUrl(path: string, expiresIn?: number, downloadName?: string): Promise<string>` — direct HTTP URL for a file (presigned/SAS on cloud backends, JWT-signed locally), valid `expiresIn` seconds (default 3600). Works directly as `src` on `<img>`, `<video>`, `<audio>`, `<iframe>`. Set `downloadName` to force a browser download with that filename (`Content-Disposition: attachment`) — the only reliable way to control the filename for cross-origin cloud URLs; omit for inline streaming
- `fsReadMany(paths: string[]): Promise<Array<{ path: string; ok: boolean; data?: Uint8Array; error?: string }>>` — batch-read many small files in one round trip (max **256 paths**; 32 MiB total). Missing/unreadable files are per-entry results (`ok: false`), never a call failure; results come back in request order

### Convenience Wrappers

These handle open/read-loop/close internally:

- `fsReadString(path: string): Promise<string>` — read a file as UTF-8 text
- `fsWriteString(path: string, text: string): Promise<void>` — write UTF-8 text
- `fsReadJson<T>(path: string): Promise<T>` — read and `JSON.parse`
- `fsWriteJson(path: string, obj: unknown, options?: { ifVersion?: string | null }): Promise<void>` — `JSON.stringify` (pretty-printed) and write; `ifVersion` as below
- `fsReadJsonVersioned<T>(path: string): Promise<{ value: T; version?: string | null }>` — read with the version of exactly what was read
- `fsWriteJsonVersioned(path: string, obj: unknown, options?: { ifVersion?: string | null }): Promise<string | null | undefined>` — write and return the new version

```typescript
await client.fsMkdir('reports');
await client.fsWriteJson('reports/summary.json', { total: 42 });
const summary = await client.fsReadJson<{ total: number }>('reports/summary.json');
const url = await client.fsGetUrl('reports/summary.json', 600);
```

**Write only if unchanged.** Read with `fsReadJsonVersioned`, then pass `ifVersion: version` to `fsWriteJson` / `fsWriteJsonVersioned` (or `fsDelete`): the server's storage refuses the write atomically when another writer changed the file in between, throwing `CommandException` with `code === 'STORE_VERSION_MISMATCH'` (the refused attempt wrote nothing; an earlier request whose answer was lost, or on S3 an earlier attempt of the same call, may already have stored the bytes and another writer may since have replaced them: read again and decide). On a filesystem store the check holds among the writers that take the store's lock, which the versioned calls do; an unconditional write from an older client is not ordered against it. `ifVersion: null` is only for creating a file that must not exist yet (it writes only while no file is there), and a write conditions on a version string only; leaving it out is the unconditional write. The version is an **opaque string** (ETag, modification time): compare it for equality only, never parse it. A server that predates versions answers none (`version` absent from the read, `undefined` from the write) and ignores `ifVersion`; a write returning `null` came from a server with versions that had none to tell, so read the version again before the next conditional write.

```typescript
const { value, version } = await client.fsReadJsonVersioned<{ total: number }>('reports/summary.json');
// Only a version string conditions the write: absent makes it unconditional, null asks for a create
if (typeof version !== 'string') throw new Error('no version to write against: read again, or stop');
try {
	await client.fsWriteJsonVersioned('reports/summary.json', { total: value.total + 1 }, { ifVersion: version });
} catch (err) {
	if (!(err instanceof CommandException) || err.code !== 'STORE_VERSION_MISMATCH') throw err;
	// changed by someone else since the read: the refused attempt wrote nothing
}
```

---

## 7. Templates & Run Logs

### Pipeline Templates

Templates are pipeline configurations stored in the account file store (under a reserved `.templates/` directory — you never touch the path yourself).

- `saveTemplate({ templateId, pipeline }): Promise<void>` — persist a pipeline as a named template (existing ID overwrites; no path separators in `templateId`)
- `getTemplate({ templateId }): Promise<Record<string, any>>` — retrieve a saved template (throws if missing)
- `deleteTemplate({ templateId }): Promise<void>` — delete a template
- `getAllTemplates(): Promise<Array<{ id; name; sources; totalComponents }>>` — list all templates with a summary each; corrupt entries are skipped, not fatal

### Saved Run Logs (Retired)

**Retired on RocketRide 4.0+:** `.logs/` is a system-owned tree (`SYSTEM_TREES`), so `rrext_store` rejects direct access for non-`sys.admin` callers with `.logs/ is system-owned (use its API)`. All four legacy methods below fail against 4.0+ servers. Use `client.log.*` (`rrext_log`) for server-recorded run logs, or store custom JSON documents with `fsWriteJson` / `fsReadJson` under a regular path outside `.logs/`.

- `saveLog({ projectId, source, contents }): Promise<string>` — retired; wrote `<source>-<startTime>.log` under `.logs/<projectId>/`
- `getLog({ projectId, name }): Promise<Record<string, any>>` — retired; read from `.logs/<projectId>/`
- `deleteLog({ projectId, name }): Promise<void>` — retired; deleted from `.logs/<projectId>/`
- `listLogs({ projectId, source? }): Promise<Array<{ name: string; modified?: number }>>` — retired; listed `.logs/<projectId>/`

### Run-Log Continuum (`client.log`)

A task's run log is ONE continuous event stream per identity; individual runs are chapters inside it. Streams are addressed by a `LogStreamRef` — never by token:

```typescript
interface LogStreamRef {
	projectId: string;
	source: string;
	teamId?: string;              // present = that team's DEPLOY continuum
	runKind?: 'dev' | 'deploy';   // teamless only: 'dev' (default) or your personal @me deploy stream
	owner?: string;               // the run's owner as a task row or a streams() entry carries it ('=user/<uid>',
	                              // '=team/<tid>', '=org/<oid>'), passed back unchanged; wins over teamId
	version?: number;             // a pinned run's version (its continuum is its own); omitted = published
}
```

```typescript
// The org's stream, as streams() lists it for an org admin, read back by its owner
const { streams } = await client.log.streams({ projectId: 'proj-123', source: 'webhook_1' });
const org = streams.find((s) => s.owner.startsWith('=org/'));
if (org) {
	await client.log.chapters({ projectId: 'proj-123', source: 'webhook_1', owner: org.owner });
	// a pinned run of version 12 there has a continuum of its own
	await client.log.chapters({ projectId: 'proj-123', source: 'webhook_1', owner: org.owner, version: 12 });
}
```

- `client.log.streams({ projectId, source }): Promise<LogStreamsResult>` — the continua of that source in each scope you may read (own `dev` for pipelines you sent, own `@me` deploy, each team deploy you can monitor, the org's for an org admin), each tagged with `teamId`, `teamName`, `runKind`, `ownerKind` and `owner` and carrying the chapters body. In each scope the published version's continuum comes first, then each pinned version's, ascending, with its `version` (pass it back on the stream reference to open that one).
- `client.log.chapters(stream): Promise<LogChaptersResult>` — the whole timeline in one small read: per-run chapters (`beginTime`, `beginSeq`, `endTime`, `outcome`), segment activity spans, the retained window, the retention horizon (`horizonSeq`), and `completed` (false while a run is writing)
- `client.log.read(stream, params?): Promise<LogReadResult>` — read a seq/time range of events, paged. Range forms: `fromSeq`/`toSeq`, `fromTime`/`toTime` (omit the upper bound for "to now"), or `fromTime` → `toSegment`. Optional `types` filters server-side (e.g. `['output']`); `maxEvents`/`maxBytes` bound the page. When the response carries `nextSeq`, pass it back as `cursor` to continue; `truncatedAtSeq` means the request reached below the retention horizon, and `corruptLines` counts lines of the segment that could not be decoded and were skipped
- `client.log.segment(stream, segment, params?): Promise<LogSegmentResult>` — one segment's raw JSONL bytes, chunked by byte offset (the bulk replay path). Every chunk ends on a line boundary, so each parses standalone; repeat with the returned `nextOffset` until `final`. The segment table (ids + time extents) comes from `chapters()`
- `client.log.delete(stream, options): Promise<LogDeleteResult>` — destructive: `{ beforeTime }` drops segments wholly older than the cutoff; `{ all: true }` removes sealed segments, clears the chapter list, and deletes the control file (when no live writer is active, the next fresh run may restart `logSeq` from `1`, while an engine kept idle from before the delete goes on above the old numbers; during a live run it deletes historical sealed segments while the active writer retains `lastSeq`, keeps writing its live log without a chapter entry, and recreates the control file so later runs continue above that sequence — terminate the live run before deletion to let `logSeq` restart from `1`)
- `client.log.openEventStream(stream): LogEventStream` — open a DVR session (below); dispose with `closeEventStream()`

### LogEventStream — the DVR Session

The replay/monitoring surface over one stream: you think in **positions**, chapters, traces, and console — storage (segments, keyframes, deltas) is invisible. `seek(pos)` positions the session; the `get*()` calls seed panels from state-at-position; `play(pos, speed, cb)` then delivers events strictly after the seed watermark, in order, paced by speed (`0` = as fast as possible, `1` = real time, `10` = 10×). Playing from a past position **auto-pins to live** on catching the wall clock — replay flows into live with no seam. The session registers its own `all`-types monitor on the stream's scope (refcounted server-side) and releases it on close.

```typescript
const stream = client.log.openEventStream({ projectId: 'proj-123', source: 'webhook_1' });

await stream.seek('live');                    // or an epoch-seconds number
const chapters = await stream.getChapters();  // runs: begin/end/outcome
const status = await stream.getStatus();      // full status snapshot at the position
const lines = await stream.getConsole(100);   // console scrollback at the position (bounded at mid-run seals)
const traces = await stream.getTraces(20);    // all in-flight + last 20 closed traces (n <= 50)

// One trace's complete event set. Identity = the BEGIN event's continuum seq
// (LogTraceSummary.beginSeq) — flow body ids are reused slots, not identities.
const detail = await stream.getTrace(traces.closed[0].beginSeq!);

// Replay from 10 minutes ago at 10x, then keep following live:
await stream.play(Date.now() / 1000 - 600, 10, ({ event }) => {
	console.log(event.event, event.body.logSeq);
});

stream.pause();                 // freeze the position (a later play resumes here)
console.log(stream.position()); // epoch seconds; rides the wall clock when live
stream.closeEventStream();      // dispose (stops playback, releases the monitor)
```

DVR session caveats:

- `seek(pos)` before the first surviving segment span (after deletion or retention eviction) succeeds without error or a truncation marker: seeded reads return empty state (`null` status, `[]` console, empty `open`/`closed` traces) when no segments survive or when the first surviving segment starts a run, or that segment's opening keyframe state if it is a mid-run continuation.
- `getConsole(n)` across a mid-run segment seal (16 MB or 24-hour backstop) seeds from the segment's keyframe scrollback, which holds at most the trailing 2,000 lines, truncates lines to 400 characters without a marker, and normalizes line endings via Python's `splitlines()` (preserving blank lines as `''`). Use `client.log.read(stream, { types: ['output'] })` or `client.log.segment()` to avoid the keyframe scrollback limits across seals (individual output events remain subject to event-level recording truncation caps).

**The one call: `show(pos, speed, cb)`.** "Show this time, and play forward": it does `seek`, the status seed and `play` for you. `cb` receives exactly one `{ snapshot: { position, status } }` first (the state at `pos`), then `{ event }` items in order, rolling into live. Use it for any view that follows a stream:

```typescript
await stream.show('live', 0, (item) => {       // or an epoch-seconds number
	if (item.snapshot) render(item.snapshot.status);   // once, first; status is null when nothing is logged there
	else append(item.event);                           // every later event, in order
});
```

- It works whether or not a log exists at `pos`: a stream that never logged, or a position before the first run, gives a `null` status and then the first run's events when one starts.
- Where `play()` pauses at the end of a finished recording, a shown stream goes live there, so the next run is delivered as it starts.
- A server that cannot be reached yet is retried every second; nothing is delivered before the snapshot.
- A read that fails after the snapshot (the connection dropped) is made again every second from the last event delivered; there is no second snapshot.
- **The last transport call wins.** `seek`, `show`, `play` (with or without a position), `pause` and `closeEventStream` each take the session's one generation when called; whatever an earlier call still has in flight (a position being read, a show before its snapshot, a pending retry) stops, so a late server answer never positions, snapshots or starts anything. `seek(pos)`, `show(pos)` and `play(pos)` stop the current delivery at once and keep what arrives for the delivery that follows; after a bare `seek` nothing is delivered until the next `play()`/`show()`. `play(undefined, speed, cb)` keeps the position and restarts delivery with the new callback, so after a `pause()` it resumes a shown stream.
- **Events arrive in order, once each.** A live event is handed to the callback as it lands only when delivery has caught up with the recording. While the session is still reading (a position, the history, a read being made again after a failure), a live event waits and is delivered in its turn, after everything recorded before it.
- **The log is the record; the connection is a faster copy of part of it.** Once live, an event is handed over as it lands only when it is the very next one. When the connection skipped something (it dropped for a while; the server only records the run-begin, run-end and restart markers and never sends them), the session reads the log first and delivers what was missed, then the arrival. A connection that comes back does the same without waiting for an event to reveal the gap, so the end of a run that finished while you were disconnected still arrives. When gaps keep coming, the session starts at most four such catch-ups a second (each reads the end of the log and, when it has to, the catalog) and holds the arrivals meanwhile; nothing is lost. A run's end is followed by one more read of the log about a second later, so the run-end marker (recorded after the last event sent) arrives on a live stream too.
- **A callback that throws does not stop the stream.** The item counts as delivered, the failure is reported through the client's debug output (`onDebugMessage`), and delivery continues with the next event. The same holds for a callback that returns a promise that rejects.
- The session takes its own stream's live events from the client, so you route nothing in. `ingestLive(event)` is only for a host whose transport cannot hand the session the client's events; duplicates are dropped, and so is an event whose stamps (project, source, run kind, audience, version) say it belongs to another stream. `closeEventStream()` may be called more than once.

---

## 8. Events & Monitoring

### Receiving Events

All server events arrive through the `onEvent` constructor callback as `DAPMessage` objects (`{ type: 'event', event: string, body: {...}, seq }`).

`apaevt_task` (the `task` event class; its body is the `TaskEvent` union) carries a `running` snapshot when you subscribe, then a `begin` when a control's run begins and an `end` when it ends, each with `name`, `projectId`, `source` and `controlId`, the control it is about (`controlId` is optional in the `TaskEvent` union: a server that predates it sends none). A `restart` says a restart put a new spec on a control that runs on, on the engine it was running on: its run goes on, so a list of running pipelines keeps its entry; a restart that moves the control to another engine sends an `end` instead, and a restart of a control whose run already ended sends nothing. An `end` carries `reason?: string` when the run ended for one: `'restart'` when a restart moved the control off its engine (no run of it is live until its next request, which sends `begin`) or let an engine go, otherwise the stop's reason, such as `'user'` or `'ttl'` (a control terminated, expired or unpublished while its engine goes on serving other controls gets its own `end` with that reason). Key a list of running pipelines by `controlId`, since several controls of one `projectId` + `source` can run at once: add the entry on `begin` and drop the one whose `controlId` an `end` names, whatever its reason. The `running` snapshot lists each active task by `id` (the control's address) with `projectId`, `source` and `controlId`, so a list seeded from it keeps up with later events; a server that predates the row's `controlId` sends none, and then the way to bring the list up to date is to remove the `task` monitor and add it again, which sends a new snapshot.

### Monitor Subscriptions — THE Event API

`addMonitor`/`removeMonitor` manage **reference-counted** subscriptions per monitor key. On reconnect the client automatically replays all active monitors, so subscriptions survive connection drops.

**MonitorKey semantics:**

```typescript
type MonitorKey =
	| { token: string }                                                                    // a specific running task
	| { teamId?: string; projectId: string; source: string; pipeId?: number; runKind?: 'dev' | 'deploy'; version?: number };
```

- `{ token }` — one running task by its session token
- `{ projectId, source }` — **your own run of a pipeline you sent** for the project/source (runKind `'dev'`; works before the task starts; the server binds your identity)
- `{ teamId, projectId, source }` — the **team's DEPLOYED run** (`teamId` present always addresses the team's deploy continuum; `runKind` is ignored there)
- `{ runKind: 'deploy', projectId, source }` — your **personal (@me) deploy run**: deploy-kind but user-owned, the one case teamId-presence cannot express
- `pipeId` scopes the subscription to a single pipe within the task
- `version` — a pinned run's version; a pinned run publishes under a key of its own. Omit it for the run of the rung's published version, which publishes under the key with no version: a key that names the published version's number gets none of that run's events
- Unknown properties on `key` (such as snake_case `team_id` instead of `teamId`, or extra fields on a `{ token }` key) reject locally with an `Error`, and unknown `rrext_monitor` arguments are refused by the server.

**Event-type vocabulary:** the `types` array takes `EVENT_TYPE` names, matched **case-insensitively** — `'task'`, `'summary'`, `'flow'`, `'output'`, `'sse'`, `'detail'`, `'debugger'`, `'dashboard'`, `'billing'`, `'deploy'`, `'all'` (and `'none'` to clear). These are event *categories*, not raw event names — `'summary'` delivers `apaevt_status_*` summaries, `'flow'` delivers `apaevt_flow`, etc.

#### `addMonitor(key: MonitorKey, types: string[]): Promise<void>`

Add a subscription. If the key already exists, the new types are merged via reference counting and the merged set is sent to the server. On server failure the local counts roll back and the error propagates. Passing a bare string instead of an array throws `TypeError`, and unknown event names are refused by the server with `TASK_INVALID_ARGUMENT`.

```typescript
await client.addMonitor({ token }, ['summary', 'flow']);
await client.addMonitor({ projectId: 'proj-123', source: 'webhook_1' }, ['summary']); // before the task runs
await client.addMonitor({ teamId: 'team-prod', projectId: 'proj-123', source: 'webhook_1' }, ['all']); // team deploy run
```

#### `removeMonitor(key: MonitorKey, types: string[]): Promise<void>`

Decrement the reference counts for the given types; a type is only unsubscribed on the server once its count reaches zero. The `key` must match the one passed to `addMonitor()`.

#### `clearAllMonitors(): Promise<void>`

Remove every monitor subscription this client holds (best-effort per key) and clear the local ref-count map. Useful when a UI module unmounts.

#### `identify(clientName: string): Promise<void>`

Update this connection's display name on the server so dashboards show a descriptive name instead of the generic one sent at auth time.

#### `setEvents(token, eventTypes, pipeId?)` — deprecated

> **Deprecated.** `setEvents` sets an absolute (non-refcounted) subscription for one task and is superseded by `addMonitor`/`removeMonitor`, which merge correctly across multiple consumers and replay on reconnect. Do not use it in new code.

### Monitoring Pattern

```typescript
const client = new RocketRideClient({
	auth: 'your-api-key',
	onEvent: async (event) => {
		if (event.event === 'apaevt_status_update') console.log('Status:', event.body.status);
		if (event.event === 'apaevt_flow') console.log('Flow:', event.body.op, event.body.pipes);
	},
});
await client.connect();
const result = await client.use({ filepath: 'pipeline.pipe' });
await client.addMonitor({ token: result.token }, ['summary', 'flow']);
```

For simple completion waits, polling `getTaskStatus(token)` until `status.completed` is also fine (section 3).

---

## 9. Deploy & Schedules (`client.deploy`)

Teams-as-environments deployments. **Deploy** copies an immutable, sha256-locked version onto the org registry (the one rail door, every kind); **pointing/publishing** binds a team or audience to a version — promotion and rollback are the same pointer move.

### `client.deploy.add(options): Promise<PublishResult>`

Deploy an object as the next immutable registry version. Returns `{ artifact, deployment? }` — `deployment` only when `deployTo` was given.

- `options.kind?: 'pipe' | 'app' | 'node'` — default `'pipe'`
- `options.pipeline?: PipelineConfig & { name: string }` — the pipeline definition (kind `'pipe'`; `name` is REQUIRED — it renders on every deploy surface forever)
- `options.data?: Uint8Array` — the source zip bytes (kind `'app'`; the server owns the build and never trusts client-produced binaries)
- `options.metadata?: Record<string, unknown>` — optional metadata (e.g. projectId provenance, `appRoot` for workspace-relative app zips)
- `options.comment?: string` — "what changed" note kept in the registry
- `options.deployTo?: string` — the target to deploy the new version to immediately (`'@me'`, `'@<team>'`, `'=team/<tid>'` or `'@public'`; a bare team id is refused) (one-step add+deploy; pipes only)

### `client.deploy.addPipe(pipePath: string, { comment?, deployTo? }): Promise<PublishResult>`

Pack one pipeline and deploy it as the next registry version (Node.js only; the call behind the DEPLOY card and `rocketride deploy add <pipe>`). The pipe rides as the artifact; the zip beside it carries the pipe at its root plus what the pipe's root `store` block names — the declared `readme` and `icon` (paths relative to the pipe file) and every file the README references (markdown images and links, HTML `<img src>`), laid out as they sit relative to the pipe. Every pipeline carries the block when it is deployed (a version stored by an earlier release can lack it): a pipe without one is packed with the default block added (its `readme` kept only when `README.md` sits beside the pipe; the file on disk is not rewritten). `icon` is optional. A declared or referenced file that is missing, or that resolves outside the pipe's directory, throws naming it before any call; a folder is not accepted. `deploy.add({ kind: 'pipe', pipeline })` stays the raw door for a pipeline dict. Pipe bundles are capped at 2,000 files (`MAX_PIPE_BUNDLE_FILES`) and 100 MiB unpacked (`MAX_PIPE_BUNDLE_BYTES`), exported from `rocketride/app-pack` beside `packPipe` and `scaffoldPipe`. The block's keys and the pack rules: ROCKETRIDE_PIPELINES.md, "The `store` block"; the pure rules (`STORE_KEYS`, `validateStoreBlock`, `scanReadmeReferences`, `pipeStoreFiles`, `defaultStoreBlock`) are exported from `rocketride` for browser hosts, the packer (`packPipe`, `scaffoldPipe`, `MAX_PIPE_BUNDLE_FILES`, `MAX_PIPE_BUNDLE_BYTES`) from `rocketride/app-pack`.

```typescript
await client.deploy.addPipe('./pipelines/docBrain/docBrain.pipe', { comment: 'v2: faster OCR' });
```

### `client.deploy.createPipe(pipeId: string, { workspaceRoot?, name?, dir? }): Promise<CreatedPipe>`

Scaffold a new pipeline — the programmatic twin of `rocketride pipe new` (Node.js only). Writes `<dir>/<pipeId>/<pipeId>.pipe` (`dir` defaults to `pipelines`) carrying `components: []`, `project_id`, `name`, `description: ''` and the default `store` block, plus a `README.md` stub and an empty `assets/` directory; the block names no icon and no icon file is written. `pipeId` is one dot-free segment of letters, digits, `_` or `-`; the deploying organization attaches its developer id. Scaffolding only — `addPipe` deploys it. Returns `{ folder, pipePath, files }` (workspace-relative POSIX paths); throws on an invalid id, a `dir` outside the workspace, or an existing output file (the pipe and the README are never replaced).

```typescript
const created = await client.deploy.createPipe('ingest', { name: 'Document ingest' });
await client.deploy.addPipe(created.pipePath);
```

### `client.deploy.deploy(projectId: string, version: number, teamId: string): Promise<Deployment>`

Point an audience at a published version. Promotion (Staging → Production) and rollback (v3 → v2) are both this call. The audience is always explicit: `'@<team>'` (a team by name) or `'=team/<tid>'` (a row's `teamId` passed back; either requires `task.control` on it; a bare team id is refused), `'@me'` (your own space), or `'@public'` (the store: your organization needs a developer id, and on a server that reviews only an approved `'ready'` version is accepted; a server without a reviewer takes any version that did not fail). No audience takes a seeded pipe or node version whose files were not all stored (its build `seeding` or `failed`): `Version N of X is not complete`. A pointer on `'@me'` or `'@public'` is stamped with your development team, which its schedules and run-now bill; every caller of a public pipe pays for their own calls. Rejects, with nothing changed, when the version's stored artifact is missing, changed or could not be read, or another request moved the audience's deployment to another version, or removed it, between the looks before and after the read. A change after the last look, just before the registry writes the pointer, is overwritten.

**What a version uses.** When a version is added (`add`, `addPipe`, `addApp`), the server records in its metadata, under `uses`, one `ConnectionUse` per node that takes a connection: `{ node, title, provider, type, label, name, settings, platformNode, pipe? }` (`name` is the connection name the node gives; `settings` the node's stored values of the settings a connection narrows; `platformNode` whether the node is one of RocketRide's own; `pipe` the file's path in an app's bundle). The caller cannot set it. A version whose pipeline has a node that takes a connection and names none is refused: `Node "<id>" takes a <Label> connection and names none: set the name of the connection it runs on` (an app's: prefixed with the pipe's path). `Deployment.uses` (`list`, `get`, `deploy`) and `DeployArtifact.uses` (`versions`) carry the record; absent means not recorded, never "uses nothing". Publishing answers `unavailable` (`Deployment.unavailable` from `deploy`, `PublishResult.unavailable` from `add` with `deployTo`): the uses whose type and name no active connection provides at the audience's levels (a team: the team and the workspace; the workspace or `@public`: the workspace; `@me`: your own three levels). Each entry carries `reason`: `no_connection_name`, `name_not_found`, `connection_disabled` or `sign_in_needed`; on a server that keeps consents, a use that is provided but whose node is not a platform node is listed too, with `admin_consent_needed`, until the connection's owner allows that node for the pipeline. It warns; it never blocks.

```typescript
const pointed = await client.deploy.deploy('docBrain', 3, '@Sales');
for (const use of pointed.unavailable ?? []) {
	if (use.reason === 'admin_consent_needed') {
		console.log(`${use.node} waits for the owner of "${use.name}" to allow it`);
	} else {
		console.log(`${use.node} needs a ${use.label} connection called "${use.name}" for this team`);
	}
}
```

**Reads** (list envelopes are `{ rows, total, page, pageSize }`; `params` takes `page`, `pageSize`, `search`, `filters`, `sort`):

- `list(params?): Promise<DeployListEnvelope<Deployment>>` — deployments visible to the caller: their teams, their own space and the organization's store rows. Each row's `teamId` (also `audience`) is the audience the server composed (`=user/<uid>`, `=team/<tid>`, `@public`), with the reader's `rung` and the `handle` to show; pass `teamId` back unchanged and never parse it. `params.teamId` restricts to one audience: a row's `teamId`, `'@me'`, `'@public'` or `'@<team>'` by name
- `get(projectId, teamId): Promise<Deployment>` — one team's deployment, registry-joined (version, state, schedules, actors)
- `versions(projectId, params?): Promise<DeployListEnvelope<DeployArtifact>>` — the org-registry versions (the version strip), newest first. Each row carries `deletable`: whether `delete` would take it right now (no rung pins it, not in review, not building)
- `artifact(projectId, version): Promise<PipelineConfig>` — one immutable artifact's pipeline JSON, sha256-verified server-side on load; the source of truth for rendering a deployed version
- `history(projectId, params?): Promise<DeployListEnvelope<DeployHistoryEntry>>` — the immutable audit trail, newest first. Rows carry `seq` (stable identity); `params.teamId` restricts to one team's pointer changes (org-wide publish rows always ride along); `filters.at__gte`/`at__lte` take epoch seconds
- `failures(projectId, params?): Promise<DeployListEnvelope<DeployFailure>>` — why a deployment failed, newest first: its shared engine failed to start, stopped unexpectedly or exited with an error, or its schedule was refused. `params.version` restricts to one registry version. Each row is a history row (action `'engine_failed'`) with its record in `data` (`DeployFailureData`): `kind` (`'failed_to_start'`, `'stopped_unexpectedly'`, `'exited_with_error'` or `'schedule_refused'`), `sentence`, and when known `text`, `startedBy`, `audience`, `source` and `repeated` (how many more of the same version and kind were held back since the last row). `text` is the engine's own text of a failed start the publishing side started, or the server's own refusal of a scheduled run; `startedBy` stands in place of `text` on a failed start that a caller outside the publishing team started. A crash or an error exit carries neither. A version's rows are readable by an org admin. Any other caller needs `task.monitor` on at least one team, and then reads a version it published itself, or every version of a deployment that someone else pointed (a deploy or a rollback) at a team the caller monitors; a pointer the caller set does not count. With `version`, a caller who may not read it is answered as for a version that does not exist; without it, the rows are those of every version the caller may read. `history` shows the same rows without their `data`

**State & runs:**

- `run(projectId, sourceId, teamId): Promise<{ token?: string; version?: number }>` — start one deployed source NOW. Same trusted team dispatch the scheduler uses: the run executes as the team, carries no human identity, and who fired it lands in the audit history. The deployment must be enabled, and the source must not be a request source (a webhook, chat, dropper or tools source is refused: its callers start it). A scan that finishes cleanly before it is seen running (a small folder) has started and resolves the same way; a run that fails rejects with its failure. A manual run has no run window: it executes until the pipeline finishes or the returned `token` is terminated (the schedule's `ttl` applies to scheduled fires only), so a long-lived pipeline can keep running and billing until it finishes or is terminated; disabling the deployment refuses new runs but does not stop one already going
- `disable(projectId, teamId)` / `enable(projectId, teamId): Promise<Deployment>` — the kill switch: while disabled nothing new runs (schedules stop firing, manual runs are refused); a run already in progress is not stopped, terminate it by token
- `remove(projectId, teamId): Promise<Deployment>` — soft-remove one team's deployment: listings hide it, audit history and registry artifacts survive, re-deploying any version revives it
- `delete(projectId, version): Promise<DeployDeleteResult>` — delete ONE deployed version from the server (apps and pipes alike, the same door). Allowed only while nothing points at it: refused by name when any rung pins it (unpublish first), when it is in review (withdraw first), or while its build is queued/running. ALL of the version's server storage goes (registry JSON, content dir, registry entry); the history keeps the deploy line and gains a `delete` line (who, when), and the version number is never reused. Needs `task.control` on one of your teams (the deploy gate). Returns `{ projectId, version, kind, sha256, deleted, orgId }`

**Schedules:**

- `setSchedule(projectId, sourceId, schedule, teamId, options?): Promise<Deployment>` — set (or clear) one source's schedule on any publication of the pipe: a team, `'@me'` or `'@public'`; a scheduled run is billed to the team stamped on the pointer when it was published. `schedule` is a 5-field cron expression (`null` or `'manual'` clears it); `options.ttl` is the run window in seconds (omitted = each run executes until the pipeline finishes). Editing cron/ttl preserves the paused flag — `pauseSchedule`/`resumeSchedule` own it. A request source is refused (its callers start it), and a listener's schedule needs `options.ttl`
- `setSourceConfig(projectId, sourceId, teamId, options?): Promise<Deployment>` — per-source settings riding every deploy run: `options.traceLevel?: 'none' | 'metadata' | 'summary' | 'full' | null` (null/omitted = deploy default, full) and `options.debugOut?: boolean`. Editing the schedule never touches them
- `pauseSchedule(projectId, sourceId, teamId)` / `resumeSchedule(...)` — pause ONE source's schedule (cron/ttl stay configured, it just stops firing) / resume it
- `preview(schedule, count?): Promise<SchedulePreview>` — validate a cron expression and get its next occurrences (`{ valid, error?, next? }`). THE cron evaluator: render "next run" lines from it rather than parsing cron client-side, so previews never disagree with what the scheduler fires

**Write crons in the shapes the schedule editor understands.** The platform's
schedule UI offers named schedule types — On demand, Repeating interval, Daily,
Weekly, Advanced cron — and it maps a stored cron back into the friendly picker
only when the expression matches one of these exact shapes:

| Requirement | Cron to write |
|---|---|
| every N minutes | `*/N * * * *` |
| every N hours | `0 */N * * *` |
| daily at HH:MM | `M H * * *` |
| chosen weekdays at HH:MM | `M H * * 1,3,5` — a **comma list** of days, `0`=Sunday…`6`=Saturday |

Any other expression — day *ranges* like `1-5`, day-of-month or month fields,
steps outside the interval shapes — is valid cron and fires correctly, but the
UI can only show it as raw "Advanced cron", which users find confusing. Prefer
the shapes above whenever they express the requirement: for weekdays at 09:00
write `0 9 * * 1,2,3,4,5`, **not** `0 9 * * 1-5`.

### Worked Example: a Run Window (Mon/Wed/Fri, 08:00–15:00)

Cron can only express **when a run starts** — there is no cron syntax for "run from 08:00 until 15:00". The window is the schedule's `ttl`: the run starts on the cron tick and the ttl bounds how long it may live.

```typescript
// Prerequisite: the pipe is deployed to the team
const { artifact } = await client.deploy.add({ pipeline: { ...pipeline, name: 'Nightly ingest' }, comment: 'v2' });
if (artifact?.version === undefined) throw new Error('add() returned no artifact version');
await client.deploy.deploy('proj-123', artifact.version, '@Production');

// Mon/Wed/Fri at 08:00 → cron '0 8 * * 1,3,5'
// Stop by 15:00 → ttl = 7 hours = 7 * 3600 = 25200 seconds
// The scheduled source is a scan source (here 'files_1'): a webhook takes no schedule
await client.deploy.setSchedule('proj-123', 'files_1', '0 8 * * 1,3,5', '@Production', { ttl: 25200 });

// Sanity-check what the scheduler will fire:
const preview = await client.deploy.preview('0 8 * * 1,3,5', 3);
console.log(preview.valid, preview.next); // next three occurrences (epoch seconds)

// Pause over a holiday week without losing the cron/ttl, then resume:
await client.deploy.pauseSchedule('proj-123', 'files_1', '@Production');
await client.deploy.resumeSchedule('proj-123', 'files_1', '@Production');
```

Without the `ttl` the run would start at 08:00 and simply run until the pipeline finishes — the cron alone cannot express the 15:00 boundary.

Only a source that drives itself takes a schedule or a run-now. A request source (`webhook`, `chat`, `dropper`, `tools`) is started by its callers, so `setSchedule`, `resumeSchedule` and `deploy.run` refuse it with `"<name>" is a request source: its callers start it, so it takes no schedule or run-now` (clearing or pausing a stored schedule is still allowed). A listener (`telegram`, `discord`) never ends by itself, so its schedule needs a `ttl` (without one it is refused with `"<name>" is a listener source: it runs until its run window closes, so its schedule needs a run window`); its run-now runs until terminated. A scan source (`filesys`, object stores, …) and a source that declares no kind take both. A component that is not a source (a parser, a response node) takes neither, and is refused with `"<name>" is not a source: only a source takes a schedule or a run-now`. A scheduled fire or run-now of a scan that completes cleanly before it is seen running counts as a run that started, not a failure.

---

## 10. Apps — Publish Automation

The automation layer under the App Builder UI: the same scaffold, version rail, review flow, and audience bindings, scriptable. `createApp`, `addApp`, and `verifyApp` read and pack local files, so they run only in Node.js (a local checkout, a script, or CI); where your host provides its own scaffold and deploy tools, use those instead. Scaffold a new app with `client.deploy.createApp(slug, { template, displayName, ... })` (Node.js) — the wizard's exact templates, written under `./apps/<slug>-ui`, platform packages vendored from this client's own server, workspace install included. The files carry the slug alone, exactly as the wizard and `rocketride app create` write them: the organization that deploys the app attaches its developer id. The `developerId` option of SDK 1.x is still accepted, deprecated and ignored. Deploy an app version with `client.deploy.addApp(appFolder, { comment, onProgress? })` (Node.js) — it packs the source exactly as the App Builder does (workspace-rooted layout, `appManifest.include` honored, gitignore + baseline filtering, the 50MB zipped / 100MB uncompressed caps) and ships it through the registry rail, narrating each step through `onProgress` when given; `client.deploy.add({ kind: 'app', data })` (section 9) remains the raw door when you packed the zip yourself. Pre-check everything first with `client.deploy.verifyApp(appFolder)` — a purely local dry run (no server call) returning `{ ok, checks: [{ id, ok, note }], fileCount, uncompressedBytes }` covering the manifest shape, id grammar, the listing fields' types and `mode`, declared assets, include entries, pipe format markers, and the pack against the server's file and size caps. In CI the same ship is two commands: `rocketride app verify ./apps/reports-ui && rocketride app deploy ./apps/reports-ui --comment 'v1.4'` — both read the `ROCKETRIDE_DEPLOY_*` pair, and deploy refuses to run without a configured deployment target. The methods below manage the deployed versions. For building apps themselves, see ROCKETRIDE_APPS.md.

**Manifest check at deploy and publish.** The `appManifest` fields every caller's app entry carries (`name`, `description`, `icon`, `readme`, `categories`, `shells`, `mode`, `requiredPermissions`, `authenticated`, `public`, and `configuration`, read from `contributes.configuration` when the manifest has a `contributes` block) are held to their declared types, strictly: a list of strings is a JSON list of strings, a flag is `true` or `false`, and `mode` is `free`, `paywall` or `subscription`. A field set to `null` counts as left out. `deploy.addApp` / `deploy.add({ kind: 'app' })` is refused with `package.json appManifest cannot be deployed: appManifest.<field>: <why>; ...`, and `publishApp` of a version deployed before the check with `Version <n> of <appId> cannot be published: ...`, each naming every field that does not fit. A malformed entry already stored is left out of the sign-in of the users it reaches, with a server warning naming the app, instead of failing their sign-in: publish a corrected version.

- `listDeployments(appId): Promise<Array<{ registryVersion, appVersion, sha256, publishedAt, author, message, state, buildStatus, buildPhase, buildEndedAt?, rungs, uses? }>>` — the app's version rail, newest first. The developer org sees its FULL rail (published or not); other callers see only versions serving on rows visible to them. `buildStatus: 'ok'` means servable bytes exist; `buildPhase` is the build phase the version reached and `buildEndedAt` when its build finished (epoch seconds; `null` until it does); `rungs` names the audiences serving each version; `uses` is what the version uses (`ConnectionUse[]`, one per node that takes a connection in each of the app's pipes, with `pipe`)
- `submitApp(appId, registryVersion): Promise<{ artifact }>` — submit a deployed version for store review: flips the deployment's state `'private'` → `'submit'` (it enters the review queue). Developer-org gated
- `withdrawApp(appId, registryVersion): Promise<{ artifact }>` — the developer's own cancel: flips `'submit'` → `'private'` (leaves the review queue, back to draft; history records `'withdrawn'`). Only a version in `'submit'` withdraws
- `replyApp(appId, message, registryVersion?): Promise<{ replied: boolean; appId: string }>` — append a developer message to the app's review thread. It rides the app's deployment history as a `'reply'` row (side `'developer'`), the same stream `client.deploy.history()` reads
- `buildLog(appId, registryVersion): Promise<{ appId; version; log }>` — one version's durable server build log, the full phase-by-phase output. Long logs serve their tail; `''` means no log exists. Developer-org gated
- `publishApp(appId, registryVersion, target): Promise<{ publish, uses?, unavailable? }>` — bind a deployment to an audience. `unavailable` lists the uses no active connection provides at the target's levels, and the uses waiting for an owner's consent (`reason` `admin_consent_needed`) (a warning; the publish stands). First publish, update, promote, and rollback are all this one verb ("repoint, never rebuild"). `target` is `'@me'`, `'@<team>'` (a team by name), `'@public'`, or a pin's `audience` (`'=team/<tid>'`) passed back unchanged; `'@org'` (or the active organization's `'=org/<oid>'`) is the org rung, which org admins publish to; the retired `'@team/...'` and `'@user'` are refused naming their replacement. `'@public'` requires the deployment be `'ready'` (approved), `'@me'` and a team accept any non-`'failed'` deployment
- `removeAppPublish(appId, target): Promise<{ publish }>` — remove an audience binding (the app stops serving there). SOFT: registry versions and audit history survive; publishing again revives it
- `disableAppPublish(appId, target): Promise<{ publish }>` — disable an audience binding: serving stops, but the row STAYS in the where-live listing marked `'disabled'` (a visible off switch), unlike remove which hides it. Publishing any version to that audience re-enables it
- `whereApp(appId): Promise<Array<{ rung, handle, audience, version, appVersion, state, deployedAt? }>>` — the reverse index: which audiences serve which version (show `handle`; pass `audience` back unchanged as the publish/remove target)
- `waitForAppBuild(appId, registryVersion, { timeoutMs?, intervalMs?, onStatus? })` — wait for a version's server build to finish (deploys return at once with `buildStatus: 'queued'`; publish needs `'ok'`); a version with no build (a pipeline) returns at once. Throws on a failed build or deploy, an unknown version, or the timeout
- Pure helpers exported from `rocketride` (shared with the CLI and the VS Code panels; the Python SDK exports snake_case twins): `parseRegistryVersion(value)`, `pickPublishVersion(rail)` (newest non-failed version), `resolveDeployTeams(client, deployments)`, `teamNameOf(teams, teamId, ownUserId)`, `wireTeamIdOf(teamId, ownUserId)`, `resolveTeamArg(input, teams)` (passes what was typed through: the server resolves `'@me'`, `'@public'`, `'@<team>'` by name in any case and a row's audience; `teamNameOf` and `wireTeamIdOf` are `@deprecated` pass-throughs, as rows carry their `handle` and every verb takes a row's `teamId` back unchanged), `pipelineNameFromPath(path)`
- Live preview (Node.js, `rocketride/app-dev`): `new DevSession({ app, workspaceRoot, client })` runs one app's dev loop — `start()` resolves the dev server origin, `stop()` kills the tree and drops your dev overlay; `devPreviewUrl(serverBase, appId)` is the preview to open. The `rocketride app dev` command is this loop in the foreground
- `developerStatus(): Promise<{ developerId, stripeAccountId, stripeAccountStatus }>` — the caller org's developer namespace (the `<developerId>` half of its app ids); `developerId` is `null` until an org admin registers one
- `registerDeveloper(developerId): Promise<Record<string, unknown>>` — claim the org's developer id slug (org.admin, SaaS only)

```typescript
// Pack + deploy an app folder, check the build, then publish to your team:
await client.deploy.addApp('./apps/reports-ui', { comment: 'v1.4: dark mode' });
const [latest] = await client.listDeployments('acme.reports');
if (latest.buildStatus !== 'ok') {
	console.error((await client.buildLog('acme.reports', latest.registryVersion)).log);
} else {
	await client.publishApp('acme.reports', latest.registryVersion, '@QA');
}
```

---

## 11. Account & Billing Sub-Clients

### `client.account`

Typed wrapper for profile, organization, API keys, members, and teams.

**Profile:** `getProfile(): Promise<ConnectResult>` (includes `memberships` and `defaultOrgId`, which the auth handshake omits) · `updateProfile(fields)` · `setTeamOrder(order)` (the team order `@team` resolution walks; the first team is the HOME team that runs of pipelines you send bill to, and must carry `task.control`) · `setDevTeam(teamId)` (makes a team the home team: moves it to the front of the order) · `setDefaultOrg(orgId)` (switches the active org; the server resets the default team and refreshes all your connections) · `deleteAccount()`

**Organization:** `getOrg(orgId?): Promise<OrgDetail>` (id, name, plan, memberCount, teamCount) · `updateOrgName(orgId, name)` · `leaveOrg(orgId)` (removes the caller from that organization; refused for its last admin; leaving the active org switches you to another membership and refreshes all your connections)

**API keys:** `listKeys(): Promise<ApiKeyRecord[]>` · `createKey(params): Promise<{ key: string }>` (raw key string, shown once; `params.endpoints` scopes the key to task addresses — `developerId.pipelineId.source` or `developerId.pipelineId.*` — and a key created with a scoped key inherits that scope and team and may only narrow them) · `revokeKey(keyId)`

**Members:** `listMembers(orgId): Promise<MemberRecord[]>` · `invite(orgId, { email, givenName, familyName, role, teamAssignments?, devTeamId? }): Promise<InvitedMember>` (returns `{ userId, displayName, email, role, status, devTeamId, teamOrder }` — `devTeamId` is the invitee's HOME team, the first of their team order; `inviteMember` is the deprecated form that returns nothing) · `updateMemberRole(orgId, userId, role)` · `removeMember(orgId, userId)` · `resendInvite(orgId, userId)`

**Teams:** `listTeams(orgId): Promise<TeamRecord[]>` · `getTeamDetail(orgId, teamId): Promise<TeamDetail>` (includes members) · `createTeam(orgId, name)` (a new team's name is at most 32 characters, counted after trimming and Unicode NFC normalization, and may not match another team's name in the organization ignoring case or how a character is encoded; the server stores the NFC form; teams made before this rule keep their names, however long) · `deleteTeam(orgId, teamId)` · `addTeamMember(orgId, { teamId, userId, permissions })` · `updateTeamMemberPerms(orgId, { teamId, userId, permissions })` · `removeTeamMember(orgId, { teamId, userId })`

**Stored environment variables (removed):** `getEnvironmentKeys()`, `getEnv(scope, scopeId?)` and `setEnv(scope, env, scopeId?)` keep their signatures and are marked `@deprecated`, but always reject with a `CommandException`: "Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections)." They send nothing to the server. Do not call them. Nothing fills a `${...}` placeholder in a pipeline: a node's key is its connection, chosen in Settings > Agent Connections. `client.setEnv(env)` on the client itself is a different call and still works (section 2).

#### What members can do vs admins

Every operation above is role-checked server-side; an unauthorized call is refused with an explicit error (`'Admin role required ...'`) — nothing fails silently. The split for the documented operations:

- **Any org member**: their own profile (`getProfile`, `updateProfile`, `setTeamOrder`, `setDevTeam`, `setDefaultOrg`); leaving an organization they belong to (`leaveOrg` — refused for its last admin); their OWN API keys (`listKeys`, `createKey`, revoking their own); reading the org (`getOrg`); listing members and teams and reading a team's detail; billing reads (`getDetails`, `getCreditBalance`, `getProductPrices`) and promo codes (`validatePromoCode`, `redeemPromoCode`).
- **Org admin only**: renaming the org (`updateOrgName`); member management (`invite`, `inviteMember`, `updateMemberRole`, `removeMember`, `resendInvite`); revoking ANOTHER member's key (own-org keys only); creating teams (`createTeam`); and every billing operation that moves money or reads the org's ledger — checkout/subscribe, portal, cancel, upgrade, credit purchases and top-ups, `getUsageByUser`/`getUsageByTeam`/`getUsageByPublication`, `getTransactions`, `getTransactionDistinct`.
- **Team admin** (the `team.admin` permission on that team; org admins pass implicitly): `deleteTeam`, `addTeamMember`, `updateTeamMemberPerms` and `removeTeamMember`.

### `client.billing`

Typed wrapper for subscriptions, Stripe checkout, credit wallets, and usage.

**Subscriptions:**

A call that takes an `appId` takes `'rocketride.platform'` for RocketRide's own plans (Builder, Pro, Team), and an app's registry name for that app's plans.

- `getDetails(orgId): Promise<BillingDetail[]>` — per-app subscription rows
- `getProductPrices(appId): Promise<AppPrice[]>` — active plans for an app, month-first
- `createCheckoutSession(orgId, appId, priceId, promotionCode?): Promise<SubscribeResult>` (`{ clientSecret: string | null; subscriptionId; status; intentType?: 'payment' | 'setup' | null; trialDays?: number }`) — `clientSecret` feeds `stripe.confirmPayment()`, or `stripe.confirmSetup()` when `intentType` is `'setup'` (a plan with a free trial: the card is saved, nothing is charged yet); `null` when the first invoice is $0 or the trial started on a card already on file
- `confirmPending(orgId, appId, subscriptionId): Promise<{ status: string }>` — call after the browser confirmed the checkout, before Stripe's webhook lands; the server checks the subscription with Stripe and records `incomplete` (or `active` / `trialing` when Stripe already reports it)
- `validatePromoCode(orgId, code, priceId?): Promise<PromoValidation>` — side-effect-free; unknown/expired codes return `{ valid: false, reason }`, never throw
- `redeemPromoCode(orgId, code): Promise<PromoRedemption>` — redeem a credit-grant code ($0 subscription + immediate credits; discount-only codes are rejected — apply those at checkout)
- `createPortalSession(orgId, returnUrl): Promise<{ url: string }>` — Stripe Billing Portal for payment methods
- `cancelSubscription(orgId, appId): Promise<{ canceled: boolean }>` — cancel at period end (access retained until then)
- `upgradeSubscription(orgId, appId, newPriceId)` — swap plans with automatic proration; the reply's `direction` is `'upgrade'` (applied now) or `'downgrade'` (starts on `effectiveDate`, the next renewal)

**Compute credits:** `purchaseTopup(orgId, priceId): Promise<{ status; clientSecret? }>` (charges the card on file; credits land immediately; `clientSecret` returned when 3DS is required) · `getCreditBalance(orgId): Promise<CreditBalance>` (cheap; safe to poll ~1 req/s) · `listCreditPacks(): Promise<CreditPack[]>` · `createCreditCheckout(orgId, packId, returnUrl): Promise<{ url }>` (Stripe-hosted checkout) · `createTopupCheckout(orgId, priceId, returnUrl): Promise<{ url }>` (hosted Stripe Checkout for a token top-up pack, named by its Stripe price id; unlike `purchaseTopup` it needs no card on file and no subscription; the tokens are credited when Stripe confirms the payment; org admins only)

**Token lots, usage by day and month, history:** `getLots(orgId, resource?): Promise<TokenLot[]>` (any member; open lots in the order they are used, `order` 1 next, then the ones used up or expired in the last 180 days; each `{ id, grantedAt, source, resource, units, remaining, paidCents, expiresAt, order }`: a lot holds ONE resource, so `units` and `remaining` are amounts of `resource`, tokens only when it is `"tokens"`; `paidCents` is `null` for a free lot) · `getUsageDay(orgId, day, groupBy): Promise<UsageDayResult>` (one UTC day `'YYYY-MM-DD'`; `groupBy` `'user' | 'team' | 'subject' | 'app' | 'detail'`; `{ day, total: { tokens, requests }, rows }`; day detail is kept 180 days, an older day answers no rows and `detailUntil`) · `getUsageDays(orgId, since, until): Promise<UsageDaysResult>` (daily totals; `since` inclusive, `until` EXCLUSIVE) · `getUsageMonth(orgId, from, to, groupBy): Promise<UsageRow[]>` (months `YYYYMM`, both inclusive; kept without limit) · `getHistory(orgId, { cursor?, limit? }): Promise<BillingHistoryPage>` (`{ items, next? }` newest first: payments, grants and days of usage for 180 days, then one `rollup` per kind (`rollupKind`) per month; items carry a stable `id`)

**Publisher (earnings, payouts, shares):** `getEarnings(orgId, from, to): Promise<EarningsResult>` (`rows` per published name, `kind` `'usage' | 'subscription'` and month, with `requests`, `units` (what was used through the name, every resource added up), `state` `'accruing' | 'held' | 'payable' | 'paid'` and `payDate`; all-time `totals` `{ earnedCents, paidCents, owedCents }`; rows never name who paid) · `getPayouts(orgId): Promise<Payout[]>` (monthly payouts, newest first) · `getShares(appId): Promise<PublicationShares>` (`{ appId, usageSharePct, developerSharePct }`; any member of the publisher org)

**Transactions & usage:** `getTransactions(orgId, options?): Promise<TransactionsResult>` (paginated ledger; options `{ scope?, scopeId?, page?, pageSize?, since?, sort?, filters?, search? }` per the list-API convention) · `getTransactionDistinct(orgId, field)` (distinct column values for filter checklists) · `getUsageByUser(orgId)` / `getUsageByTeam(orgId): Promise<UsageRollup[]>` (consumption rollups, highest first) · `getUsageByPublication(orgId, { since?, until? }): Promise<PublicationUsage[]>` (the org's OWN named-pipe usage per publication served: `pipe`, `rung`, `team`, `teamName`, `version`, `requestCount`, `credits`; never other orgs' calls)

### `client.credentials` (Agent Connections)

The person's connections, as Settings > Agent Connections uses them; no call ever returns a secret. A connection is a keyring entry of one type, owned by the person (`scope: 'user'`), a team (`'team'`) or the workspace (`'org'`), with a name (1 to 64 letters, digits, spaces, `-`, `_`, `.`; compared without regard to case). A node names it in the pipeline file (`config: { connection: 'OpenAI', ... }`), and a run finds that name for the node's type as the caller's own, else their home team's, else the workspace's; one found that is disabled, needs signing in again, or does not allow the node's value refuses the run (nothing falls through). ROCKETRIDE_PIPELINES.md "Connections" has the whole rule.

- `context(): Promise<ConnectionsContext>` — who the person is to the screens: `user`, `homeTeam`, `teamsAdministered`, `workspace`, `workspaceAdmin`.
- `types(): Promise<CredentialTypeInfo[]>` — each type: `type`, `label`, `standardName` (the label made a name, `SharePoint (app)` → `SharePoint app`; what a node usually names), `description`, `fields`, `scopes?` (each setting a connection of the type narrows: `{ field, kind: 'choice' | 'number' | 'text', title, choices?, min?, max? }`, a choice `{ value, title, service, serviceTitle, serviceKind?, deprecated? }`, `serviceKind` the first word of the service's `classType`), `sendingFields?` (the fields that decide where the key goes).
- `list(filter?: { type?, scope?, status? }): Promise<CredentialRecord[]>` — every connection the person can see: their own, their home team's, those of teams they administer, the workspace's. Each row: `id`, `scope`, `scopeId`, `scopeName`, `type`, `name`, `status`, `canEdit`, `used` (true when it is the row the person's own lookup of that type and name finds; a team's row the person overrides is `false`), `fields`, `scopes`, `createdAt`, `updatedAt`.
- `get(credentialId): Promise<CredentialRecord>` — one connection, with `secretFieldsHeld` (names only), or `heldUnknown` and `heldUnknownReason` when not known.
- `create(params): Promise<CredentialSummary>` — `{ type, scope, teamId?, name, fields?, secretFields, scopes? }`. Anyone creates their own; a team's takes an admin of that team, the workspace's a workspace admin. A connection of the same type and name as a team's or the workspace's is an override: the person's own runs use it. Each setting `scopes` leaves out (every one when it is absent) allows everything: every choice, a number setting's whole range, every text value (`['*']`); an empty list allows nothing. `create` needs no `destination`.
- `update(credentialId, changes): Promise<CredentialRecord>` — `{ name?, fields?, secretFields?, clearSecretFields?, destination?, status?, scopes? }`: rename (a pipeline naming the old name does not find it after the rename), enable or disable, change fields or the key, or replace what it allows (`scopes` replaces the whole map; the last write wins). `scopes` is never one of the `fields` (refused as `fields.scopes`).
- `delete(credentialId)` — deletes it; a person who overrode a team's or the workspace's is back on that one.
- `test(credentialId): Promise<CredentialTestResult>` — `{ ok, available, message?, results?, untested? }`; `available: false` means the type has no test, and a wrong key shows on the node's first call.

What a connection allows is a map by setting name (`CredentialScopes`): `{ model: ['claude-haiku-5-5'] }`, `{ model: '*' }` (every choice, those added later included), `{ database: ['sales', 'logs-*'] }`, `{ size: { min: 1, max: 8 } }`. A setting absent from the map allows nothing. In a text list, `*`, `?`, `[` and `]` make a value a pattern (`logs-*`), never the name it spells, so a database, bucket, collection or user whose name contains one cannot be reached through a connection.

```typescript
const [openai] = (await client.credentials.types()).filter((t) => t.type === 'openai');
await client.credentials.create({
	type: 'openai',
	scope: 'user',
	name: openai.standardName ?? 'OpenAI',
	secretFields: { apikey: process.env.OPENAI_KEY! },
	scopes: { model: ['gpt-5.5', 'gpt-6.1-terra'] },
});
// The pipeline names it: { id: 'llm_1', provider: 'rocketride.llm_openai', config: { connection: 'OpenAI', model: 'gpt-5.5' } }
const mine = await client.credentials.list({ type: 'openai' });
console.log(mine.map((c) => `${c.name} (${c.scope}) used=${c.used}`));
```

A start the server refuses for a node's connection throws `TASK_AUTH_REQUIRED` with `missing` (§Error Handling). Validate first: `client.validate({ pipeline })` answers `credentials`, one `CredentialBinding` per node that takes a connection: `{ node, type, label, name, status: 'bound' | 'unbound' | 'insufficient' | 'unchecked', reason?, message?, level?, connection?: { id, name }, missing? }`; it writes nothing. A started run's `credentials` is `{ [nodeId]: NodeConnection }` (`{ id, name, level }`): which connection each node got.

### `client.consent` (allowed agents and publishers)

A run of an agent or app published by another organization, or one in which a node that takes a connection is not a platform node (it receives the key itself), needs the consent of each connection's owner before its first start. RocketRide's own and your organization's publications made of platform nodes, and the open-source server, never ask. A run with no person behind it (a schedule, a webhook, run-now) is not asked either: it needs the same consents, already given by each connection's owner for the pipeline, and is refused with `admin_consent_needed` until then. Until it is given, the start is refused with `TASK_AUTH_REQUIRED`: `missing` entries with reason `consent_needed` (the person may answer) or `admin_consent_needed` (only an admin of a team's or the workspace's connection may), and `err.consent`, a `ConsentQuestion`: `{ subject: { kind: 'pipeline' | 'app', publisherOrgId, publisher, name, version }, uses: [{ node, type, label, name, level, connectionId, settings, platformNode, answerable, granted, ... }] }`. Consent is asked again when a later version uses another connection or a wider setting, or when the name finds another connection.

- `answer({ subject, uses, scope? }): Promise<{ grants, refused }>` — allows each use the caller may answer for: `scope: 'subject'` (the default, "allow this agent") or `'publisher'` ("trust this publisher", never for a node that is not a platform node). The others come back in `refused`, each with `text`.
- `request({ subject, uses }): Promise<{ requests, refused }>` — for a team's or the workspace's connection the caller may not answer for: a request that waits for that level's admins.
- `list(): Promise<{ grants, requests }>` — the grants the caller may revoke and the waiting requests they may answer, each a `ConsentRecord` with an `id`.
- `revoke(id)` — ends the live runs that rest on the grant, each stopped with reason `consent revoked` (a run another grant still covers goes on), and the next start it covered asks again. It ends the runs on the server process that takes it and on every process its message reaches; a run on a process the message does not reach continues until it ends, and the failure is logged. Resolves `{ id, revoked, ended }`. `refuse(id)` — turns a waiting request down.
- `ConsentApi.answerFor(question)` — the `answer` arguments for every use in a question the person may answer and has not.

```typescript
import { CommandException, ConsentApi } from 'rocketride';

try {
	await client.use({ pipeline });
} catch (err) {
	if (!(err instanceof CommandException) || err.code !== 'TASK_AUTH_REQUIRED' || !err.consent) throw err;
	// After the person says "allow this agent":
	const { refused } = await client.consent.answer(ConsentApi.answerFor(err.consent));
	const forAdmins = err.consent.uses.filter((u) => !u.answerable && !u.granted);
	if (forAdmins.length) await client.consent.request({ subject: err.consent.subject, uses: forAdmins });
	console.log(refused.map((r) => r.text));
}
```

#### Updating a connection's key

An `update`'s `secretFields` sets only the secret fields it names: each replaces its own and every other secret field the connection holds is kept, so a database login's read-only password and client key stay when its password changes. When the same update moves where the key goes (below), they replace the held ones whole, every required one included. `{}` is refused: a field left out is kept, so it would change nothing. To remove a held optional secret field, name it in `clearSecretFields`; a required one is refused, since it can only be replaced.

An `update` that sends `secretFields` must also send `destination`: the connection's sending fields as you read them, `{ field: value }`. The server refuses the key when the connection will send it anywhere else after this update, so a member who moved the connection after you read it never receives your key. When the same update writes `fields` (they replace the connection's fields whole), `destination` is where the connection will send the key after it: the sending fields among those new `fields`, and for one left blank the field's declared default. `list()` shows a connection's fields as they are stored. A type with no sending fields (`sendingFields` empty) needs none.

An `update` whose `fields` change a sending field of a connection that holds a key, without a new key, is refused. Every non-secret field is a sending field, so this holds for a change of `url`, `region`, `user`, `accessKeyId` or any other such field: only the name, the status and what the connection allows (`scopes`) change without the key. The refusal names the first such field (`field` `'fields.url'` for a changed URL; `fields` names every one) and `requires` `'secretFields'`, "Changing url needs the key entered again: a connection's key goes only where it was entered for". Nothing was written. Send the key again in `secretFields` (with `destination` stating the new place). A connection that holds no key moves without one.

A script must read the connection, take its sending fields (named by `types()`, valued by `list()`; one the row leaves blank is read as its declared default, the `default` of its entry in the type's `fields`, so take that), check they point where it means the key to go, and send them back as `destination`. Echoing them unchecked states whatever someone else last set: a script that reads the connection and sends its fields back unchecked gets no protection from this rule. Check the address before you send a key, as the example below does.

```typescript
import { CommandException } from 'rocketride';

const row = (await client.credentials.list()).find((c) => c.id === connectionId)!;
const kind = (await client.credentials.types()).find((t) => t.type === row.type)!;
// Each sending field as the server reads it: the row's value, or its declared default when the row leaves it blank
const blank = (v: unknown) => v == null || v === '';
const defaults = new Map(kind.fields.map((f) => [f.path, f.default]));
const destination: Record<string, unknown> = {};
for (const n of kind.sendingFields ?? []) {
	const value = blank(row.fields[n]) ? defaults.get(n) : row.fields[n];
	if (!blank(value)) destination[n] = value;
}
// EVERY sending field must be what you approved, not only the URL, defaults included: an unexpected caCertificate
// would let whoever holds that CA stand in for the server. Here the key goes to this URL, with no CA of its own.
const approved: Record<string, unknown> = { url: 'https://qdrant.example.com' };
const same = Object.keys({ ...approved, ...destination }).every((n) => destination[n] === approved[n]);
if (!same) throw new Error(`connection points at ${JSON.stringify(destination)}`);
try {
	const updated = await client.credentials.update(connectionId, { secretFields: { apikey: newKey }, destination });
	console.log('key goes to', updated.sendingTo);
} catch (err) {
	if (err instanceof CommandException && err.code === 'TASK_INVALID_ARGUMENT' && err.requires === 'destination') {
		console.log(err.field, err.fields, err.message); // read the connection again; see below
	}
	throw err;
}
```

The refusals (`CommandException`, `code` `'TASK_INVALID_ARGUMENT'`; the words name fields, never values). Only a missing `destination` and a connection that points elsewhere carry `requires` `'destination'`; a `destination` of the wrong shape carries `field` alone:

- no `destination` (`requires` `'destination'`): `field` `'destination'`, "Say where this key goes: read the connection (credentials list) and send destination with its sending fields (credentials types names them as sendingFields), as you checked them";
- not an object, or naming a field that is not a sending field (no `requires`: fix the call): `field` `'destination'`, "destination is an object of the connection's sending fields by name" / "destination names apikey: no field deciding where a qdrant connection's key goes, which are url, caCertificate";
- not where the connection points (it was moved after you read it; `requires` `'destination'`): `field` `'destination.url'`, `fields` `['destination.url', ...]`, "This key would go elsewhere than you see: the connection's url is not what destination says. Read the connection again, check where it points, and send the key again with its sending fields as destination". Nothing was written: read the connection again, check it, and resend.

---

## 12. Dashboard & Tasks

- `getDashboard(): Promise<DashboardResponse>` — a server dashboard snapshot: `{ overview, connections, tasks }` (active WebSocket connections, tasks in the registry, aggregate metrics). Requires `task.monitor` permission
- `listConnections(req?: ListPageRequest): Promise<ListConnectionsResponse>` — one page of the caller's active connections (default sort `connectedAt` ascending); requires `task.monitor`
- `listTasks(req?: ListPageRequest): Promise<ListTasksResponse>` — one page of the caller's tasks (default sort `startTime` ascending); requires `task.monitor`

**`ListPageRequest`** (wire-shaped — forward it verbatim from a data grid): `page?` (1-based, default 1), `page_size?` (server-clamped 1..100, default 50), `search?` (case-insensitive over searchable keys), `sort?: Array<{ field, dir: 'asc' | 'desc' }>`, `filters?: Record<string, string | string[]>` (string = contains/equality, array = set membership, `${field}__gte` / `${field}__lte` string entries = range bounds). All list responses use the standard envelope `{ rows, total, page, pageSize }`.

---

## 13. Database Sub-Client (`client.database`)

Direct SQL/Cypher execution against a database pipeline node, bypassing the LLM translation layer that `chat()` uses (and its safety checks — you own the statements you send).

A `query` is a standalone tool call: one statement, committed when it succeeds. A transaction belongs to one pipe: `transaction()` opens a pipe on the control, sends `begin` on it, runs each statement as a tool call on that pipe, and ends with `commit` or `rollback` and the pipe's close. There is no session id: the server refuses `session_id`, and so does the SDK, client-side.

- `query(options): Promise<{ rows: Record<string, unknown>[]; affected_rows: number; truncated?: boolean }>` (`rows: unknown[][]` when `rowMode: 'array'`) — execute a raw SQL or Cypher statement. Options: `token` and `sql` (required, non-empty); `nodeId?` (empty broadcasts to all tool-lane nodes — the first database node handles it); `sessionId?` (removed: a non-empty value throws, naming `transaction()`; kept because the frozen contract requires it); `params?: unknown[] | Record<string, unknown>` (an array of positional parameters for SQL nodes, e.g. `[1, 'foo']` for `$1`, `$2`; an object keyed by placeholder name for the graph nodes `rocketride_graph`, `graph_neo4j` and `graph_falkordb`, e.g. `{ rows: [...] }` for `UNWIND $rows` — bound values need no escaping and do not count toward `rocketride_graph`'s query-length limit); `rowMode?: 'object' | 'array'` (`'array'` returns positional `unknown[][]` rows, which is what ORM drivers need — duplicate column names in joins survive). When `graph_falkordb` saves a write but cuts its rows, at `max_execute_rows` or at the server's `RESULTSET_SIZE`, the result also carries `truncated: true`
- `transaction(options: { token: string; nodeId?: string }): Promise<DatabaseTransaction>` — begin a transaction on a pipe of its own. A refused `begin` (e.g. `allow_execute` off) closes the pipe and rejects with `PipeException`. With `nodeId` empty, `begin` broadcasts to the pipe's tool-lane nodes and the first database node takes it; `begin`'s answer names that node (`nodeId`), and the transaction's later calls go to it instead of being broadcast, so no other node with an `execute` tool runs a statement outside the transaction. A server whose `begin` names no node leaves them broadcast: pin `nodeId` then when the pipeline has more than one node with an `execute` tool. The `DatabaseTransaction` handle:
  - `query({ sql, params?, rowMode? })` — run a statement inside the transaction (same options and result as `client.database.query`, without `token`/`nodeId`). A failed statement leaves the transaction open, as the node does: roll back, or `ROLLBACK TO SAVEPOINT <name>` after a `SAVEPOINT <name>`, before sending more (PostgreSQL refuses the commit until then). A statement that fails with `code` `PIPE_RECLAIMED` is the exception: the transaction has ended, and a savepoint rollback after it rejects
  - `commit(): Promise<{ ok }>` — commit and close the pipe, whatever the commit answers; rejects once the transaction has ended. A refused commit rejects with a `PipeException` whose `code` is `TRANSACTION_NOT_COMMITTED` only when nothing was written in the transaction (a savepoint statement aside), and then nothing was committed; with `code` `PIPE_RECLAIMED` the pipe was reaped idle and the commit never ran, but on MySQL a DDL statement in the transaction had already committed the work before it. Every other failure, an answer that never came (the connection lost, a request timeout) included, leaves the outcome unknown: once any statement or insert-lane batch was sent in the transaction, whatever its SQL, some of it may be in the database, so neither a transaction of plain inserts lost with its connection nor, on PostgreSQL, a commit refused after a failed statement carries the code
  - `rollback(): Promise<{ ok }>` — roll back and close the pipe. Once the transaction has ended it never rejects (so a rollback in a `catch` never replaces the error it handles): `ok: true` only when it certainly ended without a commit (rolled back, closed, or a commit refused with `TRANSACTION_NOT_COMMITTED`); `ok: false` when it committed or when a commit's outcome is unknown (any other commit failure, the database refusing the COMMIT itself included, or an answer that never came or has not come yet) — the server may have applied it, so do not repeat its work on `ok: false`. A rollback undoes only what the database itself can roll back, though it answers `ok: true`: not work a statement commits by itself (MySQL DDL, which commits the transaction's earlier work too), and not writes to a table engine without transactions (MySQL's MyISAM) or to a database without them (ClickHouse)
  - `close(): Promise<void>` — close the pipe; an uncommitted transaction is rolled back by the server. Never rejects; idempotent
  - `isOpen` — whether it still takes statements
- `transaction(options, fn: (tx) => Promise<T>): Promise<T>` — the callback form: commits when `fn` resolves, rolls back when it rejects (a failing rollback never replaces `fn`'s error), closes the pipe either way, and returns `fn`'s result
- **Idle reap:** the server reaps a pipe that receives no call for 60 seconds and rolls its transaction back; like `rollback()`, that undoes only what the database itself can roll back. The SDK sends no keepalive: keep a transaction's statements together and never hold one open across a wait for a person. After a reap the next statement or commit fails with `code` `PIPE_RECLAIMED`, the commit never ran, and `rollback()` answers `ok: true`; the callback form rejects with that error even when `fn` caught it and resolved, unless `fn` called `rollback()` or `close()`. The server remembers the last 1,024 pipes it reaped: a call on one reaped before those fails as on an unknown pipe, without the code. Of the pipes one task token opened, it keeps only the last 256 whose slot went to a later request, so on a busy token a late call can lose the code sooner. After a commit that failed so, `rollback()` answers `ok: false`; after a statement that did, `rollback()` throws an error too, not always the same one (keep the statement's own error if you need it), and the transaction has then ended
- **The insert lanes join it; a generated query is refused.** Nothing on the pipe waits for the transaction to end: the node's insert lanes run inside the open transaction and see its uncommitted writes, each batch in a savepoint released when the whole batch succeeds and rolled back to when it fails, which undoes what the database itself can roll back (as for `rollback()`). The node's generated-query tools (`get_data`, `get_sql`) and its questions lane are refused while the transaction is open, on every database, before the LLM is asked: send the transaction's SQL with `tx.query()`, or commit or roll back first. After a failed statement has aborted the transaction, nothing more runs in it until you roll back
- `beginTransaction(...)`, `commit({ token, sessionId, ... })`, `rollback({ token, sessionId, ... })` — **removed**: kept because the frozen contract requires the members; each rejects naming `transaction()`, `tx.commit()` and `tx.rollback()`, and sends nothing
- `dialect(options: { token: string; nodeId?: string }): Promise<DatabaseDialect>` — discover the underlying engine (`DatabaseDialect.POSTGRES | MYSQL | NEO4J`); branch on SQL syntax differences or detect a graph DB. A database the enum does not list (ArangoDB) is refused with a message that names `dialectName()`
- `dialectName(options: { token: string; nodeId?: string }): Promise<string>` — the same `dialect` call, returning the node's identifier as a plain string (`'postgres'`, `'mysql'`, `'neo4j'`, `'arango'`, or any identifier a later database node reports); rejects when the node reports no identifier

### `drizzle(options): PgDatabase` (from `rocketride/drizzle`)

**The ORM to use.** Build a [Drizzle ORM](https://orm.drizzle.team/) instance whose Postgres driver transports SQL over the RocketRide pipe instead of a TCP socket — every query rides the node's `execute` tool function, and each `db.transaction()` (with isolation config and nested savepoints, which the node maps onto nested transactions) runs on a pipe of its own through `client.database.transaction()`, subject to the 60-second idle reap above. It lives in its own package export so apps that never use it pay nothing, and `drizzle-orm` (`0.45.x`) is an optional peer dependency with no Node built-ins, so it is browser-bundle safe. Options: `client` (pass `client.database`), `token`, `nodeId?` (pin to one database node), plus Drizzle's own `schema?`, `logger?`, `casing?`, `cache?`.

```typescript
import { drizzle } from 'rocketride/drizzle';
import { eq } from 'drizzle-orm';
import { integer, pgTable, text } from 'drizzle-orm/pg-core';

const users = pgTable('users', { id: integer('id').primaryKey(), name: text('name') });

const db = drizzle({ client: client.database, token, nodeId: 'db_postgres_1' });
const rows = await db.select().from(users).where(eq(users.id, 1));

await db.transaction(async (tx) => {
	await tx.update(users).set({ name: 'Ada' }).where(eq(users.id, 1));
	// throwing here rolls the whole transaction back
});
```

Rules: the target node needs `allow_execute: true` (the same flag gates transactions); tables must already exist (drizzle-kit `push`/`studio` are not part of this integration — run migrations via `client.database.query()` from a trusted context); binary (`Buffer`/`bytea`) parameters are rejected because queries transport as JSON; failed statements throw `DrizzleQueryError` whose `cause` holds the pipeline's error; an engine too old to honor `rowMode: 'array'` makes the driver throw rather than return empty records. Full guide: https://docs.rocketride.ai/clients/typescript/database-drizzle

### `sequelize(options): Sequelize` — deprecated

**Deprecated — prefer `rocketride/drizzle` above.** Kept because it is part of the frozen SDK contract; it will only be removed in a coordinated major release. Builds a Sequelize v6 instance that transports its SQL over the RocketRide pipe instead of a TCP socket. `sequelize` is an optional **peer dependency** that pulls in Node built-ins (`util` directly, `tty`/`util` via its `debug` dependency), so browser bundles need polyfills — import the class yourself and pass it in:

```typescript
import { Sequelize } from 'sequelize';

const db = client.database.sequelize({ Sequelize, token, nodeId: 'db_postgres_1' });
// define models / run queries as usual — traffic rides the RocketRide connection
```

A Sequelize transaction (`sequelize.transaction(...)`) runs on a pipe of its own: `START TRANSACTION` opens it through `client.database.transaction()`, and its nested transactions are savepoints the node maps onto nested transactions.

**Transaction example** (no ORM):

```typescript
await client.database.transaction({ token, nodeId: 'db_postgres_1' }, async (tx) => {
	await tx.query({ sql: 'INSERT INTO items (name) VALUES ($1)', params: ['widget'] });
	await tx.query({ sql: 'UPDATE totals SET n = n + 1' });
});
// committed when the callback resolved; rolled back if it threw; the pipe is closed either way

// Or by hand: close() in a finally releases the pipe on every path
const tx = await client.database.transaction({ token, nodeId: 'db_postgres_1' });
try {
	await tx.query({ sql: 'INSERT INTO items (name) VALUES ($1)', params: ['gadget'] });
	await tx.commit();
} finally {
	await tx.close();
}
```

**Graph bulk upsert** (`rocketride_graph`, see Pattern 14 in ROCKETRIDE_PIPELINES.md) — named
params, and MERGE then a separate `MATCH ... SET` (works on every AGE version; on AGE 1.6.0 the
MERGE and SET can also run as one call):

```typescript
const rows = [{ id: 1, name: 'a' }, { id: 2, name: 'b' }];
const graph = { token, nodeId: 'rocketride_graph_1' };
await client.database.query({ ...graph, sql: 'UNWIND $rows AS row MERGE (:Item {id: row.id})', params: { rows } });
await client.database.query({ ...graph, sql: 'UNWIND $rows AS row MATCH (n:Item {id: row.id}) SET n.name = row.name', params: { rows } });
```

A transaction opened without `nodeId` is pinned to the node that answered its `begin` (named in `begin`'s answer), so its later calls never land on another node. Pin `nodeId` when a particular database node must hold the transaction, or on a server whose `begin` names no node, where every call of the transaction would be broadcast.

---

## 14. `rocketride/app-sdk` — Shell App Development

The type-only subpath export for building apps that run inside the RocketRide shell (the document-model host API). It provides TypeScript declarations only (`import type { ... } from 'rocketride/app-sdk'`); runtime hooks and classes are imported from `'shell'`, which the shell host supplies via Module Federation (`'shell'` and `'rocketride'` shared singletons with `import: false`). **For app development** — see ROCKETRIDE_APPS.md for the app model, descriptors, and publish flow.

```typescript
import type { AppDescriptor, ShellAppProps } from 'rocketride/app-sdk';
import { useShellConnection, useWorkspace, ConnectionManager, Documents } from 'shell';
```

**Type exports:** `ShellAppProps`, `ConnectResult`, `DevToolProps`, `ToolChannel`, `AppDescriptor`, `AppManifestEntry`, `SettingValue`, `SettingSchema`, `AppConfiguration`, `ShellBrandingConfig`, `WorkspacePrefs`, `IWorkspaceContext`, `ShellApiConfig`, `ShellThemeConfig`, `ShellThemeOption`, `IVirtualFileSystem`, `Document`, `Editor`, `EditorGroup`, `SplitOrientation`, `DocumentsState`, `ShellEventMap`.

**Hooks (from `'shell'`):**

- `useShellConnection(): { client: RocketRideClient | null; isConnected: boolean; statusMessage: string | null }` — the active shell connection; the shell owns auth and the client, apps consume it
- `useShellApiConfig(): ShellApiConfig` — shell-level config keys (server-forwarded environment plus user settings)
- `useWorkspace(): IWorkspaceContext` — preferences, settings, app manifest, opaque app state, dispatch
- `useAuthUser(): ConnectResult | null` — the authenticated identity; `useLogout(): (() => void) | null` — the logout trigger
- `useSubscriptions(): { desktopApps, isOnDesktop(appId), getStatus(appId) }` — desktop apps and subscription state
- `useAppComponent(appId, componentName): React.ComponentType | null` — load a React component from another app's catalog (lazy-loads the descriptor; `null` while loading)

**Documents class (from `'shell'`)** — VS Code-style document model, app-owned:

```typescript
const docs = new Documents(vfs);
await docs.openDocument('myfile.pipe');
const state = docs.useStore(); // React hook — subscribes to state changes
docs.destroy();
```

Methods: `getState()`, `getDocument(uri)`, `useStore()`, `openDocument(uri, groupId?)`, `createDocument(groupId?, initialContent?)`, `closeEditor(editorId)`, `updateContent(uri, content)`, `saveDocument(uri)`, `revertDocument(uri)`, `splitGroup(groupId, orientation)`, `moveEditor(editorId, targetGroupId)`, `closeGroup(groupId)`, `setActiveEditor(groupId, editorIndex)`, `setActiveGroup(groupId)`, `updateEditorViewport(editorId, patch)`, `destroy()`.

**Connection manager (non-React, from `'shell'`):** `const cm = ConnectionManager.getInstance()` — `cm.emit(event, payload)` / `cm.on(event, handler)` (typed `ShellEventMap` events; `on` returns an unsubscribe function) · `cm.getClient()` / `cm.isConnected()` · module-level `getClient(): RocketRideClient | null`

**Debug helpers (on `ConnectionManager.getInstance()`):** `cm.getDebugLog()` (last 500 events), `cm.clearDebugLog()`, `cm.onAny(handler)` (wildcard listener; returns unsubscribe).

---

## 15. CLI Tool

The package installs a `rocketride` command (use `pnpm exec rocketride` /
`npx rocketride` for local installs). The Python client installs the
same command with fewer verbs: of the `app` commands it has only `create`,
`verify`, and `deploy`, and it has no `deploy source-config`. It adds
`diff` and `otel`, which this package lacks. ROCKETRIDE_CLI.md has the
table of which package ships which command. The full reference
(workspace, validate, task, store, app, and deploy verbs, the `--json`
contract, and when to prefer it over SDK code) is ROCKETRIDE_CLI.md; every
deploy and app verb there fronts a `client.deploy.*` method from §Deploy.

---

## 16. Data Types & MIME

### PipelineConfig

```typescript
interface PipelineConfig {
	name?: string;             // display name — REQUIRED when deploying (renders on every deploy surface)
	components: Array<{
		id: string;              // unique component identifier
		provider: string;        // component type (e.g. 'rocketride.webhook', 'rocketride.parse', 'rocketride.chat', 'rocketride.llm_openai')
		config: Record<string, unknown>;
		input?: Array<{ lane: string; from: string }>;        // data-flow connections
		control?: Array<{ classType: string; from: string }>; // invoke (control-flow) connections
		name?: string;
		ui?: Record<string, unknown>;
	}>;
	source?: string;           // entry-point component ID
	schema?: number;           // the pipeline format marker: 2 (a pipeline without it is refused)
	project_id?: string;       // project identifier
	// plus optional editor fields: description, version, viewport, ...
}
```

### PIPELINE_RESULT

```typescript
interface PIPELINE_RESULT {
	name: string;                            // result identifier (UUID)
	path: string;                            // file path context (often empty for direct sends)
	objectId: string;                        // object identifier (UUID)
	result_types?: Record<string, string>;   // field name -> data type (e.g. { answers: 'answers' })
	[key: string]: any;                      // dynamic fields per result_types (text, answers, ...)
}
```

Fields named in `result_types` appear as top-level dynamic fields: type `'text'` fields are `string[]`, type `'answers'` fields are the AI responses. Always treat dynamic fields as optional.

### UPLOAD_RESULT

```typescript
interface UPLOAD_RESULT {
	action: 'open' | 'write' | 'close' | 'complete' | 'error';
	filepath: string;          // original filename
	bytes_sent: number;
	file_size: number;
	upload_time: number;       // seconds
	result?: PIPELINE_RESULT;  // present when action is 'complete'
	error?: string;            // present when action is 'error'
}
```

### TASK_STATE / TASK_STATUS

```typescript
enum TASK_STATE { NONE = 0, STARTING = 1, INITIALIZING = 2, RUNNING = 3, STOPPING = 4, COMPLETED = 5, CANCELLED = 6 }
```

`TASK_STATUS` (from `getTaskStatus()`) — key fields:

```typescript
interface TASK_STATUS {
	name: string;              // task display name (project_id and source alongside)
	completed: boolean;        // true once finished — prefer this over comparing state
	state: number;             // TASK_STATE value
	startTime: number;         // Unix seconds (endTime alongside)
	status: string;            // current status message
	errors: string[];          // recent error history (max 1000); warnings likewise
	totalCount: number;        // items to process (completedCount / failedCount alongside)
	rateCount: number;         // items/second (instantaneous)
	serviceUp: boolean;        // ready to process requests
	exitCode: number;          // 0 = success (exitMessage carries detail)
	pipeflow: { totalPipes: number; byPipe: Record<number, string[]> };
	metrics: TASK_METRICS;     // cpu_percent, cpu_memory_mb + peaks (the avg_* and gpu_*memory_mb fields read 0, gpu_percent is null; gpu_* are deprecated)
	tokens: TASK_TOKENS;       // cumulative billing tokens: cpu_utilization, gpu_inference, gpu_memory, custom, total (cpu_memory reads 0)
	advisoryUsage?: Record<string, number>; // counts measured and not charged: LLM tokens by llm.<kind>:<provider>:<model>
	awaitingRequestAfterRestart?: boolean; // true only on a control a restart moved off its engine
	// plus size counters, run analytics (componentStats, slowestDocs, ...) when tracing is on
}
```

`awaitingRequestAfterRestart` is present (`true`) only on a control a `restart()` moved off its engine: it reads stopped (`completed`, CANCELLED, `'Stopped'`) until its next request starts or joins the engine of its new pipeline, and the flag tells it apart from a run that ended.

### MIME Types

The SDK does not guess MIME types from file extensions. Resolution order for uploads: explicit `mimetype` on the file object / `send()` / `pipe()` call → the browser `File.type` (`sendFiles` only) → `text/plain` for a string payload passed to `send()` → `application/octet-stream`. Always pass an explicit MIME type in Node.js, where `File.type` is usually empty.

The MIME type determines which **source lane** receives the data: `application/rocketride-question` → questions lane (the format `chat()` uses); `text/*` → text; `image/*` → image; `video/*` → video; `audio/*` → audio; others → data lane. If a pipe `open()` fails with a lane error, the source component has no lane matching your MIME type (try `text/plain` for text sources).

---

## 17. Profiling

Server-side cProfile sessions for finding where pipeline (or server) time
goes. One session at a time per target; `target` is a task token to profile
that pipeline's subprocess, or omitted/null to profile the server process.

```typescript
await client.cprofileStart(token, 'slow-parse-hunt');
// ... exercise the pipeline ...
await client.cprofileStop(token);
const report = await client.cprofileReport(token);      // full pstats text
const tree = await client.cprofileReportTree(token);    // call tree
```

- `cprofileStart(target?, session?)` — begin a session; returns status with
  session info and start time.
- `cprofileStop(target?)` — end it; returns session name and runtime.
- `cprofileStatus(target?)` — active/inactive, owner, runtime.
- `cprofileReport(target?)` — the full pstats text report of the last
  completed session.
- `cprofileReportTree(target?, maxDepth?, minPct?, includeSystem?, thread?)` —
  the call tree (defaults: depth 50, 0.1% cumtime threshold) with
  `total_time`, `total_calls` and `functions` (exact per-function totals, as
  the text report prints them; a function under several callers splits its
  numbers between its copies in the tree); raise `minPct` or lower `maxDepth` to
  shrink it. Read it top-down: the widest cumulative-time branch under the
  run loop is the slow pipeline component. Pass `thread` to get one thread's
  tree instead of all threads merged.
- `cprofileThreads(target?)` — the threads of the last session, busiest
  first: `id` (the `thread` to pass above), `name`, system thread id `tid`, `ttot`,
  `functions` and `calls`. Names are not unique; `tid` is.
- Session failures come back as data, not exceptions: `cprofileStart` while a
  session is active, and `cprofileStop` with no session (or on a
  server-process session another connection started), resolve to
  `{ status: 'error', message }`. With no completed session, `cprofileReport`
  returns a placeholder text, and `cprofileReportTree` and `cprofileThreads`
  return an `error` field. A missing `task.control` permission, or a `target`
  you may not control, rejects with an `Error`.

## 18. Exceptions

The SDK exports a typed exception hierarchy so you can catch errors at the right level of specificity. All extend the base `DAPException`, which carries the raw server response on a `dapResult: Record<string, unknown>` property. All are importable from the package root.

```
DAPException                      // base — wraps any DAP error response (.dapResult)
└─ RocketRideException            // root of all RocketRide-specific errors
   ├─ ConnectionException         // connect/transport problems, dropped connections
   │  └─ AuthenticationException  // bad API key / credentials
   ├─ PipeException               // data pipe / upload / streaming failures
   ├─ ExecutionException          // pipeline start/run/management failures
   └─ ValidationException         // invalid pipeline configuration

LoginAttemptCancelledError        // extends Error directly — control flow, not a server failure
```

Every `DAPException` also exposes the packet's structured fields, so a caller classifies a failure without matching the message (written for people, and reworded at will):

- `code?: string` — the server's machine-readable code (`TASK_NOT_REGISTERED`, `TASK_COMPLETED`, `TASK_AUTH_REQUIRED`, `NODE_NOT_ENTITLED`, `STORE_VERSION_MISMATCH` for a conditional store write or delete whose file moved on, ...).
- `hint?: string` — troubleshooting text the SDK attached for a developer.
- `missing?: readonly MissingCredential[]` — the nodes a `TASK_AUTH_REQUIRED` refusal names (read it as `err.missing ?? []`). Each: `{ node, type, label, name?, reason, level?, credentialId?, scopes?, pipe?, text }`. `name` is the connection name the node gives (absent for `no_connection_name`); `level` is whose connection the name found (`user`, `team`, `org`); `credentialId` is that connection's id, only when the person can view it; `scopes`, for `not_allowed`, is each `{ field, value }` the connection does not allow; `text` is one sentence naming the connection. The table below gives each `reason`.
- `reason?: string` — set when no node is to blame: `publisher_left` (a personal publication's unattended run whose publisher has left the organization), with an empty `missing`.
- `authUrl?: string` — the Agent Connections page; absent on a server with no public web address (`RR_APP_URL` unset), where a client opens its own connection settings instead.
- `consent?: ConsentQuestion` — on a refusal that asks for consent (§`client.consent`).
- `errors?: readonly ParamRejection[]` — the parameters a `TASK_PARAM_REJECTED` refusal names (read it as `err.errors ?? []`). Each: `{ name, reason }`. `name` is the public name the call's `params` gave it (empty when `params` as a whole is refused); `reason` names it by that name with the choices, bounds or type it takes (`"linkValidity" must be one of [300, 900, 3600]`), or says `not a parameter of this pipeline`; never the setting inside the pipeline or the value sent.

| `reason` | `text` | Fix |
|---|---|---|
| `no_connection_name` | `has no connection yet: pick one in its settings, or add one` | Add `connection: '<name>'` to the node's config |
| `name_not_found` | `no <Label> connection called "<name>" is available to you` | Add a connection of that type and name (yours, or an admin's for the team or workspace), or name one the person has |
| `connection_disabled` | `<name> (<whose>) is disabled` | Its owner enables it, or the person adds their own of that name |
| `sign_in_needed` | `<name> (<whose>) needs signing in again` | Its owner signs in again on the connection screen |
| `not_allowed` | `<name> (<whose>) does not allow <what>` | Use a value the connection allows, or its owner allows it (`credentials.update(id, { scopes })`) |
| `connection_mismatch` | `<name> (<whose>) is for the <field> "<wanted>", not "<held>"` | Name a connection for that value, or set the node to the connection's |
| `no_keyring` | `no keyring on this server` | The server cannot read connections; ask its operator |
| `unavailable` | `the node has no connection of this type in this run` | The run is another person's; its owner fixes it |
| `consent_needed` | `<name> (<whose>) has not been allowed for this agent` | Answer the question: `client.consent.answer(...)` |
| `admin_consent_needed` | `<name> (<whose>) needs an admin's approval for this agent` | `client.consent.request(...)`, or override with your own connection |

`<whose>` is `yours`, `your team's` or `the organization's`. The message reads `The pipeline needs a credential for "<node>" (<type>: <text>)`.

```typescript
import { CommandException } from 'rocketride';

try {
	await client.use({ pipeline });
} catch (err) {
	if (err instanceof CommandException && err.code === 'TASK_AUTH_REQUIRED') {
		for (const entry of err.missing ?? []) console.log(`${entry.node}: ${entry.text} [${entry.reason}]`);
		console.log('Connections:', err.authUrl ?? 'Settings > Agent Connections');
	} else throw err;
}
```

**Which methods throw what:**

- `AuthenticationException`: thrown by `login()` (and therefore `connect()`) on auth failure. In persist mode the client does **not** retry after an auth failure — fix credentials and reconnect.
- `ConnectionException`: `attach()`/`connect()` transport failures; also delivered to the `onConnectError` constructor callback (whose argument is typed `ConnectionException`).
- `PipeException`: `DataPipe.open()/write()/close()` (and therefore `send()`, `sendFiles()`, `chat()`) on server-reported pipe failures.
- `LoginAttemptCancelledError`: a `login()`/`connect()` superseded by newer intent (`reason`: `'superseded' | 'logout' | 'detached'`) — treat as control flow, not an error condition.

Catch the most specific type first, then fall back to a broader one:

```typescript
try {
	await client.connect('your-api-key');
} catch (err) {
	if (err instanceof AuthenticationException) {
		console.error('Bad credentials:', err.message);
	} else if (err instanceof RocketRideException) {
		console.error('RocketRide error:', err.message, err.dapResult);
	} else {
		throw err;
	}
}
```

---

## 19. Best Practices

1. **Use context managers** (`withConnection` or `await using`) for automatic cleanup.
2. **Keep the process alive for events.** Events arrive over the WebSocket — in Node.js the open socket keeps the event loop (and your process) alive, and `disconnect()` releases it. Do not exit or disconnect while uploads or monitored tasks are still in flight, and keep `onEvent` handlers fast and non-blocking: a long synchronous handler stalls every other message on the connection.
3. **Start long-lived pipelines once.** `use()` is expensive; for chat systems start the pipeline globally and reuse the token (`useExisting: true` reattaches) rather than start/ask/stop per question.
4. **Handle exceptions at the right level of specificity** (section 18), and treat `LoginAttemptCancelledError` as control flow.
5. **Use `addMonitor`/`removeMonitor`** for event subscriptions — they refcount across consumers and replay automatically on reconnect. Never use the deprecated `setEvents`.
6. **Enable persist mode** for long-running applications; reconnect backoff is linear-capped and auth failures stop the retry loop (surface them via `onConnectError`).
7. **Validate before executing**: `validate()` catches structural pipeline errors without burning a task start.
8. **Stream large datasets** through `pipe()` instead of one giant `send()`, bound upload concurrency with `sendFiles`'s `maxConcurrent`, and pass explicit MIME types in Node.js (there is no extension-based detection).
9. **Use `expectJson: true`** plus examples/context in AI questions for reliable data extraction.
10. **Let the server do the cron math**: render schedule previews from `deploy.preview()`, and remember a run *window* is cron (start) + ttl (duration).

## Requirements

Node.js 20+ (`engines.node: ">=20.0.0"`; `await using` / `Symbol.asyncDispose` require TypeScript 5.2+), a WebSocket connection to a RocketRide DAP server, and a valid API key.

## License

MIT
