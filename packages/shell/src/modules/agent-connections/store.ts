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

// =============================================================================
// AGENT CONNECTIONS — the realm's connections (pure, no React)
// =============================================================================
//
// One store per realm holds what the connection screens read: the caller, the
// connections they can see and the credential types. It loads when the first
// screen listens, again after every change made through it, and again when
// the window gets focus while anyone listens, so a change made elsewhere (the
// Settings tab, another person) shows on the next look.
//
// WHOSE DATA. The data keeps the identity it was read for (the signed-in
// person and their workspace). A screen opening, a connect and an account
// update each compare it with the host's identity now: another identity's
// data is dropped before the reload; the same identity's stays on screen
// while it reloads, so an open pane, and what is typed in it, survive a
// reconnect. An identity the host does not know yet (a VS Code reconnect,
// whose connect arrives before its account) is no one's: a connect then
// changes nothing and loads nothing, and the account event that follows
// decides. A sign-out (its own event) is the identity change to nobody: the
// data goes at once and the store shows no server to ask.
// =============================================================================

import { errorMessage } from './connectionForm';
import type { AgentConnectionsApi, ConnectionTestTarget, IAgentConnectionsContext, IConnectionRecord, IConnectionTestResult, IConnectionType, ICreateConnectionInput, IUpdateConnectionInput } from './api';

// =============================================================================
// TYPES
// =============================================================================

/** Where the store is: loading (with or without data), ready, failed, or with no server to ask. */
export type Phase = 'loading' | 'ready' | 'error' | 'offline';

/** Everything the screens read. */
export interface IConnectionsData {
	/** The caller. */
	context: IAgentConnectionsContext;
	/** Every connection the caller can see. */
	connections: IConnectionRecord[];
	/** The credential types the server serves. */
	types: IConnectionType[];
	/** Whom it was loaded for: the host's identity key when the load began, null when the host gives none. */
	identity: string | null;
}

/** The store's state (a new object on every change). */
export interface IStoreState {
	/** Where loading is. */
	phase: Phase;
	/** Why the last load failed. */
	error: string | null;
	/** The last loaded data (kept through a reload, dropped when the identity differs from its own). */
	data: IConnectionsData | null;
}

/** The operations a screen may run; each change reloads the store when it is done. */
export interface IStoreActions {
	/** Adds a connection. */
	create(input: ICreateConnectionInput): Promise<IConnectionRecord>;
	/** Changes a connection. */
	update(connectionId: string, changes: IUpdateConnectionInput): Promise<IConnectionRecord>;
	/** Deletes a connection. */
	remove(connectionId: string): Promise<void>;
	/** Tests a connection. */
	test(target: ConnectionTestTarget): Promise<IConnectionTestResult>;
	/** Loads everything again, and answers one connection as the server now holds it (undefined when gone). */
	refresh(connectionId: string): Promise<IConnectionRecord | undefined>;
	/** One connection with which secret fields it holds (`rrext_credentials` `get`), read without reloading the store. */
	held(connectionId: string): Promise<IConnectionRecord>;
}

/** The realm's connections store. */
export interface AgentConnectionsStore {
	/** The current state (stable between changes). */
	getState(): IStoreState;
	/** Listens for changes; the first listener starts a load. */
	subscribe(listener: () => void): () => void;
	/** Loads everything again. */
	reload(): Promise<void>;
	/** The operations. */
	actions: IStoreActions;
}

