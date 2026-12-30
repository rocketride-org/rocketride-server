// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

import type { AppListing, AppListingPatch } from 'rocketride/app-pack';
import type { IPublishCheckHost } from '../../components/deploy/publishCheckHost';


// =============================================================================
// APP BUILDER — SHARED TYPES + THE HOST CONTRACT
// =============================================================================

/**
 * Types for the App Builder view layer (`shared/tools/appdev`).
 *
 * The module owns the App Builder's ENTIRE view surface — DASHBOARD |
 * DESIGN | STORE | DEPLOY views, their pane state, forms, and lists. A host
 * integrates it in exactly one of two ways:
 *
 *  1. DIRECT MOUNT — rocket-ui renders `<AppBuilderScreen host={adapter}>`
 *     where the adapter wraps the live client (useShellConnection).
 *  2. BRIDGE — the VSCode `page-app` webview renders the SAME screen where
 *     the adapter routes every accessor/action over useMessaging to the
 *     extension host.
 *
 * Components here never import a client, ConnectionManager, or vscode API —
 * `IAppBuilderHost` is the single seam. Loaders the host does not implement
 * yet render as teaching empty states, so the screen is shippable before
 * every platform capability lands.
 */

// =============================================================================
// APP IDENTITY + STATUS
// =============================================================================

/**
 * App lifecycle badge vocabulary (the mockup's exact set): `local` = bound
 * folder with no server record, `dev` = live dev-overlay entry, then the
 * marketplace lifecycle. `pending` renders as "in review"; `live` is the
 * display state for an approved app with an active public version.
 */
export type AppStatus = 'local' | 'dev' | 'draft' | 'pending' | 'approved' | 'rejected' | 'live';

/** The app the screen is showing — header + trailing-note facts. */
export interface AppSummary {
	/** App id (e.g. "acme.brandy") — the appManifest.id binding key. */
	id: string;
	/** MF container name (dots → underscores). */
	moduleId: string;
	/** Display name. */
	name: string;
	/** Current working version label (e.g. "0.5.0-rc.1"), if known. */
	version?: string;
	/** Lifecycle badge state. */
	status: AppStatus;
	/** Short description (Store listing seed). */
	description?: string;
}

// =============================================================================
// DEPLOY — versions + rungs
// =============================================================================

/** The rungs of the publish ladder: @me (personal), @team, @org (every
 * member's desktop, published by org admins), @public. */
export type RungKind = 'personal' | 'team' | 'org' | 'public';

/** One immutable published version, as rendered on the version rail. */
export interface AppVersionInfo {
	/** Registry version int — THE wire identity (unique, immutable); every
	 * action addresses versions by this, never by the display semver. */
	registryVersion: number;
	/** The app's semver from the package.json top level (display only —
	 * may repeat across deploys, and is '' on legacy rows). */
	version: string;
	/** Publisher display name (denormalized, like deploy-panel). */
	author: string;
	/** Unix seconds of the publish. */
	publishedAt: number;
	/** Content hash (rendered truncated), when known. */
	sha?: string;
	/** Commit-style publish message. */
	message?: string;
	/** Rungs this version is currently pinned to (chip row). */
	rungs: RungKind[];
	/** The deployment's per-version review state: private (draft, internally
	 * publishable), submit (in review), ready (approved for the store),
	 * rejected, or failed. */
	state?: 'private' | 'submit' | 'ready' | 'rejected' | 'failed';
	/** SERVER build status of the version — a separate axis from the review
	 * state: '' or 'ok' = servable bytes exist, 'failed' = the build broke
	 * (the version can never serve), anything else is an in-flight ticker
	 * word ('queued', 'building', ...). A 'private' review state says
	 * nothing about servability — this does. */
	buildStatus?: string;
	/** Whether `deploy delete` would take this version right now: no rung
	 * pins it, it is not in review, its build is not queued/running. The
	 * server's own check, carried on every rail row; the card shows its
	 * delete mark only when true (no greyed control, decided 2026-11-16). */
	deletable?: boolean;
}

