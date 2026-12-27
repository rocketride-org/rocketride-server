/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Type definitions for RocketRide client configuration and DAP communication.
 *
 * This module defines the core types used for client-server communication
 * including DAP messages, callbacks, configuration options, and transport interfaces.
 */

import { ConnectionException } from '../exceptions/index.js';
import type { ConnectionUse } from './deploy.js';

/**
 * Stack trace information for errors.
 *
 * Carries source-location metadata returned by the server when a server-side
 * error includes a traceback, enabling developers to pinpoint the failure
 * inside pipeline node code.
 */
export interface TraceInfo {
	/** File path where the error occurred */
	file: string;

	/** Line number where the error occurred */
	lineno: number;
}

/**
 * A single DAP (Debug Adapter Protocol) message exchanged between the client
 * and the RocketRide server.
 *
 * All communication on the WebSocket uses this envelope. The `type` field
 * discriminates between the three roles a message can play:
 * - `request`  — client → server command invocation
 * - `response` — server → client result for a prior request
 * - `event`    — server → client unsolicited notification
 */
export interface DAPMessage {
	/** Message type: request from client, response from server, or event notification */
	type: 'request' | 'response' | 'event';

	/** Unique sequence number for message correlation and ordering */
	seq: number;

	/** Command name for requests (e.g., 'execute', 'terminate', 'rrext_ping') */
	command?: string;

	/** Command arguments and parameters */
	arguments?: Record<string, unknown>;

	/** Response body containing results and data */
	body?: Record<string, unknown>;

	/** Success flag for responses - true if operation succeeded */
	success?: boolean;

	/** Error or status message */
	message?: string;

	/** Sequence number of the request this response corresponds to */
	request_seq?: number;

	/** Event type name for event messages */
	event?: string;

	/** Task or pipeline token for operation context */
	token?: string;

	/** Binary or text data payload */
	data?: Uint8Array | string;

	/** Stack trace information for errors */
	trace?: TraceInfo;
}

/**
 * Callback functions for transport layer events and debugging.
 *
 * These callbacks provide hooks for monitoring transport activity,
 * debugging protocol messages, and handling connection lifecycle events.
 */
export interface TransportCallbacks {
	/** Called when debug messages are generated */
	onDebugMessage?: (message: string) => void;

	/** Called when protocol messages are sent/received for debugging */
	onDebugProtocol?: (message: string) => void;

	/** Called when a message is received from the server */
	onReceive?: (message: DAPMessage) => Promise<void>;

	/** Called when connection is established */
	onConnected?: (connectionInfo?: string) => Promise<void>;

	/** Called when connection is lost or closed */
	onDisconnected?: (reason?: string, hasError?: boolean) => Promise<void>;
}

/**
 * Connection configuration for establishing server connections.
 */
export interface ConnectionInfo {
	/** Server URI (WebSocket endpoint) */
	uri: string;

	/** Authentication token or API key */
	auth?: string;
}

/**
 * Callback function for handling real-time events from the server.
 *
 * Events include pipeline status updates, processing progress,
 * error notifications, and system alerts.
 */
export type EventCallback = (event: DAPMessage) => Promise<void>;

/**
 * Callback function for connection establishment events.
 *
 * Invoked once the WebSocket is open AND the server has confirmed the
 * authentication handshake. `connectionInfo` is an optional human-readable
 * string describing the remote endpoint.
 */
export type ConnectCallback = (connectionInfo?: string) => Promise<void>;

/**
 * Callback function for disconnection events.
 *
 * Invoked whenever the connection closes, whether gracefully or due to an
 * error. `reason` is a human-readable description and `hasError` is true
 * when the closure was caused by an error rather than a clean shutdown.
 */
export type DisconnectCallback = (reason?: string, hasError?: boolean) => Promise<void>;

/**
 * Callback when a connection attempt fails (e.g. auth or pipeline not ready).
 * Used in persist mode to inform the UI while the client keeps retrying.
 *
 * The callback receives a `ConnectionException` (rather than a generic Error)
 * so the caller can inspect structured error details such as status codes
 * returned by the server.
 */
