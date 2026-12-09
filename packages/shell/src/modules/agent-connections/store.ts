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
// AGENT CONNECTIONS — the settings group's state (pure, no React)
// =============================================================================
//
// One store per realm backs the "Agent Connections" nav group: what was
// loaded through the seam, and the nav entries that follow from it. It loads
// when the first settings page listens and again after every change made
// through it, so every count and caption the screens show is the server's
// answer, never a guess.
//
// THE NAV. The group's first entry is always the Connections landing (the
// services the person has connections to, and Add Connection), whatever is
// loaded, so the settings page always has a section to show. The agents
// follow by name, each with its red count of nodes needing attention; those
// counts are the group's closed badge.
//
// WHOSE DATA. The data keeps the identity it was read for (the signed-in
// person and their workspace). A page opening, a connect and an account
// update each compare it with the host's identity now: another identity's
// data is dropped before the reload; the same identity's stays on screen
// while it reloads, so an open panel, and what is typed in it, survive a
// reconnect. An identity the host does not know yet (a VS Code reconnect,
// whose connect arrives before its account) is no one's: a connect then
// changes nothing and loads nothing, and the account event that follows
// decides. A sign-out (its own event) is the identity change to nobody: the
// data goes at once and the group shows no server to ask.
// =============================================================================

import { CONNECTIONS_LANDING_SECTION, agentConnectionsSection } from 'rocketride';

import { credentialTypeLabel, errorMessage } from './connectionForm';
import type { AgentConnectionsApi, ConnectionTestTarget, IAgent, IAgentConnectionsContext, IConnection, IConnectionTestResult, IConnectionType, ICreateConnectionInput, INodeChoiceChange, IUpdateConnectionInput } from './api';
import { agentProblemCount, connectionIndex } from './model';

// =============================================================================
// TYPES
// =============================================================================

/** Where the store is: loading (with or without data), ready, failed, or with no server to ask. */
export type Phase = 'loading' | 'ready' | 'error' | 'offline';

/** Everything the screens read. */
export interface IAgentConnectionsData {
	/** The caller. */
	ctx: IAgentConnectionsContext;
	/** Agents with credentialed nodes. */
	agents: IAgent[];
	/** The credential types, the catalog's and any a connection has. */
	types: IConnectionType[];
	/** Every connection the caller sees. */
	connections: IConnection[];
	/** Whom it was loaded for: the host's identity key when the load began (never null for a host that names identities), null when the host gives none. */
	identity: string | null;
}

/** The store's state (a new object on every change). */
export interface IStoreState {
	/** Where loading is. */
	phase: Phase;
	/** Why the last load failed. */
	error: string | null;
	/** The last loaded data (kept through a reload, dropped when the identity differs from its own). */
	data: IAgentConnectionsData | null;
}

/** What a nav entry's page shows: the Connections landing, or an agent's page. */
export type PageRef = { kind: 'landing' } | { kind: 'agent'; key: string };

/** One nav entry of the group. */
export interface INavEntry {
	/** The settings section id. */
	id: string;
	/** The nav label. */
	title: string;
	/** The page it shows. */
	page: PageRef;
	/** An agent's nodes needing attention, only when some do; their total is the closed group's badge. */
	count?: number;
}

/** The operations a page may run; each reloads the store when it is done. */
export interface IStoreActions {
	/** Writes one node's choices. */
	saveChoices(agentKey: string, nodeId: string, changes: INodeChoiceChange[]): Promise<void>;
	/** Adds a connection. */
	create(input: ICreateConnectionInput): Promise<IConnection>;
	/** Changes a connection. */
	update(connectionId: string, changes: IUpdateConnectionInput): Promise<IConnection>;
	/** Deletes a connection. */
	remove(connectionId: string): Promise<void>;
	/** Tests a connection. */
	test(target: ConnectionTestTarget): Promise<IConnectionTestResult>;
	/** Loads everything again, and answers one connection as the server now holds it (undefined when gone). */
	refresh(connectionId: string): Promise<IConnection | undefined>;
	/**
	 * One connection with which secret fields it holds (`rrext_credentials` `get`),
	 * read without reloading the store; undefined when the seam has no `getConnection`.
	 */
	held(connectionId: string): Promise<IConnection | undefined>;
	/** Adds scopes to what a connection allows. */
	allow(connectionId: string, scopes: string[]): Promise<void>;
}