/** One row of the "Where this app is live" reverse index. */
export interface RungPin {
	/** Which rung. */
	rung: RungKind;
	/** Row label ("Personal", "Team", "Org", "Public"). */
	label: string;
	/** Mono handle as the server composed it for this reader ('@me',
	 * '@<team>', '=team/<tid>', '@public') — display only. */
	handle: string;
	/** The pin's audience exactly as the server sent it ('=user/<uid>',
	 * '=team/<tid>', '@public') — the wire target for publish/remove verbs,
	 * passed back unchanged and parsed by no one (plan 2.5). */
	target: string;
	/** Pinned registry version int (the wire identity). */
	registryVersion: number;
	/** Pinned version label. */
	version: string;
	/** Rung state — internal rungs are enabled; public is approved/pending. */
	state: 'enabled' | 'approved' | 'pending';
	/** Audience line ("on your desktop", "3 testers", "listed"). */
	audience: string;
	/** Unix seconds of the pin move. */
	deployedAt?: number;
	/** A version awaiting review on this rung (public only), if any. */
	pendingVersion?: string;
	/** Whether a browser in this audience is actually served the pinned
	 * version right now — the server's own serving gate. Absent from older
	 * servers (the views then keep the review-gate wording). */
	serving?: boolean;
	/** Why the audience is not served ('' when serving): 'disabled',
	 * 'building', 'build-failed', 'failed', 'in-review', 'rejected',
	 * 'not-approved'. */
	reason?: string;
	/** True on the one pin the caller's own published resolution picks. */
	servesYou?: boolean;
}

// =============================================================================
// STORE — listing, pre-flight, review
// =============================================================================

// BillingPlan is the SDK's (rocketride/app-pack): the appManifest shape has
// ONE owner, and the extension/CLI read listings through the same type.
export type { BillingPlan } from 'rocketride/app-pack';

/**
 * The editable app-manifest draft — a direct projection of the app's
 * `package.json` appManifest. package.json is the storage: loading reads
 * it, saving writes it back. The PACKAGE tab edits the identity/packaging
 * fields (name, description, icon, readme, include); the STORE tab edits
 * the commerce fields (mode, billing.plans) — one draft, disjoint editors.
 */
// The editable app-manifest draft IS the SDK's listing projection — one
// shape, one owner (rocketride/app-pack reads and writes package.json's
// appManifest). The tool-side name survives for its many consumers.
export type ListingDraft = AppListing;
/** What one save carries: the subset of listing fields the saving pane owns
 * (Store: mode + plans; Package: name, description, packaging fields). */
export type ListingPatch = AppListingPatch;

/** One pre-flight readiness check row. */
export interface PreflightCheck {
	/** Stable id ("manifest", "appid", "name", "icon", "readme", "include", "env-files", "desc", "pricing"). */
	id: string;
	/** Check outcome. */
	state: 'pass' | 'warn' | 'fail';
	/** Row label. */
	label: string;
	/** Supporting note ("2 include paths resolve"). */
	note?: string;
	/** Which bar the check belongs to: 'package' = complete/buildable app
	 * (the personal-publish bar, PACKAGE tab); 'store' = additional store
	 * submission requirements (STORE tab). Absent = 'package'. */
	tier?: 'package' | 'store';
}


// =============================================================================
// DASHBOARD — history stream + review thread
// =============================================================================

/**
 * One row of the app's deployment history — the audit stream and the review
 * thread in one. Machine rows (deploy, publish, review verdicts) and human
 * 'reply' rows ride the same append-only stream; the Dashboard paints replies
 * as chat bubbles and review transitions as system lines, so this type keeps
 * the SEMANTIC fields (action, side) rather than pre-rendered strings — the
 * one deliberate departure from the {@link ReviewTimelineItem} idiom.
 */