export type ConnectErrorCallback = (error: ConnectionException) => void | Promise<void>;

/**
 * Configuration options for creating an RocketRideClient instance.
 *
 * Provides connection settings, authentication, and event handling
 * configuration for establishing and managing server connections.
 */
export interface RocketRideClientConfig {
	/** API authentication key or token */
	auth?: string;

	/** Server URI (will be converted to WebSocket URI automatically) */
	uri?: string;

	/**
	 * Environment variables dictionary for the client's own connection
	 * (`ROCKETRIDE_URI`, `ROCKETRIDE_APIKEY`); nothing from it is sent to a run.
	 * If provided, it is copied and used instead of process.env. If omitted in
	 * Node.js, string values are copied from process.env. The SDK does not load .env files.
	 */
	env?: Record<string, string>;

	/** Called for events owned by the current transport epoch; stale async event publication is suppressed. */
	onEvent?: EventCallback;

	/** Called once after an accepted authentication and best-effort monitor restoration completes. */
	onConnected?: ConnectCallback;

	/** Called at most once for an accepted generation that previously published onConnected. */
	onDisconnected?: DisconnectCallback;

	/** Called for each accepted automatic reconnect failure; foreground methods reject their own promises. */
	onConnectError?: ConnectErrorCallback;

	/** Optional function to output a credential-redacted protocol message. */
	onProtocolMessage?: (message: string) => void;

	/** Optional function to output a debug message */
	onDebugMessage?: (message: string) => void;

	/**
	 * Open a public (unauthenticated) connection.
	 * Only ``rrext_public_*`` commands may be sent. The connection is
	 * permanently public — call connect() on a separate client to authenticate.
	 */
	public?: boolean;

	/** Maintain the connection */
	persist?: boolean;

	/** Default timeout in ms for individual requests. Default: no timeout. */
	requestTimeout?: number;

	/**
	 * @deprecated Accepted for backward compatibility but currently ignored;
	 * persistent retry continues until stopped.
	 */
	maxRetryTime?: number;

	/** Custom WebSocket path override (default: '/task/service'). Use '/models' for the model server. */
	wsPath?: string;

	/** Client module name for debugging and identification */
	module?: string;

	/** Friendly client name sent during auth (e.g. "VS Code", "Cursor") */
	clientName?: string;

	/** Client version sent during auth (e.g. "0.9.4") */
	clientVersion?: string;

	/**
	 * Optional trace callback invoked at the start and end of every `call()`.
	 * Credential-bearing fields are redacted from the callback copy. Use for
	 * logging, debugging, or telemetry.
	 *
	 * @param traceType - 0 = request (before send), 1 = success (response), 2 = error
	 * @param payload   - The trace data: command, args, and (for success/error) the result or error message.
	 */
	onTrace?: (traceType: TraceType, message: DAPMessage) => void;
}

// =============================================================================
// TRACE TYPES
// =============================================================================

/** Discriminator for the three trace event types. */
export enum TraceType {
	/** Emitted before the DAP request is sent. */
	Request = 0,
	/** Emitted when the DAP request succeeds. */
	Success = 1,
	/** Emitted when the DAP request fails. */
	Error = 2,
}

// =============================================================================
// CONNECT RESULT TYPES
// =============================================================================

/**
 * Describes a team within an organisation that the authenticated user belongs to.
 *
 * Teams are the finest-grained unit of access control. Each team carries a set
 * of permission strings that govern which server operations are available to
 * members of that team.
 */
export interface TeamInfo {
	/** Unique identifier of the team (UUID or short slug) */
	id: string;

	/** Display name of the team shown in dashboards and logs */
	name: string;

	/**
	 * Permission strings granted to this team.
	 * Examples: `'task.execute'`, `'task.monitor'`, `'store.read'`.
	 */
	permissions: string[];

	/**
	 * The team's audience as the server composes it (`=team/<tid>`): what a
	 * deploy verb's `teamId` takes for this team. Pass it unchanged; never
	 * build or parse one.
	 */
	audience?: string;
}