/** Options for {@link createAgentConnectionsStore}. */
export interface IAgentConnectionsStoreOptions {
	/** The seam to use now, or null with no server to ask (read at every call). */
	getApi: () => AgentConnectionsApi | null;
	/**
	 * Who the seam answers for now: a key naming the signed-in person and
	 * their workspace, or null while it is not known (no account yet, as
	 * during a reconnect). Data loaded for another key is dropped, never
	 * shown; while it is null nothing loads, and a connect drops nothing.
	 * Without this, data is never dropped.
	 */
	identity?: () => string | null;
	/**
	 * Subscribes to the events after which the identity may differ (a connect,
	 * an account update). The store then drops data of another identity and
	 * reloads; for the same identity it reloads in place, so open panes stay.
	 */
	onSessionChange?: (listener: () => void) => () => void;
	/**
	 * Subscribes to the person signing out: an identity change to nobody. The
	 * store drops the data at once and shows no server to ask; a load still in
	 * flight cannot bring the data back.
	 */
	onSignOut?: (listener: () => void) => () => void;
	/** Subscribes to the window getting focus: the store reloads while anyone listens. */
	onFocus?: (listener: () => void) => () => void;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The settings entry's label. */
export const AGENT_CONNECTIONS_TITLE = 'Agent Connections';

/** The settings entry's nav position: after Account (10), before Integrations (30). */
export const AGENT_CONNECTIONS_ORDER = 25;

// =============================================================================
// FACTORY
// =============================================================================

/**
 * Creates a connections store.
 *
 * @param options - Where the seam comes from, identity changes and focus.
 * @returns The store.
 */
export function createAgentConnectionsStore(options: IAgentConnectionsStoreOptions): AgentConnectionsStore {
	// The state, the listeners, and the load sequence
	let state: IStoreState = { phase: 'loading', error: null, data: null };
	const listeners = new Set<() => void>();
	let stopListening: (() => void) | null = null;
	let loadSeq = 0;
	let signOuts = 0;

	/** Replaces the state and tells every listener. */
	const set = (patch: Partial<IStoreState>): void => {
		// A new object every time, so a snapshot read compares by identity
		state = { ...state, ...patch };
		for (const listener of [...listeners]) listener();
	};

	/**
	 * Whether the host now names another known identity than the one a load
	 * read for. A host without a session hook changes the identity silently,
	 * so the load's answer, success or failure, is another person's and is
	 * read again for whom it is now. An identity not known yet (null) is not a
	 * change.
	 *
	 * @param identity - Whom the load read for.
	 * @returns True when the answer must not be published.
	 */
	const movedFrom = (identity: string | null): boolean => {
		if (!options.identity) return false;
		const now = options.identity();
		return now !== null && now !== identity;
	};

	/** Loads everything; a newer load wins over an older one still in flight. */
	const reload = async (): Promise<void> => {
		// Step 1: every reload supersedes the loads still in flight; no server to ask is a state of its own
		const seq = ++loadSeq;
		const api = options.getApi();
		if (!api) {
			set({ phase: 'offline', error: null });
			return;
		}

		// Whom it reads for. A host that names identities but does not know this one yet is waited for: its
		// account event reloads, so no data is ever stamped with nobody
		const identity = options.identity ? options.identity() : null;
		if (options.identity && identity === null) {
			set({ phase: 'loading', error: null });
			return;
		}
		// A known identity other than the data's drops that data first, so a failed read never leaves it on screen
		const foreign = state.data !== null && state.data.identity !== identity;
		set({ phase: 'loading', error: null, ...(foreign ? { data: null } : {}) });

		// Step 2: the three reads together; the data stays on screen while they run
		try {
			const [context, connections, types] = await Promise.all([api.context(), api.listConnections(), api.connectionTypes()]);
			if (seq !== loadSeq) return;
			if (movedFrom(identity)) return reload();
			set({ phase: 'ready', error: null, data: { context, connections, types, identity } });
		} catch (caught) {
			if (seq !== loadSeq) return;
			if (movedFrom(identity)) return reload();
			set({ phase: 'error', error: errorMessage(caught) });
		}
	};

	/** Drops data read for someone else, whether a screen was open or not when the switch happened. */
	const dropForeignData = (): void => {
		if (!state.data || !options.identity) return;
		if (state.data.identity !== options.identity()) set({ data: null });
	};

	/** The person signed out: nobody's data is shown, and no load in flight lands afterwards. */
	const signedOut = (): void => {
		++loadSeq;
		++signOuts;
		set({ phase: 'offline', error: null, data: null });
	};

	/**
	 * Runs one change through the seam, then reloads so every screen shows its effect.
	 *
	 * @param operation - The call.
	 * @returns Its result.
	 */
	const run = async <T>(operation: (api: AgentConnectionsApi) => Promise<T>): Promise<T> => {
		// No server, no change; a refusal rejects before the reload; a success reloads, then answers
		const api = options.getApi();
		if (!api) throw new Error('Not connected to a server');
		const signOutsBefore = signOuts;
		const result = await operation(api);
		// A sign-out while it ran leaves no one to reload for: the result still answers, the store stays signed out
		if (signOuts === signOutsBefore) await reload();
		return result;
	};

	return {
		getState: () => state,

		subscribe(listener) {
			// The first listener loads; reloads follow the session and the window's focus while anyone listens
			listeners.add(listener);
			if (listeners.size === 1) {
				dropForeignData();
				void reload();
				const stopChange = options.onSessionChange?.(() => {
					// An identity not known yet is no one's: the account event that follows decides
					if (options.identity && options.identity() === null) return;
					dropForeignData();
					void reload();
				});
				const stopSignOut = options.onSignOut?.(signedOut);
				const stopFocus = options.onFocus?.(() => void reload());
				stopListening = () => {
					stopChange?.();
					stopSignOut?.();
					stopFocus?.();
				};
			}
			return () => {
				listeners.delete(listener);
				if (listeners.size === 0) {
					stopListening?.();
					stopListening = null;
				}
			};
		},

		reload,

		actions: {
			create: (input) => run((api) => api.createConnection(input)),
			update: (connectionId, changes) => run((api) => api.updateConnection(connectionId, changes)),
			remove: (connectionId) => run((api) => api.deleteConnection(connectionId)),
			// A test changes nothing the store holds: no reload
			test: async (target) => {
				const api = options.getApi();
				if (!api) throw new Error('Not connected to a server');
				return api.testConnection(target);
			},
			held: async (connectionId) => {
				// A read: no reload
				const api = options.getApi();
				if (!api) throw new Error('Not connected to a server');
				return api.getConnection(connectionId);
			},
			refresh: async (connectionId) => {
				// The whole store follows the server, and the one asked for answers
				await reload();
				// A reload that did not end ready keeps the data it had: answering from that would show a
				// connection as the server may no longer hold it, so the refresh fails and the caller falls back
				if (state.phase !== 'ready') throw new Error(state.error ?? 'The connections could not be read again');
				return state.data?.connections.find((connection) => connection.id === connectionId);
			},
		},
	};
}
