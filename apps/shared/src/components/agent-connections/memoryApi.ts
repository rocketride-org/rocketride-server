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
// AGENT CONNECTIONS — the in-memory stand-in for the server (tests only)
// =============================================================================
//
// An AgentConnectionsApi held in memory, following the server's rules as the
// seam states them (api.ts), so the screens and their tests exercise the real
// behaviour:
//   - a level is written only by whoever may write it: the person their own,
//     a team its admins, the workspace its admins;
//   - the caller lists their own connections, their home team's and
//     administered teams', and the workspace's, never another team's;
//   - a level chooses only among its OWN connections of the node's type, and
//     an id that names no connection is refused;
//   - a `scopes` field and what a connection allows (`grants`) stay one list:
//     a create or update that lists scopes sets both (an empty list allows
//     none), an update that lists none keeps both, and allow widens both; a
//     create that lists none has no grants (nothing is taken as missing);
//   - deleting a connection sends every choice of it back to its default;
//   - `usedBy` counts the choices, at every level, that name a connection;
//   - names follow the keyring's rule; secrets are kept apart and never
//     returned (a connection carries only their paths and a short hint).
//
// No host uses it: the hosts' seam is the server's (sdkApi.ts). It exists so
// the screens' tests run against the rules without a server.
// =============================================================================

import { credentialNameProblem } from './connectionForm';
import type { AgentConnectionsApi, ConnectionTestTarget, IAgent, IAgentConnectionsContext, IConnection, IConnectionTestResult, IConnectionType, ICreateConnectionInput, INodeChoiceChange, IUpdateConnectionInput, LevelRef } from './api';
import { canWriteLevel, levelHeading, sameLevel } from './model';

// =============================================================================
// TYPES
// =============================================================================

/** A seeded connection, optionally with the secrets it holds. */
export type IMemoryConnectionSeed = Omit<IConnection, 'usedBy' | 'canEdit'> & {
	/** Its secret fields (kept apart; only their paths and a hint are ever returned). */
	secrets?: Record<string, string>;
};

/** Options for {@link createMemoryAgentConnectionsApi}. */
export interface IMemoryAgentConnectionsOptions {
	/** The caller; absent parts take a person with no team who administers nothing. */
	context?: Partial<IAgentConnectionsContext>;
	/** The credential types. */
	types?: IConnectionType[];
	/** The agents, each node with its choices. */
	agents?: IAgent[];
	/** The connections. */
	connections?: IMemoryConnectionSeed[];
	/** The test a connection, or one not added yet, runs; by default a saved one passes and an unsaved one has no test. */
	test?: (target: IConnection | ICreateConnectionInput) => IConnectionTestResult;
}

/** The stand-in: the seam, plus what tests read back. */
export interface MemoryAgentConnectionsApi extends AgentConnectionsApi {
	/**
	 * The secret fields a connection holds (tests prove they were kept apart).
	 *
	 * @param connectionId - The connection.
	 * @returns Its secrets, or undefined for an unknown id.
	 */
	secretsOf(connectionId: string): Record<string, string> | undefined;
}