/**
 * Describes the organisation the authenticated user belongs to.
 *
 * Organisations group users and teams for billing and access management.
 * Each user belongs to exactly one organisation, which carries its own
 * permission set at the organisation level plus a list of contained teams.
 */
export interface OrgInfo {
	/** Unique identifier of the organisation (UUID or short slug) */
	id: string;

	/** Display name of the organisation */
	name: string;

	/**
	 * Public developer slug — the organisation's app publisher identity, the
	 * first segment of app linkage names ('<developerId>.<appName>').
	 * Null/absent until the organisation registers as a marketplace developer
	 * (and always absent on OSS servers).
	 */
	developerId?: string | null;

	/**
	 * Organisation-level permission strings granted to the authenticated user.
	 * These apply across all teams within the organisation.
	 */
	permissions: string[];

	/**
	 * Teams within this organisation that the user is a member of.
	 * Each entry includes team-scoped permissions.
	 */
	teams: TeamInfo[];

	/**
	 * The org rung's audience as the server composes it (`=org/<oid>`): the
	 * target to pass back unchanged to publish to the organisation (org
	 * admins only). Never parse it.
	 */
	audience?: string;

	/**
	 * Id of the organisation's default development team — the team invites
	 * pre-select for new members. Null/absent when the organisation has none.
	 */
	defaultDevTeamId?: string | null;

	/**
	 * True when the authenticated user is the organisation's only active
	 * admin. Leaving is refused until another member is promoted. Absent on
	 * OSS servers and on task-scoped synthetic organisations.
	 */
	isLastAdmin?: boolean;
}

/** One app in a Desktop group. `by`: who put it there ('me', 'team:<id>', 'org'); an app can carry several. */
export interface DesktopGroupApp {
	id: string;
	by: string[];
}

/** One Desktop group. The first group of a layout has id 'mine'. */
export interface DesktopGroup {
	id: string;
	name: string;
	collapsed: boolean;
	apps: DesktopGroupApp[];
}

/** The person's Desktop groups in the active organization. Pass `rev` back to `account.setDesktop()`. */
export interface DesktopLayout {
	version: 1;
	rev: number;
	groups: DesktopGroup[];
	/** Set when team and workspace apps arrive by push; a Remove on their tiles then sticks. */
	push?: boolean;
}

/**
 * Full identity and authorisation payload returned by the server after a
 * successful authentication handshake (`auth` command).
 *
 * The client caches this object and re-emits it whenever the server pushes
 * an `apaext_account` event (e.g. after a plan change). The `userToken`
 * field is used for subsequent reconnects in persist mode.
 */
export interface ConnectResult {
	/**
	 * Short-lived RocketRide session token (`rr_…`) that can be replayed on
	 * reconnect without requiring the original API key or PKCE exchange again.
	 */
	userToken: string;

	/** Unique identifier of the authenticated user (UUID) */
	userId: string;

	/** Full display name of the user (e.g. "Jane Smith") */
	displayName: string;

	/** User's given (first) name */
	givenName: string;

	/** User's family (last) name */
	familyName: string;

	/** Username / login handle (not necessarily unique across providers) */
	preferredUsername: string;

	/** Primary email address of the user */
	email: string;

	/** Whether the email address has been verified by the identity provider */
	emailVerified: boolean;

	/** Primary phone number of the user (E.164 format where available) */
	phoneNumber: string;

	/** Whether the phone number has been verified by the identity provider */
	phoneNumberVerified: boolean;

	/** BCP-47 locale tag (e.g. "en-US") representing the user's preferred locale */
	locale: string;

	/**
	 * ID of the user's HOME team (the first of `teamOrder`). It carries NO
	 * authorization meaning: it is the billing and environment-layer context
	 * for pipelines you send and for `@me` publishes. Team-scoped operations always name
	 * their team explicitly — there is no default-team fallback.
	 */
	devTeam: string;

