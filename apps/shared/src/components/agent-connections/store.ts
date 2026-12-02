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
// loaded through the seam, which pill (Agents | Connections) the group lists,
// and the nav entries that follow from both. It loads when the first
// settings page listens and again after every change made through it, so
// every count and caption the screens show is the server's answer, never a
// guess.
//
// THE LANDING ID. Before anything loads, or when a pill lists nothing, the
// group holds one placeholder entry whose id is the pill's landing id
// (`agent-connections:agents`). When the data arrives the placeholder goes;
// if the person is looking at it, the pill's FIRST entry takes over the
// landing id until they navigate elsewhere, so the settings page never loses
// its selection (it would otherwise fall back to its first section).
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

import { credentialTypeLabel, errorMessage } from './connectionForm';
import type { AgentConnectionsApi, ConnectionTestTarget, IAgent, IAgentConnectionsContext, IConnection, IConnectionTestResult, IConnectionType, ICreateConnectionInput, INodeChoiceChange, IUpdateConnectionInput } from './api';
import { agentProblemCount, attentionByType, connectionIndex } from './model';

// =============================================================================
// TYPES
// =============================================================================

/** What the group lists: agents, or the services connections are made for. */
export type Pill = 'agents' | 'services';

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
	/** The pill the group lists. */
	pill: Pill;
	/** Where loading is. */
	phase: Phase;
	/** Why the last load failed. */
	error: string | null;
	/** The last loaded data (kept through a reload, dropped when the identity differs from its own). */
	data: IAgentConnectionsData | null;
}

/** What a nav entry's page shows. */
export type PageRef = { kind: 'agent'; key: string } | { kind: 'service'; type: string } | { kind: 'landing'; pill: Pill };

