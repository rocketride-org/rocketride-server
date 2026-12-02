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
// =============================================================================

import { credentialTypeLabel, errorMessage } from './connectionForm';
import type { AgentConnectionsApi, ConnectionTestTarget, IAgent, IAgentConnectionsContext, IConnection, IConnectionTestResult, IConnectionType, ICreateConnectionInput, INodeChoiceChange, IUpdateConnectionInput } from './api';
import { agentProblemCount, connectionIndex } from './model';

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
}

/** The store's state (a new object on every change). */
export interface IStoreState {
	/** The pill the group lists. */
	pill: Pill;
	/** Where loading is. */
	phase: Phase;
	/** Why the last load failed. */
	error: string | null;
	/** The last loaded data (kept through a reload, dropped when the identity changes). */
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
	/** Nodes needing attention (agents only, and only when some do). */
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
	/** Subscribes to the identity changing (a connect, a sign-in, a workspace switch); the store drops its data and reloads then. */
	onIdentityChange?: (listener: () => void) => () => void;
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
 * has that the catalog does not declare (its fields then unknown).
 *
 * @param types - The catalog's types.
 * @param connections - The connections.
 * @returns Every type, by label.
 */
export function listedTypes(types: readonly IConnectionType[], connections: readonly IConnection[]): IConnectionType[] {
	const all = [...types];
	for (const connection of connections) {
		if (!all.some((type) => type.type === connection.type)) all.push({ type: connection.type, label: credentialTypeLabel(connection.type), fields: null });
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

	// Step 1: agents by name with their problem counts, or services by label
	if (data && pill === 'agents') {
		const byId = connectionIndex(data.connections);
		list = [...data.agents]
			.sort((a, b) => a.name.localeCompare(b.name))
			.map((agent): INavEntry => {
				const problems = agentProblemCount(agent, data.ctx, byId);
				return { id: agentSectionId(agent.key), title: agent.name, page: { kind: 'agent', key: agent.key }, ...(problems > 0 ? { count: problems } : {}) };
			});
	} else if (data) {
		list = listedTypes(data.types, data.connections).map((type): INavEntry => ({ id: serviceSectionId(type.type), title: type.label, page: { kind: 'service', type: type.type }, typeLabel: type.label }));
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
	let stopIdentity: (() => void) | null = null;
	let loadSeq = 0;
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
		set({ phase: 'loading', error: null });

		// Step 2: the four reads together; the data stays on screen while they run
		try {
			const [ctx, agents, types, connections] = await Promise.all([api.context(), api.listAgents(), api.connectionTypes(), api.listConnections()]);
			if (seq !== loadSeq) return;
			set({ phase: 'ready', error: null, data: { ctx, agents, types, connections } });
		} catch (caught) {
			if (seq !== loadSeq) return;
			set({ phase: 'error', error: errorMessage(caught) });
		}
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
		const result = await operation(api);
		await reload();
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
			// The first listener loads, and reloads follow identity changes while anyone listens
			listeners.add(listener);
			if (listeners.size === 1) {
				void reload();
				stopIdentity =
					options.onIdentityChange?.(() => {
						// The last identity's data goes first, so no page lists its agents if this load fails or has no server
						set({ data: null });
						void reload();
					}) ?? null;
			}
			return () => {
				listeners.delete(listener);
				if (listeners.size === 0) {
					stopIdentity?.();
					stopIdentity = null;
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