	/**
	 * The user's TEAM ORDER in the active organization: `@team` name
	 * resolution walks it first to last, the first team is the home team.
	 * `account.setTeamOrder()` reorders it. Optional on the type only because
	 * the frozen 1.x contract floors predate it; every current server sends it.
	 */
	teamOrder?: string[];

	/**
	 * The organisation the authenticated user belongs to, with its own
	 * permission set and nested team memberships.  Null when the user
	 * has no org membership.
	 */
	organization: OrgInfo | null;

	/**
	 * Apps on the user's desktop with ``appStatus`` and ``onDesktop``.
	 * OSS: all apps with ``appStatus: "free"``, ``onDesktop: true``.
	 * SaaS: populated from the ``app_users`` table, enriched with billing info.
	 */
	apps: AppManifestEntry[];

	/**
	 * Server capability tags describing the account provider in use.
	 * OSS servers report `['oss']`; SaaS servers report `['saas']`.
	 */
	capabilities: string[];

	/**
	 * Version string of the server that handled the auth handshake.
	 * Sent by newer servers alongside the identity payload; older servers
	 * omit it, hence optional.
	 */
	serverVersion?: string;

	/**
	 * Platform-level permission strings (e.g. ``['sys.admin']``).
	 * Set manually in the database, never via API.
	 */
	sysPermissions?: string[];

	/**
	 * The API key's task-address scope: patterns (`developerId.pipelineId.source`
	 * or `developerId.pipelineId.*`) the key may send to; null/absent for an
	 * unscoped key. Enforced server-side where a task address is resolved.
	 */
	endpoints?: string[] | null;

	/**
	 * What this server does beyond the wire protocol's base, by name; absent
	 * from a server that names none. `'process'`: a whole small request runs
	 * in one frame, and a request's SSE events reach the connection that
	 * opened it with no subscription.
	 */
	serverFeatures?: string[];

	/** Credit wallet balance snapshot — resource→balance pairs. */
	credits?: Record<string, unknown>;

	/**
	 * The org's platform plan: `appId` is the app that sells the plans, `status`
	 * the subscription's status or `''` when the org has no plan, `plan` the
	 * plan's name or null. Absent from a server that sells no plans (open
	 * source): nothing is gated on a plan there.
	 */
	platformPlan?: {
		appId: string;
		status: string;
		plan: string | null;
		/** The plan's token allowance for the current period, when the plan has one; `interval` says how often a held plan's tokens come. */
		allowance?: { tokens: number; periodStart: string | null; periodDays: number; interval?: 'month' | 'year' | null } | null;
	};

	/**
	 * The person's Desktop groups. Absent from a server that does not store
	 * groups (open source): draw today's grid.
	 */
	desktopLayout?: DesktopLayout;

	/**
	 * True when the user is authenticated but not yet granted full app access.
	 * The shell should show a waitlist page instead of the main workspace.
	 */
	waitlisted?: boolean;

	/**
	 * Whether this authentication created the account: true or false when the
	 * server's account provider knows (its upsert reported it), null when it
	 * does not, absent on servers that predate the field.
	 */
	isNewUser?: boolean | null;

	/**
	 * All org memberships the user has (for the org switcher UI).
	 * Only present in profile responses, not in the auth handshake.
	 */
	memberships?: OrgInfo[];

	/**
	 * The ID of the user's currently active (default) organization.
	 * Only present in profile responses.
	 */
	defaultOrgId?: string;
}

/**
 * A single app entry in the server-provided manifest.
 *
 * Same shape as the build-time apps.json entries, extended with
 * optional pricing and visibility metadata for SaaS deployments.
 */
export interface AppManifestEntry {
	/** Unique app identifier (e.g. "rocketride.pipeBuilder"). */
	id: string;

	/** Module Federation remote name (e.g. "rocketride_pipeBuilder"). */
	moduleId: string;

	/** Human-readable app name. */
	name: string;

	/** Short description of the app. */
	description?: string;

	/** URL path to the app's icon (e.g. "/apps/rocket-ui/icon.svg"). */
	icon?: string;

	/** Category tags for filtering (e.g. ["pipelines", "ai"]). */
	categories?: string[];