/** One stored connection: the row and its secrets. */
interface IRow {
	connection: Omit<IConnection, 'usedBy' | 'canEdit'>;
	secrets: Record<string, string>;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The caller when none is seeded. */
const DEFAULT_CONTEXT: IAgentConnectionsContext = {
	user: { id: 'me', name: 'You' },
	homeTeam: null,
	teamsAdministered: [],
	workspace: { id: 'workspace', name: 'Workspace' },
	workspaceAdmin: false,
};

/** How many trailing characters of a secret the hint keeps. */
const HINT_LENGTH = 4;

/** The field a type with scopes lists what a connection allows in (the server keeps it as the row's scopes). */
const SCOPES_FIELD = 'scopes';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The refusal for a level the caller may not write.
 *
 * @param level - The level.
 * @returns The sentence.
 */
function levelRefusal(level: LevelRef): string {
	if (level.kind === 'org') return 'Only a workspace admin changes the workspace connections';
	return 'Only a team admin changes the team connections';
}

/**
 * The hint for a set of secrets: the last characters of the first one long enough.
 *
 * @param secrets - The secret fields.
 * @returns The hint, or undefined.
 */
function hintOf(secrets: Record<string, string>): string | undefined {
	const first = Object.values(secrets).find((value) => value.length > HINT_LENGTH);
	return first ? first.slice(-HINT_LENGTH) : undefined;
}

/**
 * The scopes a connection's fields list: what a connection of a type with
 * scopes allows.
 *
 * @param fields - The non-secret fields.
 * @returns The names (an empty list allows none), or undefined when the fields list none.
 */
function scopesField(fields: Record<string, unknown>): string[] | undefined {
	const listed = fields[SCOPES_FIELD];
	return Array.isArray(listed) ? listed.filter((scope): scope is string => typeof scope === 'string') : undefined;
}

/**
 * A deep copy of plain data (every value here is JSON: no dates, no functions),
 * so nothing a caller holds can change the stand-in's state behind its back.
 *
 * @param value - The value.
 * @returns Its copy.
 */
function copy<T>(value: T): T {
	return JSON.parse(JSON.stringify(value)) as T;
}

// =============================================================================
// FACTORY
// =============================================================================

/**
 * Creates the in-memory stand-in behind the {@link AgentConnectionsApi} seam.
 *
 * @param options - The seed and the test to run.
 * @returns The stand-in.
 */
export function createMemoryAgentConnectionsApi(options: IMemoryAgentConnectionsOptions = {}): MemoryAgentConnectionsApi {
	// The caller, the types, and deep copies of the seeded agents and connections
	const ctx: IAgentConnectionsContext = { ...DEFAULT_CONTEXT, ...options.context };
	const types: IConnectionType[] = [...(options.types ?? [])];
	const agents: IAgent[] = copy(options.agents ?? []);
	const rows = new Map<string, IRow>();
	for (const seed of options.connections ?? []) {
		const { secrets = {}, ...connection } = copy(seed);
		rows.set(connection.id, { connection, secrets });
	}
	let nextId = 1;

	/** Every choice map of every node, for counting and clearing. */
	const allChoices = (): Array<{ user?: string; teams: Record<string, string>; org?: string }> => agents.flatMap((agent) => agent.nodes.map((node) => node.choices));

	/** How many choices name a connection. */
	const usedBy = (connectionId: string): number =>
		allChoices().reduce((count, choices) => count + (choices.user === connectionId ? 1 : 0) + Object.values(choices.teams).filter((id) => id === connectionId).length + (choices.org === connectionId ? 1 : 0), 0);

	/** A row as the caller sees it: with its use count and whether they may change it. */
	const view = (row: IRow): IConnection => ({ ...copy(row.connection), usedBy: usedBy(row.connection.id), canEdit: canWriteLevel(row.connection.level, ctx) });

	/** The row of an id the caller may change, or a refusal. */
	const writable = (connectionId: string): IRow => {
		// It must exist, and its owner level must be the caller's to write
		const row = rows.get(connectionId);
		if (!row) throw new Error(`No connection ${connectionId}`);
		if (!canWriteLevel(row.connection.level, ctx)) throw new Error(levelRefusal(row.connection.level));
		return row;
	};

	/** The owner's display name for a level. */
	const ownerName = (level: LevelRef): string => (level.kind === 'user' ? ctx.user.name : levelHeading(level, ctx).replace(/^(Team|Workspace) /, ''));

	/** Whether the caller sees a level's connections: a team's only as its member (home team) or its admin. */
	const visible = (level: LevelRef): boolean => level.kind !== 'team' || ctx.homeTeam?.id === level.teamId || ctx.teamsAdministered.some((team) => team.id === level.teamId);

	return {
		async context() {
			return copy(ctx);
		},

		async connectionTypes() {
			return copy(types);
		},

		async listAgents() {
			return copy(agents);
		},

		async setNodeChoices(agentKey: string, nodeId: string, changes: INodeChoiceChange[]) {
			// Step 1: the node must exist
			const node = agents.find((agent) => agent.key === agentKey)?.nodes.find((candidate) => candidate.nodeId === nodeId);
			if (!node) throw new Error(`No node ${nodeId} in ${agentKey}`);

			// Step 2: every change is checked before any applies, so a refusal changes nothing
			for (const change of changes) {
				if (!canWriteLevel(change.level, ctx)) throw new Error(levelRefusal(change.level));
				// No connection goes back to the default; an id must name one that exists
				if (!change.connectionId) continue;
				const row = rows.get(change.connectionId);
				if (!row) throw new Error(`No connection ${change.connectionId}`);
				// A level chooses only its own connections of the node's type
				if (!sameLevel(row.connection.level, change.level) || row.connection.type !== node.type) throw new Error(`${row.connection.name} cannot be chosen at that level for this node`);
			}

			// Step 3: apply: a connection, or (null) back to the level's default
			for (const change of changes) {
				const id = change.connectionId;
				if (change.level.kind === 'user') {
					if (id) node.choices.user = id;
					else delete node.choices.user;
				} else if (change.level.kind === 'org') {
					if (id) node.choices.org = id;
					else delete node.choices.org;
				} else if (id) {
					node.choices.teams[change.level.teamId] = id;
				} else {
					delete node.choices.teams[change.level.teamId];
				}
			}
		},

		async listConnections() {
			// The caller's own, their home team's and administered teams', and the workspace's: never another team's
			return [...rows.values()].filter((row) => visible(row.connection.level)).map(view);
		},

		async createConnection(input: ICreateConnectionInput) {
			// Step 1: the level must be the caller's to write, and the name the keyring's kind
			if (!canWriteLevel(input.level, ctx)) throw new Error(levelRefusal(input.level));
			const problem = credentialNameProblem(input.name);
			if (problem) throw new Error(`The connection name ${problem}`);

			// Step 2: a fresh id, never a seeded one
			let id = `conn-${nextId++}`;
			while (rows.has(id)) id = `conn-${nextId++}`;

			// Step 3: the row; secrets apart, only their paths and a hint on the row; the scopes its fields list are what it allows
			const secrets = { ...input.secretFields };
			const hint = hintOf(secrets);
			const scopes = scopesField(input.fields);
			const connection: IRow['connection'] = { id, type: input.type, name: input.name.trim(), level: copy(input.level), ownerName: ownerName(input.level), origin: input.origin ?? '', fields: copy(input.fields), secretsSet: Object.keys(secrets), status: 'active', ...(hint !== undefined ? { secretHint: hint } : {}), ...(scopes !== undefined ? { grants: scopes } : {}) };
			const row: IRow = { connection, secrets };
			rows.set(id, row);
			return view(row);
		},

		async updateConnection(connectionId: string, changes: IUpdateConnectionInput) {
			// Step 1: only a connection the caller may change, and a name the keyring accepts
			const row = writable(connectionId);
			if (changes.name !== undefined) {
				const problem = credentialNameProblem(changes.name);
				if (problem) throw new Error(`The connection name ${problem}`);
				row.connection.name = changes.name.trim();
			}

			// Step 2: fields replace, named secrets replace and the rest are kept, origin replaces
			if (changes.fields !== undefined) {
				// Scopes among the fields replace what it allows; none named keeps it, in the field too (as the server answers it)
				const fields = copy(changes.fields);
				const scopes = scopesField(fields);
				if (scopes !== undefined) row.connection.grants = scopes;
				else if (scopesField(row.connection.fields) !== undefined) fields[SCOPES_FIELD] = [...(row.connection.grants ?? [])];
				row.connection.fields = fields;
			}
			if (changes.secretFields !== undefined) {
				row.secrets = { ...row.secrets, ...changes.secretFields };
				row.connection.secretsSet = Object.keys(row.secrets);
				const hint = hintOf(row.secrets);
				if (hint !== undefined) row.connection.secretHint = hint;
			}
			if (changes.origin !== undefined) row.connection.origin = changes.origin;
			return view(row);
		},

		async deleteConnection(connectionId: string) {
			// The row goes, and every choice of it goes back to its level's default
			writable(connectionId);
			rows.delete(connectionId);
			for (const choices of allChoices()) {
				if (choices.user === connectionId) delete choices.user;
				if (choices.org === connectionId) delete choices.org;
				for (const [teamId, id] of Object.entries(choices.teams)) if (id === connectionId) delete choices.teams[teamId];
			}
		},

		async testConnection(target: ConnectionTestTarget) {
			// A connection not added yet: the host's test, else there is none
			if ('input' in target) return options.test ? options.test(copy(target.input)) : { ok: false, available: false, message: 'A connection can be tested once it is added.' };

			// A saved one: unknown fails, known runs the host's test or passes
			const row = rows.get(target.connectionId);
			if (!row) return { ok: false, message: `No connection ${target.connectionId}` };
			const result = options.test ? options.test(view(row)) : { ok: true, available: true, message: 'Connected. The test passed.' };
			row.connection.lastTest = { ok: result.ok, at: new Date().toISOString(), ...(result.message !== undefined ? { message: result.message } : {}) };
			return result;
		},

		async allowAccess(connectionId: string, scopes: string[]) {
			// The grant widens to cover the scopes (the person consented); fields that list what it allows list the same
			const row = writable(connectionId);
			row.connection.grants = [...new Set([...(row.connection.grants ?? []), ...scopes])];
			if (scopesField(row.connection.fields) !== undefined) row.connection.fields = { ...row.connection.fields, [SCOPES_FIELD]: [...row.connection.grants] };
			return view(row);
		},

		secretsOf(connectionId: string) {
			const row = rows.get(connectionId);
			return row ? { ...row.secrets } : undefined;
		},
	};
}