export interface AppHistoryEntry {
	/** Stable append-order key — the row identity (oldest first as loaded). */
	seq: number;
	/** Unix timestamp (seconds). */
	at: number;
	/** Machine action ('publish', 'deploy', 'request', 'approved', ...) or the human row 'reply'. */
	action: string;
	/** Registry version the row refers to (absent on thread-only rows). */
	version?: number;
	/** Denormalized actor record. */
	actor?: { userId?: string; display?: string; email?: string };
	/** Row payload — self-describing by contract (the stream renders without
	 * a second lookup). Human 'reply' rows carry {side, message}. Audience
	 * rows (publish binds, removed/disabled/enabled) carry {audience} with
	 * the server-dereferenced display facts (name, handle); a repoint adds
	 * previousVersion (the version it moved OFF of). A 'publish' row WITHOUT
	 * an audience is the registry write — the DEPLOY, per the settled
	 * vocabulary — and rides the developer's deploy comment. Review
	 * transitions carry both endpoints {from, to}. */
	data?: {
		side?: 'admin' | 'developer';
		message?: string;
		audience?: { type?: string; id?: string; name?: string; handle?: string };
		previousVersion?: number;
		comment?: string;
		from?: string;
		to?: string;
	};
}

// =============================================================================
// DEVELOP — event / console / error feeds
// =============================================================================

/** One shell/platform event row in the Events pane. */
export interface AppEventRow {
	/** Rendered time ("09:12:11"). */
	time: string;
	/** Event name ("shell:manifestRefresh"). */
	name: string;
	/** Compact payload rendering. */
	payload?: string;
}

/** One console line in the Console pane. */
export interface ConsoleRow {
	/** Rendered time. */
	time: string;
	/** Console level. */
	level: 'log' | 'warn' | 'error';
	/** Line text. */
	text: string;
}

/** One error row in the Errors pane. */
export interface AppErrorRow {
	/** Rendered time. */
	time: string;
	/** Error message. */
	message: string;
	/** Offending source location ("src/Dashboard.tsx:42"), when known. */
	source?: string;
}

/** Watch/build state for the DEV badge over the preview. */
export interface WatchStatus {
	/** Watch state word. `held`: nothing was built because the preview waits for the user's approval (Approve and run). */
	state: 'idle' | 'installing' | 'building' | 'ok' | 'held' | 'error';
	/** Last build duration in ms, when known. */
	durationMs?: number;
	/** Where the dev bundle is served from ("localhost:3011"). */
	target?: string;
	/**
	 * WHY the state is 'error', human-readable ("Not connected to a
	 * RocketRide server — ...", the failing pnpm line, ...). Every error
	 * producer must supply one: "see the log" is not an error message.
	 * For 'held', what the preview waits for.
	 */
	reason?: string;
}

/** What a place shows while the agent uses its own copy of an app. */
export interface AgentWatching {
	/** The app's display name. */
	readonly appName: string;
	/** The copy's own shape, width over height, for a place that fits its stage to it. */
	readonly aspect: number;
}

/**
 * One place in the builder that can show the agent's copy of an app while the agent uses it: the Design
 * preview area of an app, or a chat's live view. The host decides what shows where; the place lends an
 * element, draws its label, and takes the clicks (the copy drawn over it takes none).
 */
export interface AgentWatchPlace {
	/** Hears every change to what this place shows. Returns unsubscribe. */
	subscribe(listener: () => void): () => void;
	/** What to show here now, or null for nothing. The same object while unchanged (useSyncExternalStore). */
	watching(): AgentWatching | null;
	/** Lends the element the copy is drawn over; the host follows its size and position. Returns unregister. */
	register(el: HTMLElement): () => void;
	/** "Back to your preview": stops showing the current copy here for the rest of the agent's turn. */
	dismiss(): void;
}

/** One server build-status ticker word for a version ('' = clear). */
export interface BuildStatusTick {
	/** The registry version the word belongs to. */
	version?: number;
	/** The display word, rendered verbatim; '' clears the card text. */
	status: string;
}