/** The group's store. */
export interface AgentConnectionsStore {
	/** The current state (stable between changes). */
	getState(): IStoreState;
	/** Listens for changes; the first listener starts a load. */
	subscribe(listener: () => void): () => void;
	/** Loads everything again. */
	reload(): Promise<void>;
	/** The nav entries: the Connections landing, then the agents (stable between changes). */
	entries(): readonly INavEntry[];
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
	 * reloads; for the same identity it reloads in place, so open panels stay.
	 */
	onSessionChange?: (listener: () => void) => () => void;
	/**
	 * Subscribes to the person signing out: an identity change to nobody. The
	 * store drops the data at once and shows no server to ask; a load still in
	 * flight cannot bring the data back.
	 */
	onSignOut?: (listener: () => void) => () => void;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The nav group the entries fold under. */
export const AGENT_CONNECTIONS_GROUP = { id: 'agent-connections', label: 'Agent Connections' };

/** The group's nav position: after Environment Variables (20), before Integrations (30). */
export const AGENT_CONNECTIONS_ORDER = 25;

// =============================================================================
// IDS
// =============================================================================

// The section ids themselves come from the client SDK
// (CONNECTIONS_LANDING_SECTION, agentConnectionsSection): the ids the server
// writes into an auth refusal's link, so a module that only links to a
// section takes them without the store.

/** The Connections landing's nav label. */
export const LANDING_TITLE = 'Connections';

// =============================================================================
// ENTRIES
// =============================================================================

/** One service on the Connections landing: its type and how many of the person's visible connections it has. */
export interface IServiceRow {
	/** The credential type (the catalog's, else one a connection has, its fields then unknown). */
	type: IConnectionType;
	/** The connections of it the person sees, at every level. */
	count: number;
}

/**
 * The Connections landing's rows: one per service with at least one
 * connection the person sees, by label.
 *
 * @param types - The catalog's types.
 * @param connections - Every connection the person sees.
 * @returns The rows.
 */
export function serviceRows(types: readonly IConnectionType[], connections: readonly IConnection[]): IServiceRow[] {
	// Count per type; a type the catalog does not declare is still a service the person has
	const counts = new Map<string, number>();
	for (const connection of connections) counts.set(connection.type, (counts.get(connection.type) ?? 0) + 1);
	return [...counts]
		.map(([type, count]): IServiceRow => ({ type: types.find((candidate) => candidate.type === type) ?? { type, label: credentialTypeLabel(type), fields: null }, count }))
		.sort((a, b) => a.type.label.localeCompare(b.type.label));
}

/**
 * The Connections landing's Other services: every credential type the server
 * serves that the person has no connection to, by label. It reads the served
 * types only, so a type the server starts serving shows here with no change.
 *
 * @param types - The catalog's types.
 * @param connections - Every connection the person sees.
 * @returns The types, each opening its service page.
 */
export function otherServiceRows(types: readonly IConnectionType[], connections: readonly IConnection[]): IConnectionType[] {
	// A type with any connection the person sees is in Services instead
	const connected = new Set(connections.map((connection) => connection.type));
	return types.filter((type) => !connected.has(type.type)).sort((a, b) => a.label.localeCompare(b.label));
}

/**
 * The nav entries: the Connections landing first, always, then the agents by
 * name, each with its count of nodes needing attention.
 *
 * @param state - The store's state.
 * @returns The entries.
 */
export function entriesFor(state: IStoreState): INavEntry[] {
	const landing: INavEntry = { id: CONNECTIONS_LANDING_SECTION, title: LANDING_TITLE, page: { kind: 'landing' } };
	const data = state.data;
	if (!data) return [landing];
	const byId = connectionIndex(data.connections);
	const agents = [...data.agents]
		.sort((a, b) => a.name.localeCompare(b.name))
		.map((agent): INavEntry => {
			const problems = agentProblemCount(agent, data.ctx, byId, data.types);
			return { id: agentConnectionsSection(agent.key), title: agent.name, page: { kind: 'agent', key: agent.key }, ...(problems > 0 ? { count: problems } : {}) };
		});
	return [landing, ...agents];
}

// =============================================================================
// FACTORY
// =============================================================================

/**
 * Creates the group's store.
 *
 * @param options - Where the seam comes from, and identity changes.
 * @returns The store.
 */
export function createAgentConnectionsStore(options: IAgentConnectionsStoreOptions): AgentConnectionsStore {
	// The state, the listeners, the load sequence and the entries built from the state
	let state: IStoreState = { phase: 'loading', error: null, data: null };
	const listeners = new Set<() => void>();
	let stopSession: (() => void) | null = null;
	let loadSeq = 0;
	let signOuts = 0;
	let cached: { state: IStoreState; entries: INavEntry[] } | null = null;

	/** Replaces the state and tells every listener. */
	const set = (patch: Partial<IStoreState>): void => {
		// A new object every time, so a snapshot read compares by identity
		state = { ...state, ...patch };
		for (const listener of [...listeners]) listener();
	};

	/**
	 * Whether the host now names another known identity than the one a load
	 * read for. A host with a session hook starts a newer load on the change,
	 * which the sequence check already catches; a host without one changes
	 * the identity silently, so the load's answer, success or failure, is
	 * another person's and is read again for whom it is now (R225). An
	 * identity not known yet (null) is not a change: as at the start of a
	 * load, the data read stays until the host names someone.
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
		// Step 1: every reload supersedes the loads still in flight, an offline one included;
		// no server to ask is a state of its own, not an error
		const seq = ++loadSeq;
		const api = options.getApi();
		if (!api) {
			set({ phase: 'offline', error: null });
			return;
		}

		// Whom it reads for. A host that names identities but does not know this one yet (a reconnect
		// whose account has not arrived) is waited for: its account event reloads, so no data is ever
		// stamped with nobody. Null is that host's "not known yet"; a sign-out is onSignOut's.
		const identity = options.identity ? options.identity() : null;
		if (options.identity && identity === null) {
			set({ phase: 'loading', error: null });
			return;
		}
		// A known identity other than the data's (a Retry or an operation's reload after a switch, with or
		// without a session event) drops that data first, so a failed read never leaves it on screen
		const foreign = state.data !== null && state.data.identity !== identity;
		set({ phase: 'loading', error: null, ...(foreign ? { data: null } : {}) });

		// Step 2: the four reads together; the data stays on screen while they run, and keeps whom it was read for
		try {
			const [ctx, agents, types, connections] = await Promise.all([api.context(), api.listAgents(), api.connectionTypes(), api.listConnections()]);
			if (seq !== loadSeq) return;
			if (movedFrom(identity)) return reload();
			set({ phase: 'ready', error: null, data: { ctx, agents, types, connections, identity } });
		} catch (caught) {
			if (seq !== loadSeq) return;
			if (movedFrom(identity)) return reload();
			set({ phase: 'error', error: errorMessage(caught) });
		}
	};

	/**
	 * Drops data read for someone else: a sign-in as another person, or a
	 * workspace switch, whether Settings was open or closed when it happened.
	 * Data of the same identity stays, so a reconnect reloads in place. On a
	 * page opening, an identity not known yet keeps no data either: nothing
	 * is open to lose, and nothing would vouch for whose it is.
	 */
	const dropForeignData = (): void => {
		if (!state.data || !options.identity) return;
		if (state.data.identity !== options.identity()) set({ data: null });
	};

	/**
	 * The person signed out: nobody's data is shown. No reload follows (the
	 * session still open for a moment answers for the person leaving), the
	 * sequence moves on so no load in flight lands afterwards, and the count
	 * tells an operation still running that its reload is no longer wanted.
	 */
	const signedOut = (): void => {
		++loadSeq;
		++signOuts;
		set({ phase: 'offline', error: null, data: null });
	};

	/**
	 * Runs one operation through the seam, then reloads so every screen shows its effect.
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

	/** The entries, rebuilt only after a change. */
	const entries = (): INavEntry[] => {
		if (!cached || cached.state !== state) cached = { state, entries: entriesFor(state) };
		return cached.entries;
	};

	return {
		getState: () => state,

		subscribe(listener) {
			// The first listener (a page opening) loads, and reloads follow the session while anyone listens;
			// each time, data read for another identity goes first, so no page lists its agents; a sign-out drops it at once
			listeners.add(listener);
			if (listeners.size === 1) {
				dropForeignData();
				void reload();
				const stopChange = options.onSessionChange?.(() => {
					// An identity not known yet (a VS Code reconnect: its connect arrives before its account)
					// is no one's: nothing is dropped or reloaded, and the account event that follows decides
					if (options.identity && options.identity() === null) return;
					dropForeignData();
					void reload();
				});
				const stopSignOut = options.onSignOut?.(signedOut);
				stopSession = () => {
					stopChange?.();
					stopSignOut?.();
				};
			}
			return () => {
				listeners.delete(listener);
				if (listeners.size === 0) {
					stopSession?.();
					stopSession = null;
				}
			};
		},

		reload,
		entries,

		actions: {
			saveChoices: (agentKey, nodeId, changes) => run((api) => api.setNodeChoices(agentKey, nodeId, changes)),
			create: (input) => run((api) => api.createConnection(input)),
			update: (connectionId, changes) => run((api) => api.updateConnection(connectionId, changes)),
			remove: (connectionId) => run((api) => api.deleteConnection(connectionId)),
			test: (target) => run((api) => api.testConnection(target)),
			held: async (connectionId) => {
				// A read: no reload. A seam without getConnection answers nothing, and the form offers no Remove
				const api = options.getApi();
				if (!api) throw new Error('Not connected to a server');
				return api.getConnection ? api.getConnection(connectionId) : undefined;
			},
			refresh: async (connectionId) => {
				// The whole store follows the server (the lists show the same), and the one asked for answers
				await reload();
				// A reload that did not end ready (it failed, or was offline, superseded or waiting for whom it reads
				// for) keeps the data it had: answering from that would show a connection as the server may no
				// longer hold it, so the refresh fails and the caller falls back
				if (state.phase !== 'ready') throw new Error(state.error ?? 'The connections could not be read again');
				return state.data?.connections.find((connection) => connection.id === connectionId);
			},
			allow: async (connectionId, scopes) => {
				await run((api) => api.allowAccess(connectionId, scopes));
			},
		},
	};
}