/** One nav entry of the group. */
export interface INavEntry {
	/** The settings section id. */
	id: string;
	/** The nav label. */
	title: string;
	/** The page it shows. */
	page: PageRef;
	/**
	 * Nodes needing attention, only when some do: an agent's own, or a
	 * service's (its type's nodes, in every agent). Either pill's entries add
	 * up to the same total, which the closed group shows.
	 */
	count?: number;
	/** The type's display name (services only, for the nav tile). */
	typeLabel?: string;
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
	/** The nav entries for the current pill (stable between changes). */
	entries(): readonly INavEntry[];
	/** Switches the pill; returns the section id to show (the pill's last one, else its first). */
	setPill(pill: Pill): string;
	/** A page is showing this section (the landing id and the per-pill memory follow it). */
	noteActive(sectionId: string): void;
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

/** Every section id of the group starts with this. */
export const SECTION_PREFIX = 'agent-connections:';

/** The nav group the entries fold under. */
export const AGENT_CONNECTIONS_GROUP = { id: 'agent-connections', label: 'Agent Connections' };

/** The group's nav position: after Environment Variables (20), before Integrations (30). */
export const AGENT_CONNECTIONS_ORDER = 25;

// =============================================================================
// IDS
// =============================================================================

/**
 * A pill's landing id (its placeholder, and its first entry while landed on).
 *
 * @param pill - The pill.
 * @returns The id.
 */
export function landingId(pill: Pill): string {
	return `${SECTION_PREFIX}${pill}`;
}

/**
 * An agent's section id.
 *
 * @param key - The agent's key.
 * @returns The id.
 */
export function agentSectionId(key: string): string {
	return `${SECTION_PREFIX}agent:${encodeURIComponent(key)}`;
}

/**
 * A service's section id.
 *
 * @param type - The credential type.
 * @returns The id.
 */
export function serviceSectionId(type: string): string {
	return `${SECTION_PREFIX}service:${encodeURIComponent(type)}`;
}

/**
 * The pill a section id belongs to.
 *
 * @param sectionId - The id.
 * @returns Its pill, or null for an id outside the group.
 */
export function pillOfSection(sectionId: string): Pill | null {
	if (!sectionId.startsWith(SECTION_PREFIX)) return null;
	const rest = sectionId.slice(SECTION_PREFIX.length);
	if (rest === 'agents' || rest.startsWith('agent:')) return 'agents';
	if (rest === 'services' || rest.startsWith('service:')) return 'services';
	return null;
}

// =============================================================================
// ENTRIES
// =============================================================================

/**
 * The credential types to list: the catalog's, plus any type a connection
 * has or a node declares that the catalog does not (its fields then
 * unknown), so every node needing attention has a service to be counted on.
 *
 * @param types - The catalog's types.
 * @param connections - The connections.
 * @param agents - The agents, for the types their nodes declare.
 * @returns Every type, by label.
 */
export function listedTypes(types: readonly IConnectionType[], connections: readonly IConnection[], agents: readonly IAgent[] = []): IConnectionType[] {
	const all = [...types];
	const declared = [...connections.map((connection) => connection.type), ...agents.flatMap((agent) => agent.nodes.map((node) => node.type))];
	for (const type of declared) {
		if (!all.some((candidate) => candidate.type === type)) all.push({ type, label: credentialTypeLabel(type), fields: null });
	}
	return all.sort((a, b) => a.label.localeCompare(b.label));
}

/**
 * The nav entries for a pill.
 *
 * @param state - The store's state.
 * @param pill - The pill.
 * @param active - The section a page is showing, if any.
 * @returns The entries (one placeholder when there is nothing to list).
 */
export function entriesFor(state: IStoreState, pill: Pill, active: string | null): INavEntry[] {
	const data = state.data;
	let list: INavEntry[] = [];

	// Step 1: agents by name with their problem counts, or services by label with their nodes'
	// (the same nodes, so the closed group's total does not depend on the pill)
	if (data && pill === 'agents') {
		const byId = connectionIndex(data.connections);
		list = [...data.agents]
			.sort((a, b) => a.name.localeCompare(b.name))
			.map((agent): INavEntry => {
				const problems = agentProblemCount(agent, data.ctx, byId);
				return { id: agentSectionId(agent.key), title: agent.name, page: { kind: 'agent', key: agent.key }, ...(problems > 0 ? { count: problems } : {}) };
			});
	} else if (data) {
		const attention = attentionByType(data.agents, data.ctx, connectionIndex(data.connections));
		list = listedTypes(data.types, data.connections, data.agents).map((type): INavEntry => {
			const problems = attention.get(type.type) ?? 0;
			return { id: serviceSectionId(type.type), title: type.label, page: { kind: 'service', type: type.type }, typeLabel: type.label, ...(problems > 0 ? { count: problems } : {}) };
		});
	}

	// Step 2: nothing to list: the landing placeholder, named for why
	if (list.length === 0) return [{ id: landingId(pill), title: placeholderTitle(state, pill), page: { kind: 'landing', pill } }];

	// Step 3: landed on the placeholder: the first entry keeps its id
	if (active === landingId(pill)) list[0] = { ...list[0], id: landingId(pill) };
	return list;
}

/**
 * The placeholder's nav label.
 *
 * @param state - The store's state.
 * @param pill - The pill.
 * @returns The label.
 */
function placeholderTitle(state: IStoreState, pill: Pill): string {
	// Why there is nothing: no server, a failed first load, still loading, or truly nothing
	if (state.phase === 'offline') return 'Not connected';
	if (state.phase === 'error' && !state.data) return 'Not available';
	if (!state.data) return 'Loading…';
	return pill === 'agents' ? 'No agents' : 'No services';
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
	// The state, the section a page shows, each pill's last section, the listeners and the load sequence
	let state: IStoreState = { pill: 'agents', phase: 'loading', error: null, data: null };
	let active: string | null = null;
	const remembered: Record<Pill, string | null> = { agents: null, services: null };
	const listeners = new Set<() => void>();
	let stopSession: (() => void) | null = null;
	let loadSeq = 0;
	let signOuts = 0;
	let cached: { state: IStoreState; active: string | null; entries: INavEntry[] } | null = null;

	/** Replaces the state and tells every listener. */
	const set = (patch: Partial<IStoreState>): void => {
		// A new object every time, so a snapshot read compares by identity
		state = { ...state, ...patch };
		for (const listener of [...listeners]) listener();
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
			set({ phase: 'ready', error: null, data: { ctx, agents, types, connections, identity } });
		} catch (caught) {
			if (seq !== loadSeq) return;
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

	/** The entries for the current pill, rebuilt only after a change. */
	const entries = (): INavEntry[] => {
		if (!cached || cached.state !== state || cached.active !== active) cached = { state, active, entries: entriesFor(state, state.pill, active) };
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

		setPill(pill) {
			// The pill's last section when it is still listed, else its first
			const list = entriesFor(state, pill, remembered[pill]);
			const target = list.find((entry) => entry.id === remembered[pill])?.id ?? list[0].id;
			// The target is what the page will show: active, and the pill's memory
			active = target;
			remembered[pill] = target;
			set({ pill });
			return target;
		},

		noteActive(sectionId) {
			// Only the group's own sections; the pill follows a section reached directly
			const pill = pillOfSection(sectionId);
			if (!pill || active === sectionId) return;
			active = sectionId;
			remembered[pill] = sectionId;
			if (pill !== state.pill) set({ pill });
			else set({});
		},

		actions: {
			saveChoices: (agentKey, nodeId, changes) => run((api) => api.setNodeChoices(agentKey, nodeId, changes)),
			create: (input) => run((api) => api.createConnection(input)),
			update: (connectionId, changes) => run((api) => api.updateConnection(connectionId, changes)),
			remove: (connectionId) => run((api) => api.deleteConnection(connectionId)),
			test: (target) => run((api) => api.testConnection(target)),
			allow: async (connectionId, scopes) => {
				await run((api) => api.allowAccess(connectionId, scopes));
			},
		},
	};
}