// =============================================================================
// THE HOST CONTRACT
// =============================================================================

/** What the hosting surface can do — selects per-host affordances. */
export interface AppBuilderCapabilities {
	/** VSCode only: files are native — show the native-files strip. */
	hasNativeFiles: boolean;
	/** Debug affordance: VSCode launches a browser via F5; the web host opens the preview in a new tab. */
	canDebug: boolean;
	/**
	 * The server runs the review ladder (SaaS): submit/withdraw gate the
	 * public rung. False on OSS servers — @public publishes directly.
	 */
	hasReviewLadder: boolean;
}

/**
 * The single seam between the shared App Builder views and a host.
 *
 * Everything is data accessors + action callbacks — no React, no client,
 * no transport. Optional members are capabilities the host has not wired
 * yet; the views render teaching empty states in their place.
 */
export interface IAppBuilderHost {
	/** Host affordances (fixed per host, read once). */
	capabilities: AppBuilderCapabilities;

	// ── Develop ──────────────────────────────────────────────────────────
	/** Subscribe to shell/platform events for the Events pane. Returns unsubscribe. */
	subscribeEvents?: (listener: (row: AppEventRow) => void) => () => void;
	/** Subscribe to app console output for the Console pane. Returns unsubscribe. */
	subscribeConsole?: (listener: (row: ConsoleRow) => void) => () => void;
	/** Subscribe to app errors for the Errors pane. Returns unsubscribe. */
	subscribeErrors?: (listener: (row: AppErrorRow) => void) => () => void;
	/** Subscribe to watch/build status for the DEV badge. Returns unsubscribe. */
	subscribeWatch?: (listener: (status: WatchStatus) => void) => () => void;
	/**
	 * Subscribe to the SERVER build-status ticker (apaevt_build_status): one
	 * short display word per build-lifecycle transition of this app's
	 * versions — 'uploaded', 'preparing', 'installing', 'checking',
	 * 'building', 'publishing', 'failed', 'queued' — rendered verbatim
	 * beside the version card's state badge; '' clears it (the success
	 * terminal). A late subscriber replays the latest word per version.
	 * Returns unsubscribe.
	 */
	subscribeBuildStatus?: (listener: (tick: BuildStatusTick) => void) => () => void;
	/**
	 * Subscribe to deployment changes of this app (apaevt_deploy: a build
	 * landed, or anyone in the org published, disabled, or removed a binding)
	 * — a re-fetch signal only, no payload. Returns unsubscribe.
	 */
	subscribeDeployChanged?: (listener: () => void) => () => void;
	/** Reload the preview surface. */
	reloadPreview?: () => void;
	/** The agent's copy of this app, shown over the Design preview while the agent uses it. Absent: nothing shows. */
	agentWatch?: AgentWatchPlace;
	/**
	 * Toggle session inheritance for the preview (the "Inherit Auth"
	 * checkbox). Inheriting hands the HOST's signed-in session to the
	 * preview shell; not inheriting clears it so the preview runs its own
	 * OAuth cycle. Presence renders the checkbox.
	 */
	setInheritAuth?: (inherit: boolean) => void;
	/** Set the preview theme. */
	setPreviewTheme?: (theme: 'light' | 'dark') => void;
	/** Launch the external-browser debug session (capabilities.canDebug). */
	debug?: () => void;
	/** Reveal the app's folder in the native explorer (hasNativeFiles). */
	revealFiles?: () => void;
	/** The preview URL to display in the toolbar (informational). */
	getPreviewUrl?: () => string;
	/**
	 * Read a persisted App Builder UI preference (preview layout, device
	 * resolutions, zoom, Inherit Auth…) from the host's per-workspace
	 * storage. Must be synchronous — the host loads its bag before the
	 * views mount (VSCode: workspaceState delivered with appdev:init).
	 * undefined = never persisted; the view falls back to its default.
	 */
	getPref?: (key: string) => unknown;
	/** Persist an App Builder UI preference to per-workspace storage. */
	setPref?: (key: string, value: unknown) => void;
	/**
	 * Hears every change to the App Builder UI prefs, from this screen or from any other writer of the
	 * app's partition; getPref has the new values. Hosts without live prefs leave it out, and the screen
	 * reads its prefs once.
	 *
	 * @returns The unsubscribe.
	 */
	subscribePrefs?: (listener: () => void) => () => void;