	/** App-specific setting definitions. */
	settings?: unknown[];

	/**
	 * URL to the app's Module Federation remote entry file — present ONLY
	 * for dev-overlay entries (a localhost dev server is not constructible
	 * from a number). Published versions carry `registryVersion` instead and
	 * clients construct `/apps/<appId>/v<N>/remoteEntry.js` themselves.
	 */
	entry?: string;

	/** Registry version number the entry resolves to (the scope-walk winner). */
	registryVersion?: number;

	/** App version string (semver). */
	version?: string;

	/** Visibility scope: "public", "org", "team", or "user". */
	ownerType?: string;

	/** Whether the app UI requires authentication to render. Default true. */
	authenticated?: boolean;

	/** Whether to show the header bar when this app is active. Default true. */
	showHeader?: boolean;

	/** Whether to show the status bar when this app is active. Default true. */
	showStatusBar?: boolean;

	/** Whether the app is visible to unauthenticated users. Default true. */
	public?: boolean;

	/** Stripe product ID (SaaS paid apps only). */
	stripeProductId?: string;

	/** Available pricing tiers (SaaS paid apps only). */
	stripePrices?: StripePriceEntry[];

	/** App lifecycle status: 'auth' | 'free' | 'unsubscribed' | 'subscribed' | 'trialing' | 'past_due' | 'canceled'. */
	appStatus?: string;

	/** Whether this app is on the user's desktop. */
	onDesktop?: boolean;

	/** Total seats on the subscription (only for subscribed paid apps). */
	seats?: number;

	/** Seats currently occupied in this org (only for subscribed paid apps). */
	seatsUsed?: number;

	/** Feature flags enabled by the subscribed plan (only for subscribed paid apps). */
	features?: string[];

	/**
	 * The app's settings contribution, in the VS Code `contributes.configuration`
	 * shape (`{ title, properties }`): a permission-gated desktop app, which
	 * never appears in the public probe, still delivers its settings schema.
	 */
	configuration?: { title?: string; properties: Record<string, unknown> };

	/** `'pipe'` on an agent entry: a published pipeline in the catalog or on the desktop. Absent on an app. */
	kind?: 'app' | 'pipe';

	/** An agent entry's address `developerId.pipeId`; `id` carries the same name. Absent on an app. */
	pipe?: string;

	/**
	 * The app an agent entry opens, bound to it with `?pipe=<address>`;
	 * `moduleId` is that app's module. Absent on an app.
	 */
	hostAppId?: string;

	/** The publisher's developer id, derived by the server from the id's namespace (`acme` for `acme.reports`); never authored. */
	publisher?: string;

	/** The publishing organization's display name, how a person is shown who published it. Absent when the organization has no name on record or the server could not read it: show `publisher` then. */
	publisherName?: string;

	/** URL of the version's readme (`/apps/<id>/v<N>/...`, `/pipelines/<id>/v<N>/...` for an agent). Absent when the manifest declares none. */
	readme?: string;

	/** The shell editions the app serves (`'saas'`, `'oss'`, `'vscode'`). Null or absent: every shell. */
	shells?: string[] | null;

	/**
	 * The app's monetization model: `'free'`, `'paywall'` or `'subscription'`
	 * (absent = free). Distinct from `appStatus`, which is this account's
	 * relationship to it.
	 */
	mode?: string;

	/** The platform permissions a caller must hold, all of them, to be served the app (SaaS enforces them; empty = none). */
	requiredPermissions?: string[];

	/** The rung whose publication answers the caller: `'personal'`, `'team'`, `'org'` or `'public'`. */
	rung?: string;

	/** The answering team's id on a `'team'` rung entry. Absent on every other rung. */
	teamId?: string;

	/** An agent entry's one-line pitch from its store block. Absent on an app. */
	tagline?: string;

	/** An agent entry's search tags from its store block. Absent on an app. */
	tags?: string[];

	/** An agent entry's links from its store block, label to URL. Absent on an app. */
	links?: Record<string, string>;

