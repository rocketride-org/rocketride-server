// =============================================================================
// MIT License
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

// =============================================================================
// SQL BRIDGE — the tool's channel protocol (controller ↔ document views)
// =============================================================================
//
// sql-ui on the ToolChannel (the reference tool for the sidebar-as-controller
// architecture):
//
//   STATE  'databases'      controller → documents: the saved-database
//                             list, and the outdated records by id and
//                             label, or why it could not be
//                             read. Retained — a document opening later
//                             renders from the current snapshot. The
//                             CONTROLLER realm owns the list (loads it with
//                             persistence, commits every mutation); document
//                             realms apply the snapshot as a read-only
//                             replica and never touch the server file.
//   EVENT  'active'           document → controller: this document's
//                             endpoint key came to front — the fallback
//                             selection signal for hosts without
//                             DevToolProps.activeDocKey.
//   OPS    sql.*              document → controller → document: ENDPOINT
//                             LIFECYCLE (resolve/release) — refcounted
//                             direct-mode temp pipelines must be managed in
//                             ONE realm — and SAVES (sql.saveDatabase: a
//                             full record, id minted by the editor, answered
//                             once its write landed). Statement traffic runs
//                             on each frame's own realm client (sqlEnv.ts).
//                             An open the controller refuses is shown in its
//                             sidebar as well as in the frame that asked.
// =============================================================================

import { typedToolChannel } from 'shell';
import { ConnectionManager } from 'shell';
import type { ConsentQuestion, RocketRideClient } from 'rocketride';
import { refusalDialogOf } from 'shared/tools/pipelines/authRequired';
import type { ConnectionPaneRequest, DevToolProps, ToolChannel, TypedToolChannel } from 'shell';
import { applySavedDatabases, directNodeId, getSavedDatabasesSnapshot, getSavedDatabasesStatus, openRefusalOf, resolveEndpoint, subscribeSavedDatabases, watchLevelChange } from './connect';
import type { MissingConnection, OpenRefusal, SavedDatabase } from './connect';
import { createSqlOpsClient, serveSqlOps } from './ops';
import type { SqlStateMap, SqlEventMap } from './ops';
import { getActiveDatabase, subscribeActiveDatabase } from './navigation';
import { databaseEditorDocKey, databaseEditorUri, databaseUri, getDocs } from './docs';

// =============================================================================
// PROTOCOL
// =============================================================================
//
// The tool's topics, events and ops live in ops/sqlOps.ts as protocol maps
// (SqlStateMap / SqlEventMap / SqlOps) — the typed channel view below makes
// every key and payload check at the call site.

// =============================================================================
// TYPES
// =============================================================================

/** An open that failed, as the sidebar shows it: the refusal, and the saved database it is about. */
export interface SqlOpenFailure extends OpenRefusal {
	/** The saved database that failed to open, when known. */
	databaseId: string | null;
}

/** The one button of a refused start: which connection screen it opens, and its label. */
export interface PaneAction {
	/** What the connection screen opens on. */
	request: ConnectionPaneRequest;
	/** The button's label. */
	label: string;
}

/** The reasons a refused start names a connection the person can open. */
const FOUND_REASONS: ReadonlySet<string> = new Set(['connection_disabled', 'sign_in_needed', 'not_allowed', 'connection_mismatch']);

/**
 * The connection screen a refused start's button opens, by the refusal's
 * reason: Add for a name nothing has (offering that name), Edit for a found
 * connection the person may change, View for one they may not. A connection
 * the person cannot see, and a refusal no connection screen fixes (no
 * keyring, another person's run), have no button.
 *
 * @param missing - The database node's entry of the refusal.
 * @param connection - The connection the name found, among those the person can see, when it is one.
 * @returns The request and the label, or null for no button.
 */
export function paneRequestFor(missing: Pick<MissingConnection, 'reason' | 'type' | 'name'>, connection: { id: string; canEdit: boolean } | undefined): PaneAction | null {
	if (missing.reason === 'name_not_found' || missing.reason === 'no_connection_name') {
		return { request: { mode: 'add', type: missing.type, ...(missing.name ? { name: missing.name } : {}) }, label: 'Add connection…' };
	}
	if (!FOUND_REASONS.has(missing.reason) || !connection) return null;
	return connection.canEdit
		? { request: { mode: 'edit', connectionId: connection.id }, label: 'Edit connection…' }
		: { request: { mode: 'view', connectionId: connection.id }, label: 'View connection…' };
}

/** The one button of a refused start that waits only for its uses' answers. */
export const REVIEW_AND_ALLOW = 'Review and allow…';

/**
 * The consent dialog a refused start's button opens, when the refusal waits
 * only for its uses' answers (the shared `refusalDialogOf` decides, on the
 * plain refusal, which keeps the question only then).
 *
 * @param failure - The refusal as plain data.
 * @returns The label and the question, or null for any other refusal.
 */
export function consentActionOf(failure: OpenRefusal): { label: string; question: ConsentQuestion } | null {
	if (refusalDialogOf(failure) !== 'consent' || !failure.consent) return null;
	return { label: REVIEW_AND_ALLOW, question: failure.consent };
}