	// ── Deploy ───────────────────────────────────────────────────────────
	/** List deployed immutable versions, newest first. */
	listVersions?: () => Promise<AppVersionInfo[]>;
	/** Deploy: snapshot the current build as the next immutable registry
	 * version (DEPLOY = copy code to the server). Binds nothing — that is the
	 * separate publish step. */
	deploy?: (message: string) => Promise<void>;
	/** Publish: bind a version to an audience ('@me', '@public', or a team's
	 * audience as the server sent it) — the one verb for first publish,
	 * update, promote, and rollback. Addressed by the REGISTRY version int
	 * (display semvers may repeat across deploys). */
	publish?: (version: number, target: string) => Promise<void>;
	/** The check the Publish confirmation runs for the chosen audience: what
	 * the version uses and what that audience lacks (`deploy.uses`). Absent:
	 * the confirmation checks nothing. */
	publishCheck?: IPublishCheckHost;
	/** Remove an audience binding (SOFT — republishing revives it). The
	 * target is the pin's audience (`RungPin.target`), passed back unchanged. */
	removePublish?: (target: string) => Promise<void>;
	/** Delete one deployed version from the server (HARD — its storage goes,
	 * the number is never reused). Addressed by the REGISTRY version int. The
	 * server refuses by name while a rung pins it, it is in review, or its
	 * build runs; the card offers it only on rows the server marks deletable. */
	deleteVersion?: (version: number) => Promise<void>;
	/** The caller's team roster — the publish picker's team rows; each team's
	 * `audience` is the server-composed publish target ('=team/<tid>'). */
	listTeams?: () => Promise<Array<{ id: string; name: string; audience: string }>>;
	/** The org rung's publish target (the organisation's server-composed
	 * `audience`, '=org/<oid>') when the caller is an org admin, else ''. */
	orgTarget?: () => Promise<string>;
	/** The reverse index for the Where-live panel. */
	getWhereLive?: () => Promise<RungPin[]>;
	/** One version's durable server build log — the full phase output the
	 * build worker stores beside the version's artifacts ('' = no log).
	 * The Deploy card's "failed" badge opens it. */
	loadBuildLog?: (version: number) => Promise<string>;

	// ── Dashboard ────────────────────────────────────────────────────────
	/** Load the app's full deployment history, oldest first — the ONE fetch
	 * feeding the Dashboard's thread + activity feed AND the Store review
	 * timeline (hosts project the same rows both ways). */
	loadHistory?: () => Promise<AppHistoryEntry[]>;
	/** Append a developer message to the review thread. Server-gated to the
	 * developer org + namespace; the reply lands in the same history stream
	 * the reviewer's App Admin surface reads. */
	sendReply?: (message: string, version?: number) => Promise<void>;

