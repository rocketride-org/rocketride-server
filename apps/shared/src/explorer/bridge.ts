// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer bridge — the tool's channel protocol (controller ↔ document views).
 *
 *   STATE  'connections'      controller → documents: the saved-connection
 *                             list. Retained — a document opening later
 *                             renders from the current snapshot. The
 *                             CONTROLLER realm owns the list (loads it with
 *                             persistence, commits every mutation); document
 *                             realms apply the snapshot as a read-only
 *                             replica and never touch the server file.
 *   EVENT  'openError'        document → controller: an open/resolve failure.
 *   EVENT  'active'           document → controller: this document's
 *                             endpoint key came to front — the fallback
 *                             selection signal for hosts without
 *                             DevToolProps.activeDocKey.
 *   OPS    (the app's)        document → controller → document: ENDPOINT
 *                             LIFECYCLE (resolve/release) and SAVES (a full
 *                             record, id minted by the editor, answered once
 *                             its write landed; see ops.ts). Statement
 *                             traffic runs on each frame's own realm client.
 *
 * Each app creates ONE bridge at module scope over its saved-connection store
 * and its active-key store; the document-host wiring is ref-counted inside it.
 */

import { typedToolChannel } from 'shell';
import type { DevToolProps, ToolChannel, ToolEventMap, ToolStateMap, TypedToolChannel } from 'shell';
import { isAuthRequiredRefusal } from '../tools/pipelines/authRequired';
import { editorDocKey } from './docKeys';
import type { IActiveKeyStore } from './navigation';
import type { ISavedConnectionsStore, SavedConnectionBase } from './savedConnections';

// =============================================================================
// TYPES
// =============================================================================

/** The explorer's state topics (controller → documents). */
export interface ExplorerStateMap<C extends SavedConnectionBase> extends ToolStateMap {
	/** The saved-connection list, replicated to every document realm. */
	connections: C[];
}

/** The explorer's events (C: the app's record type, kept so each app names its own map). */
export interface ExplorerEventMap<C extends SavedConnectionBase> extends ToolEventMap {
	/** Open/resolve failure message, surfaced to the sidebar. */
	openError: string;
	/** The frame realm's active endpoint key (activeDocKey fallback). */
	active: string | null;
}

/** An open that failed, as the sidebar shows it. */
export interface ExplorerOpenFailure {
	/** What went wrong, in the failure's own words. */
	message: string;
	/** The saved connection that failed to open, when known. */
	connId: string | null;
	/**
	 * True when the run was refused because its node has no connection it
	 * may use (`TASK_AUTH_REQUIRED`): the sidebar offers "Choose connections".
	 */
	chooseConnections: boolean;
}

/** The sidebar's frame-facing actions plus the frame's state feeds. */
export interface ExplorerSidebarBridge<C extends SavedConnectionBase> {
	/** Open (or focus) a saved connection's workbench document. */
	openConnection(conn: C): void;
	/** Open the add/edit connection editor as a top-level document (null = add). */
	openConnectionEditor(editing: C | null): void;
	/** Subscribe to the active connection key (replays current). Returns unsubscribe. */
	subscribeActive(cb: (key: string | null) => void): () => void;
	/** Subscribe to open failures (direct resolves can fail). Returns unsubscribe. */
	subscribeError(cb: (failure: ExplorerOpenFailure) => void): () => void;
}

/** The controller's bridge, and how to let go of what it wired. */
export interface ExplorerControllerBridge<C extends SavedConnectionBase> extends ExplorerSidebarBridge<C> {
	/** Stop publishing the list, following the frames' events and serving the ops. Call when the sidebar unmounts. */
	dispose(): void;
}

/** What a mount hands the bridge builders — straight from DevToolProps. */
export interface ExplorerToolMountContext {
	/** The mount's channel (host-built over its transport). */
	channel: ToolChannel;
	/** Host documents API, when the host has one. */
	documents?: DevToolProps['documents'];
}

/** The in-document actions of the full app (sidebar and frame in one document). */
export interface ExplorerLocalActions<C extends SavedConnectionBase> {
	/** Resolve and open a connection's workbench; a rejection is reported as an open error. */
	open(conn: C): Promise<void>;
	/** Open the connection editor (null = add). */
	openEditor(editing: C | null): void;
}

/** What an app passes to its bridge. */
export interface ExplorerBridgeOptions<C extends SavedConnectionBase> {
	/** The app's saved-connection store. */
	store: ISavedConnectionsStore<C>;
	/** The app's active-key store. */
	active: IActiveKeyStore;
	/**
	 * Serves the app's endpoint ops on the controller mount.
	 *
	 * @param channel - The controller mount's channel.
	 * @returns Dispose.
	 */
	serveOps(channel: ToolChannel): () => void;
	/**
	 * Commits an editor document's save in the controller realm over the
	 * app's save op, and waits for it.
	 *
	 * @param channel - The document mount's channel.
	 * @param conn - The full record (id minted by the editor).
	 * @returns Resolves once the write landed; rejects when it failed or the controller did not answer.
	 */
	sendSave(channel: ToolChannel, conn: C): Promise<void>;
}

/** One app's bridge builders. */
export interface IExplorerBridge<C extends SavedConnectionBase> {
	/** The full app's in-document bridge. Create once. */
	createLocalSidebarBridge(actions: ExplorerLocalActions<C>): ExplorerSidebarBridge<C>;
	/** The controller's bridge, wiring its channel duties. Call once per sidebar mount, and dispose it with the mount. */
	createSidebarBridge(ctx: ExplorerToolMountContext): ExplorerControllerBridge<C>;
	/** Attach the document side for this realm (ref-counted); returns detach. */
	attachDocumentHost(ctx: ExplorerToolMountContext): () => void;
	/**
	 * Commit an editor document's save in the controller realm, and wait for
	 * it: resolves once the store write landed, rejects when it failed.
	 */
	sendConnectionSave(ctx: ExplorerToolMountContext, conn: C): Promise<void>;
}

// =============================================================================
// FACTORY
// =============================================================================

/**
 * Creates one app's bridge.
 *
 * @param options - The app's stores and its ops server.
 * @returns The bridge builders.
 */
export function createExplorerBridge<C extends SavedConnectionBase>(options: ExplorerBridgeOptions<C>): IExplorerBridge<C> {
	const { store, active, serveOps, sendSave } = options;

	/** The mount's channel as the explorer's typed protocol view. */
	const channelOf = (ctx: ExplorerToolMountContext): TypedToolChannel<ExplorerStateMap<C>, ExplorerEventMap<C>> =>
		typedToolChannel<ExplorerStateMap<C>, ExplorerEventMap<C>>(ctx.channel);

	// ── DOCUMENT SIDE — every devToolFrame mount ─────────────────────────────
	// Connection reachability rides the shell's `host:connection` system
	// topic — frames read it with useConnectionReady(channel) from 'shell'.

	/** The realm's single document-host wiring teardown (ref-counted). */
	let documentHostDetach: (() => void) | null = null;
	/** Frame mounts attached in this realm (any number share ONE wiring). */
	let documentHosts = 0;

	/** The actual one-per-realm wiring behind attachDocumentHost. */
	const wireDocumentHost = (ctx: ExplorerToolMountContext): (() => void) => {
		const channel = channelOf(ctx);

		// The controller's list, applied as a READ-ONLY replica (no writer, so a
		// mutation attempted in this realm is refused by the store). In-shell
		// both realms share the store: applying an identical list is a no-op, so
		// the publish→apply→notify cycle cannot loop.
		const offConnections = channel.onState('connections', (snapshot) => {
			store.apply(snapshot);
		});

		// Announce this realm's active endpoint — on change, and again whenever
		// the document becomes visible: in VS Code each connection is its own
		// webview panel, and switching editor tabs changes nothing INSIDE either
		// document, so the newly fronted panel re-announces itself. (Hosts with
		// activeDocKey override this signal; it remains the fallback.)
		let lastActive: string | null | undefined;
		const pushActive = (): void => {
			const key = active.get();
			if (key === lastActive) return;
			lastActive = key;
			channel.sendEvent('active', key);
		};
		pushActive();
		const offActive = active.subscribe(pushActive);
		const onVisible = (): void => {
			if (document.visibilityState !== 'visible') return;
			lastActive = active.get();
			channel.sendEvent('active', lastActive);
		};
		document.addEventListener('visibilitychange', onVisible);

		return () => {
			offConnections();
			offActive();
			document.removeEventListener('visibilitychange', onVisible);
		};
	};

	return {
		// ── LOCAL BRIDGE — sidebar and frame in the same document ────────────
		createLocalSidebarBridge(actions) {
			const errorSubs = new Set<(failure: ExplorerOpenFailure) => void>();
			return {
				openConnection(conn) {
					actions.open(conn).catch((err: unknown) => {
						// The refusal's code, not its words, decides whether the sidebar
						// offers "Choose connections"
						const failure: ExplorerOpenFailure = {
							message: err instanceof Error ? err.message : String(err),
							connId: conn.id,
							chooseConnections: isAuthRequiredRefusal(err),
						};
						errorSubs.forEach((fn) => fn(failure));
					});
				},
				openConnectionEditor: (editing) => actions.openEditor(editing),
				subscribeActive(cb) {
					cb(active.get());
					return active.subscribe(() => cb(active.get()));
				},
				subscribeError(cb) {
					errorSubs.add(cb);
					return () => { errorSubs.delete(cb); };
				},
			};
		},

		// ── CONTROLLER SIDE — the devToolSidebar mount ───────────────────────
		createSidebarBridge(ctx) {
			const channel = channelOf(ctx);
			const activeSubs = new Set<(key: string | null) => void>();
			const errorSubs = new Set<(failure: ExplorerOpenFailure) => void>();
			let activeKey: string | null = null;

			// ENDPOINT LIFECYCLE, served in this one realm — direct-mode temp
			// pipelines are refcounted, and the refcount must have a single owner —
			// and editor SAVES, committed here and answered once the write landed
			// (a save made during the owner load waits for it; a failed load fails it).
			const offOps = serveOps(ctx.channel);

			// The list rides to every document as retained state — now, whenever
			// the store changes, and never before the owner load has read the file.
			const publishConnections = (): void => {
				if (store.status() !== 'ready') return;
				channel.publishState('connections', store.list());
			};
			publishConnections();
			const offStore = store.subscribe(publishConnections);

			// Frame → sidebar feeds.
			const offActive = channel.onEvent('active', (payload) => {
				activeKey = payload ?? null;
				activeSubs.forEach((fn) => fn(activeKey));
			});
			const offOpenError = channel.onEvent('openError', (payload) => {
				// A frame's report carries words only; its document shows any offer itself
				const failure: ExplorerOpenFailure = { message: String(payload), connId: null, chooseConnections: false };
				errorSubs.forEach((fn) => fn(failure));
			});

			return {
				// Hosts open the connection's OWN top-level tab through documents.
				openConnection: (conn) => {
					ctx.documents?.open(conn.id, conn.name);
				},
				openConnectionEditor: (editing) => {
					ctx.documents?.open(editorDocKey(editing?.id ?? null), editing ? `Edit ${editing.name}` : 'New Connection');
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
				dispose() {
					offOps();
					offStore();
					offActive();
					offOpenError();
				},
			};
		},

		attachDocumentHost(ctx) {
			documentHosts++;
			if (documentHosts === 1) documentHostDetach = wireDocumentHost(ctx);
			return () => {
				documentHosts--;
				if (documentHosts === 0) {
					documentHostDetach?.();
					documentHostDetach = null;
				}
			};
		},

		sendConnectionSave: (ctx, conn) => sendSave(ctx.channel, conn),
	};
}