/** The sidebar's frame-facing actions plus the frame's state feeds. */
export interface SqlSidebarBridge {
	/** Open (or focus) a saved database's workbench document. */
	openDatabase(db: SavedDatabase): void;
	/**
	 * Open the database editor as a top-level document: on a saved
	 * database to edit it, on an outdated record to set it up again, or on
	 * null to add one.
	 */
	openDatabaseEditor(editing: { id: string; name: string } | null): void;
	/** Subscribe to the active database key (replays current). Returns unsubscribe. */
	subscribeActive(cb: (key: string | null) => void): () => void;
	/** Subscribe to open failures (direct resolves can fail). Returns unsubscribe. */
	subscribeError(cb: (failure: SqlOpenFailure) => void): () => void;
}

/** What a mount hands the bridge builders — straight from DevToolProps. */
export interface SqlToolMountContext {
	/** The mount's channel (host-built over its transport). */
	channel: ToolChannel;
	/** Host documents API, when the host has one. */
	documents?: DevToolProps['documents'];
}

/** The mount's channel as the sql tool's typed protocol view. */
function channelOf(ctx: SqlToolMountContext): TypedToolChannel<SqlStateMap, SqlEventMap> {
	return typedToolChannel<SqlStateMap, SqlEventMap>(ctx.channel);
}

// =============================================================================
// SHARED OPEN HELPER — resolve + open, used by the local + legacy paths
// =============================================================================

/** Direct endpoint key -> stops this realm's sidebar watching it for a level change: one watch per open record. */
const levelWatches = new Map<string, () => void>();

/**
 * Resolves a saved database (direct mode materialises its temp pipeline)
 * and opens its workbench document. Runs in a realm that owns a Documents
 * instance (the full app). A direct record is watched from then on: when any
 * later call on it (a schema refresh, a query, a table page) revives its run
 * and finds the name moved to another owner's connection, the sidebar shows
 * the stop this open shows.
 *
 * @param db - The saved database.
 * @throws When resolution fails (no client, pipeline start failure).
 */
async function openSavedDatabase(db: SavedDatabase): Promise<void> {
	const endpoint = await resolveEndpoint(needRealmClient(), db);
	if (db.mode === 'direct') {
		levelWatches.get(endpoint.key)?.();
		levelWatches.set(endpoint.key, watchLevelChange(endpoint.key, (err) => reportOpenFailure(db, err)));
	}
	getDocs()?.openStaticDocument(databaseUri(endpoint.key), db.name, endpoint);
}

/** The realm's connected client, or throws the standard message. */
function needRealmClient(): RocketRideClient {
	const cm = ConnectionManager.getInstance();
	const client = cm.getClient();
	if (!client || !cm.isConnected()) throw new Error('Not connected to a server.');
	return client;
}

// =============================================================================
// LOCAL BRIDGE — sidebar and frame in the same document (the full app)
// =============================================================================

// Open-failure emitter for the in-document path.
const localErrorSubs = new Set<(failure: SqlOpenFailure) => void>();

/**
 * Tells the sidebar a record was refused: on open, or later on a level change.
 *
 * @param db - The saved database.
 * @param err - What was thrown.
 */
function reportOpenFailure(db: SavedDatabase, err: unknown): void {
	// The refusal's code, not its words, decides what the sidebar offers
	const failure: SqlOpenFailure = { ...openRefusalOf(err, db.mode === 'direct' ? directNodeId(db.provider) : undefined), databaseId: db.id };
	localErrorSubs.forEach((fn) => fn(failure));
}

/** The in-document bridge — straight calls into the shared singletons. */
export const localSidebarBridge: SqlSidebarBridge = {
	openDatabase(db) {
		openSavedDatabase(db).catch((err: unknown) => reportOpenFailure(db, err));
	},

	openDatabaseEditor(editing) {
		getDocs()?.openStaticDocument(databaseEditorUri(editing?.id ?? null), editing ? `Edit ${editing.name}` : 'New database');
	},

	subscribeActive(cb) {
		cb(getActiveDatabase());
		return subscribeActiveDatabase(() => cb(getActiveDatabase()));
	},

	subscribeError(cb) {
		localErrorSubs.add(cb);
		return () => { localErrorSubs.delete(cb); };
	},
};

// =============================================================================
// CONTROLLER SIDE — the devToolSidebar mount
// =============================================================================

/**
 * Builds the CONTROLLER's bridge and wires its channel duties: commit
 * incoming saves (this realm owns the list), and publish the list as
 * retained state on every change. Call once per sidebar mount lifetime.
 *
 * @param ctx - The mount's peer/channel/documents.
 * @returns The bridge the sidebar renders against.
 */