	// ── Store ────────────────────────────────────────────────────────────
	/** Load the current listing draft (null = no server record yet). */
	loadListing?: () => Promise<ListingDraft | null>;
	/** Persist the fields the patch carries; fields it omits stay as they are
	 * on disk, so each pane writes only what it owns. */
	saveListing?: (patch: ListingPatch) => Promise<void>;
	/** Run the pre-flight checks for the current build. */
	runPreflight?: () => Promise<PreflightCheck[]>;
	/** Native file picker for PACKAGE › Assets: an image (the icon, a README
	 * image) or a markdown file, anywhere on the host — the pane copies the
	 * bytes beside the manifest itself. Null on cancel. */
	pickAssetFile?: (accept: 'image' | 'markdown') => Promise<{ name: string; data: Uint8Array } | null>;
	/** Native picker for an include path — a workspace FOLDER or FILE.
	 * Returns the picked entry's WORKSPACE-relative POSIX path (no './'
	 * prefix — include entries are workspace-relative, unlike app assets),
	 * or null on cancel. The host enforces containment: the pick must live
	 * inside the workspace. */
	pickIncludePath?: () => Promise<string | null>;
	/** Read one app-folder-relative text file (icon SVG, README markdown)
	 * for preview. The host guards traversal and caps the size. Resolves
	 * null ONLY when the file does not exist; any other failure (over the
	 * cap, unreadable) rejects, so PACKAGE › Assets never writes its README
	 * stub over a file that is there. */
	readAppTextFile?: (relPath: string) => Promise<string | null>;
	/** Read one app-folder-relative IMAGE as a data: URI (README images are
	 * often binary — png/jpg — so text reads would corrupt them). null =
	 * unreadable, unsupported type, or over the host's size cap. */
	readAppImageDataUri?: (relPath: string) => Promise<string | null>;
	/** Write one app-folder-relative file (text or bytes), creating folders
	 * as needed — PACKAGE › Assets writes the icon, the README and dropped
	 * images with it. The host guards traversal. */
	writeAppFile?: (relPath: string, data: Uint8Array | string) => Promise<void>;
	/** Open one app-folder-relative file in the host's text editor (PACKAGE
	 * › Assets "Open in editor"). */
	openAppFile?: (relPath: string) => Promise<void>;
	/** Submit the given version for public review (addressed by the registry
	 * version int, like publish). */
	submitForReview?: (version: number) => Promise<void>;
	/** Withdraw a pending review (submit -> private) — the developer's own
	 * cancel; the version returns to draft. */
	withdrawReview?: (version: number) => Promise<void>;
}

// =============================================================================
// NEW APP WIZARD
// =============================================================================

/**
 * Identity state the host feeds the New App wizard (NewAppForm). Lives in
 * this plain-.ts module — not beside the form — so extension-host code can
 * import it without pulling .tsx modules into a jsx-less program.
 * Refreshed by the host whenever the connection/account changes, so the
 * wizard's developer id chip and linkage name always reflect the live
 * connection.
 */
export interface NewAppIdentity {
	/** The org developer id the deploy will attach ('' when none is registered yet). */
	developerId: string;
	/** Where the developer id came from: the organization profile, or none yet. */
	source: 'organization' | 'default';
	/** Whether a scaffold target exists (a workspace folder / a connected store). */
	workspaceOpen: boolean;
	/** Folder names already in the scaffold target — used for live collision validation. */
	existingFolders: string[];
	/** True when the host KNOWS the org has no developer id yet (the lookup
	 *  answered none): the wizard says an org admin registers it on the page
	 *  RocketRide opens with. Omitted = the id is set, or not known. */
	developerIdMissing?: boolean;
	/** The host could not confirm the org's developer id (the lookup failed);
	 *  the wizard says so in the Developer ID row. Creating the app does not
	 *  wait on it: the files carry the slug. */
	lookupFailed?: boolean;
	/** Increases with every identity the host builds; a wizard ignores an
	 *  identity older than the one it shows. Hosts without revisions omit it. */
	revision?: number;
}

// =============================================================================
// VIEW VOCABULARY
// =============================================================================

/** The activity views: DESIGN (the landing view) · PACKAGE · DEPLOY. Code
    editing lives outside the App Builder on every host (VSCode edits
    natively; the web edits through the workspace Explorer's file tabs) —
    there is no Code stage. DASHBOARD was retired and STORE became a PACKAGE
    side tab on 2026-11-16 (named-pipes mockups 1.x); the review thread
    lives on PACKAGE › Review. */
export type AppBuilderStage = 'design' | 'package' | 'deploy';

/** The DESIGN pill panes. */
export type DesignPane = 'preview' | 'components' | 'events' | 'console' | 'errors';