	/** The source an agent entry's address names when it names none. Absent on an app. */
	defaultSource?: string;

	/**
	 * What the entry's version uses: one entry per node of its pipelines that
	 * takes a connection (an app's carry `pipe`). Absent for a version that
	 * records nothing: read that as "not recorded", never as "uses nothing".
	 */
	uses?: ConnectionUse[];
}

/**
 * A Stripe pricing tier for a paid app.
 */
export interface StripePriceEntry {
	/** Stripe price ID (price_*). */
	priceId: string;

	/** Human-readable label (e.g. "Monthly"). */
	nickname: string;

	/** Price in smallest currency unit (cents). */
	amountCents: number;

	/** ISO 4217 currency code (e.g. "usd"). */
	currency: string;

	/** Billing interval: "month", "year", or "one_time". */
	interval: string;
}

/**
 * Server metadata returned by the pre-auth info probe.
 *
 * Obtained via {@link RocketRideClient.getServerInfo} which sends an
 * `rrext_public_probe` command on a public connection. The server
 * responds without requiring credentials.
 */
export interface ServerInfoResult {
	/** Server engine version string. */
	version: string;

	/** Capability tags: `['oss']` for open-source, `['saas']` for cloud. */
	capabilities: string[];

	/** Server platform (e.g. `'linux'`, `'win32'`, `'darwin'`). */
	platform?: string;

	/**
	 * Public apps visible without authentication.
	 *
	 * Returned by the pre-auth probe so the shell can render
	 * public apps (e.g. landing page) before login.
	 */
	apps?: AppManifestEntry[];

	/**
	 * Stripe publishable key (`pk_*`) configured on this server.
	 *
	 * Lets clients initialise Stripe Elements with the key matching the
	 * server's Stripe account (test vs live) instead of a build-time value.
	 * Absent on servers without billing (OSS).
	 */
	stripePublishableKey?: string;

	/**
	 * PostHog project token (`phc_*`) configured on this server.
	 *
	 * Lets the shell initialise product telemetry with the key matching
	 * this environment instead of a build-time value; apps never carry a
	 * key at all. Absent on servers without telemetry (OSS) — telemetry is
	 * then structurally off. Always accompanied by {@link ServerInfoResult.posthogHost}.
	 */
	posthogPublishableKey?: string;

	/**
	 * The analytics ingestion address telemetry requests go to.
	 *
	 * Present exactly when {@link ServerInfoResult.posthogPublishableKey}
	 * is: the server serves neither unless the operator configured both,
	 * so a self-hosted engine never sends its users' events to a host it
	 * did not choose.
	 */
	posthogHost?: string;

	/**
	 * The server's public addresses, RESOLVED to absolute URLs.
	 *
	 * `getServerInfo` substitutes the server's `'origin'` sentinel ("the
	 * address you probed me at") with the probed URI before returning, and
	 * manufactures the block when probing a pre-endpoints server — so
	 * consumers ALWAYS receive both keys as absolute URLs and never branch
	 * on presence. `api` is where clients open the WebSocket; `ui` is the
	 * environment's public web address (browser links, OAuth returns).
	 * They differ only on split deployments (e.g. CDN-served UI).
	 */
	endpoints: {
		/** Absolute URL clients connect the DAP WebSocket to. */
		api: string;
		/** Absolute URL of the environment's web UI. */
		ui: string;
	};

	/**
	 * The engine's build, whole, as the server reports it.
	 *
	 * The probe's `version` on the wire is this object — `rocketlib.getVersion()`
	 * returns the version string, the build's hash and its stamp — and
	 * {@link ServerInfoResult.version} above is its `version` member, the string
	 * every released SDK has declared. This carries the rest for callers who
	 * want it.
	 *
	 * Absent when the server sends a plain version string instead of the
	 * object, which is what an older server does.
	 */
	build?: {
		/** The engine's version, the same string as {@link ServerInfoResult.version}. */
		version: string;
		/** The build's hash. */
		hash: string;
		/** The build's stamp. */
		stamp: string;
	};
}