export function createSidebarToolBridge(ctx: SqlToolMountContext): SqlSidebarBridge {
	const channel = channelOf(ctx);
	const activeSubs = new Set<(key: string | null) => void>();
	const errorSubs = new Set<(failure: SqlOpenFailure) => void>();
	let activeKey: string | null = null;

	// ── Channel duties of the OWNER realm ────────────────────────────────────

	// ENDPOINT LIFECYCLE, served in this one realm — direct-mode temp
	// pipelines are refcounted, and the refcount must have a single owner —
	// and editor SAVES, committed here and answered once the write landed
	// (upsert queues internally until the owner load installs the writer, so
	// a racing save defers instead of dying). Statement traffic never arrives
	// here: frames run it on their own realm client. (ops/server.ts.) An open
	// refused here is shown in this sidebar too.
	serveSqlOps(ctx.channel, (databaseId, refusal) => {
		const failure: SqlOpenFailure = { ...refusal, databaseId };
		errorSubs.forEach((fn) => fn(failure));
	});

	// The list rides to every document as retained state — now, whenever the
	// store changes, and never before the owner load is over: it read the
	// file, or says why it could not.
	const publishDatabases = (): void => {
		const status = getSavedDatabasesStatus();
		if (status !== 'ready' && status !== 'failed') return;
		channel.publishState('databases', getSavedDatabasesSnapshot());
	};
	publishDatabases();
	subscribeSavedDatabases(publishDatabases);

	// ── Frame → sidebar feeds ────────────────────────────────────────────────

	channel.onEvent('active', (payload) => {
		activeKey = payload ?? null;
		activeSubs.forEach((fn) => fn(activeKey));
	});

	// ── The sidebar's actions ────────────────────────────────────────────────

	return {
		// Hosts open the database's OWN top-level tab through documents.
		openDatabase: (db) => {
			ctx.documents?.open(db.id, db.name);
		},
		openDatabaseEditor: (editing) => {
			ctx.documents?.open(databaseEditorDocKey(editing?.id ?? null), editing ? `Edit ${editing.name}` : 'New database');
		},
		subscribeActive(cb) {
			cb(activeKey);
			activeSubs.add(cb);
			return () => { activeSubs.delete(cb); };
		},
		subscribeError(cb) {
			errorSubs.add(cb);
			return () => { errorSubs.delete(cb); };
		},
	};
}

// =============================================================================
// DOCUMENT SIDE — every devToolFrame mount
// =============================================================================

// Connection reachability rides the shell's `host:connection` system topic —
// frames read it with useConnectionReady(channel) from 'shell'.

/** The realm's single document-host wiring teardown (ref-counted). */
let documentHostDetach: (() => void) | null = null;
/** Frame mounts attached in this realm (any number share ONE wiring). */
let documentHosts = 0;

/**
 * Attaches the DOCUMENT side of the protocol for this realm: apply the
 * controller's retained database list as a read-only replica, act on
 * controller events, and announce this realm's active endpoint. REF-COUNTED:
 * any number of frames may call it, exactly one wiring exists.
 *
 * @param ctx - The mount's peer/channel/documents.
 * @returns Detach (the last detach tears the wiring down).
 */
export function attachSqlDocumentHost(ctx: SqlToolMountContext): () => void {
	documentHosts++;
	if (documentHosts === 1) documentHostDetach = wireSqlDocumentHost(ctx);
	return () => {
		documentHosts--;
		if (documentHosts === 0) {
			documentHostDetach?.();
			documentHostDetach = null;
		}
	};
}

/**
 * Commits an editor document's save in the controller realm, and waits for
 * it: the reply comes once the store write landed, and a failed write is a
 * rejection carrying its message, so the editor reports a save only once it
 * is durable.
 *
 * @param ctx - The mount's peer/channel.
 * @param db - The full record (id minted by the editor).
 * @returns Resolves once the write landed; rejects when it failed or the controller did not answer.
 */
export function sendDatabaseSave(ctx: SqlToolMountContext, db: SavedDatabase): Promise<void> {
	return createSqlOpsClient(ctx.channel).saveDatabase(db);
}

/** The actual one-per-realm wiring behind {@link attachSqlDocumentHost}. */
function wireSqlDocumentHost(ctx: SqlToolMountContext): () => void {
	const channel = channelOf(ctx);

	// The controller's list, applied as a READ-ONLY replica (no writer, so a
	// mutation attempted in this realm is refused by the store). In-shell
	// both realms share the store: applying an identical list is a no-op, so
	// the publish→apply→notify cycle cannot loop.
	const offDatabases = channel.onState('databases', (snapshot) => {
		applySavedDatabases(snapshot);
	});

	// Announce this realm's active endpoint — on change, and again whenever
	// the document becomes visible: in VS Code each database is its own
	// webview panel, and switching editor tabs changes nothing INSIDE either
	// document, so the newly fronted panel re-announces itself. (Hosts with
	// activeDocKey override this signal; it remains the fallback.)
	let lastActive: string | null | undefined;
	const pushActive = (): void => {
		const key = getActiveDatabase();
		if (key === lastActive) return;
		lastActive = key;
		channel.sendEvent('active', key);
	};
	pushActive();
	const offActive = subscribeActiveDatabase(pushActive);
	const onVisible = (): void => {
		if (document.visibilityState !== 'visible') return;
		lastActive = getActiveDatabase();
		channel.sendEvent('active', lastActive);
	};
	document.addEventListener('visibilitychange', onVisible);

	return () => {
		offDatabases();
		offActive();
		document.removeEventListener('visibilitychange', onVisible);
	};
}
