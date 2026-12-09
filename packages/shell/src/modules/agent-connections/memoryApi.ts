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
//   - a create or update is checked as the server's `create` and `update`
//     check it (`cmd_credentials.py`), arguments before the level: one
//     secret field of non-empty text (the one key the proxy places), no field
//     both secret and not, and only the fields the type declares under their
//     paths, a create's holding every required one; the fields an update
//     sends replace those held, and each secret field it sends replaces the
//     one held, the others kept (`{}` is refused: it would change nothing;
//     the server's whole replacement on a move of where the key goes is not
//     modelled, as no sending field is); neither takes an origin (where a
//     connection's requests go is its type's), and a new one answers '';
//   - a seeded connection may carry a `problem` (one saved before its type,
//     whose address the type no longer takes): listed with it, and kept as
//     seeded until it is deleted, since only the server decides when one
//     is cleared;
//   - deleting a connection sends every choice of it back to its default;
//   - `usedBy` counts the choices, at every level, that name a connection;
//   - names follow the keyring's rule; secrets are kept apart and never
//     returned (a connection carries only their paths and a short hint).
//
// No host uses it: the hosts' seam is the server's (sdkApi.ts). It exists so
// the screens' tests run against the rules without a server.
// =============================================================================

import { flattenLeaves, isFlagged } from '../../components/node-config/model';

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

/** The server's answer for a connection the caller cannot see, or no connection: one answer for both. */
const NOT_YOURS = 'No credential with that id is yours to use';

/** Why the server's `get` does not say which secret fields a connection holds that is not active. */
const HELD_NOT_ACTIVE = 'A connection that is not active opens no secret: enable it to see which secret fields it holds';

/** The server's refusal of secretFields {} in an update: a secret field left out is kept, so it would change nothing. */
const NO_EMPTY_SECRET_FIELDS = "secretFields names at least one secret field: a secret field left out of an update is kept. To remove a connection's secret, delete the connection";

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
 * The scopes after a form's save, as the server applies them (R254): what is
 * held now, less what the form removed, then what it added, each once.
 *
 * @param held - What the connection allows now.
 * @param loaded - What it allowed when the form loaded.
 * @param saved - What the form saves.
 * @returns The scopes the connection allows after the save.
 */
function editedScopes(held: string[], loaded: string[], saved: string[]): string[] {
	const removed = new Set(loaded.filter((scope) => !saved.includes(scope)));
	const added = saved.filter((scope) => !loaded.includes(scope));
	return [...new Set([...held.filter((scope) => !removed.has(scope)), ...added])];
}

/**
 * What is wrong with the secret fields a create or update sends, by the
 * server's rule (`_sealed_secret`): an object of non-empty text. It may hold
 * several (a database login's password beside its read-only user's, an S3
 * key's session token): the proxy reads every one. `{}` is well formed: a
 * connection holding no secret, which only a type requiring none takes
 * (`declaredProblem` refuses it for a type that requires its key).
 *
 * @param secrets - The secret fields sent.
 * @returns The refusal, or null when they are well formed.
 */
function secretsProblem(secrets: Record<string, unknown>): string | null {
	const values = Object.values(secrets);
	if (!values.every((value) => typeof value === 'string' && value.length > 0)) return "secretFields is an object of the credential's secret fields, each non-empty text";
	return null;
}

/**
 * What is wrong with the secret fields an update removes, by the server's rule
 * (`_check_cleared`): each is a secret field the type declares, and none is required.
 *
 * @param type - The type, or undefined when the server serves none of that name.
 * @param kind - The type's name.
 * @param cleared - The names removed.
 * @returns The refusal, or null.
 */
function clearedProblem(type: IConnectionType | undefined, kind: string, cleared: readonly string[]): string | null {
	if (!type?.fields) return `${kind} is no credential type this server serves`;
	const sealed = new Map<string, boolean>();
	for (const entry of flattenLeaves(type.fields)) if (isFlagged(entry.property, 'secret') || entry.property.type === 'oauth2') sealed.set(entry.path, isFlagged(entry.property, 'required'));
	const unknown = cleared.filter((name) => !sealed.has(name)).sort();
	if (unknown.length > 0) return `clearSecretFields names ${unknown.join(', ')}: no secret field of a ${kind} connection, which takes ${[...sealed.keys()].join(', ') || 'none'}`;
	const required = cleared.filter((name) => sealed.get(name)).sort();
	if (required.length > 0) return `A ${kind} connection requires ${required.join(', ')}: a required secret field can be replaced, never removed`;
	return null;
}

/**
 * What is wrong with the fields a create or update sends for a type, by the
 * server's rule (`_check_declared`): each is a field the type declares under
 * that path, secret or not as it declares, and each kind sent holds every
 * required field of that kind, but for secret fields an update sends as an
 * edit (each replaces its own, the held ones kept). A kind not sent is not
 * checked (an update keeps it).
 *
 * @param type - The type, or undefined when the server serves none of that name.
 * @param kind - The type's name.
 * @param fields - The non-secret fields sent, or undefined.
 * @param secrets - The secret fields sent, or undefined.
 * @param secretsWhole - Whether the secret fields replace those held whole (a create), so every required one is among them.
 * @returns The refusal, or null when every field is declared and every required one is there.
 */
function declaredProblem(type: IConnectionType | undefined, kind: string, fields: Record<string, unknown> | undefined, secrets: Record<string, unknown> | undefined, secretsWhole = true): string | null {
	if (fields === undefined && secrets === undefined) return null;
	if (!type?.fields) return `${kind} is no credential type this server serves`;

	// The type's fields by path, secret or not, required or not; a sign-in's grant is sealed, as the form sends it
	const plain = new Map<string, boolean>();
	const sealed = new Map<string, boolean>();
	for (const entry of flattenLeaves(type.fields)) (isFlagged(entry.property, 'secret') || entry.property.type === 'oauth2' ? sealed : plain).set(entry.path, isFlagged(entry.property, 'required'));

	// Each kind sent: only declared names, and every required one with a value
	for (const [argument, given, declared, what] of [['fields', fields, plain, 'field'], ['secretFields', secrets, sealed, 'secret field']] as const) {
		if (given === undefined) continue;
		const unknown = Object.keys(given).filter((name) => !declared.has(name)).sort();
		if (unknown.length > 0) return `${argument} names ${unknown.join(', ')}: no ${what} of a ${kind} connection, which takes ${[...declared.keys()].join(', ') || 'none'}`;
		// An edit's secret fields: the held ones are kept, so a required one is held
		if (argument === 'secretFields' && !secretsWhole) continue;
		const missing = [...declared].filter(([name, required]) => required && isEmptyValue(given[name])).map(([name]) => name);
		if (missing.length > 0) return `A ${kind} connection needs ${missing.join(', ')} in ${argument}`;
	}
	return null;
}

/**
 * Whether a value counts as left out (the server's `None`, `''`, `[]`, `{}`).
 *
 * @param value - The value.
 * @returns True when empty.
 */
function isEmptyValue(value: unknown): boolean {
	if (value === undefined || value === null || value === '') return true;
	if (Array.isArray(value)) return value.length === 0;
	return typeof value === 'object' && Object.keys(value).length === 0;
}

/**
 * The names both among the fields and among the secret fields: a secret is never also kept in the clear.
 *
 * @param fields - The non-secret fields.
 * @param secrets - The secret fields.
 * @returns The refusal, or null when none is both.
 */
function apartProblem(fields: Record<string, unknown>, secrets: Record<string, unknown>): string | null {
	const both = Object.keys(fields).filter((name) => name in secrets).sort();
	return both.length > 0 ? `${both.join(', ')} cannot be both a secret field and a field` : null;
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

	/** The type of a name, as the server serves it; undefined when it serves none of that name. */
	const typeOf = (kind: string): IConnectionType | undefined => types.find((candidate) => candidate.type === kind);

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
			// Step 1: the arguments, as the server checks them before anything else: a name the keyring
			// accepts, secret fields of non-empty text (several allowed), no field both secret and not, and only the
			// fields the type declares, every required one there
			const problem = credentialNameProblem(input.name);
			if (problem) throw new Error(`The connection name ${problem}`);
			const refusal = secretsProblem(input.secretFields) ?? apartProblem(input.fields, input.secretFields) ?? declaredProblem(typeOf(input.type), input.type, input.fields, input.secretFields);
			if (refusal) throw new Error(refusal);

			// Step 2: the level must be the caller's to write
			if (!canWriteLevel(input.level, ctx)) throw new Error(levelRefusal(input.level));

			// Step 3: a fresh id, never a seeded one
			let id = `conn-${nextId++}`;
			while (rows.has(id)) id = `conn-${nextId++}`;

			// Step 4: the row; secrets apart, only their paths and a hint on the row; the scopes its fields list are what it allows
			const secrets = { ...input.secretFields };
			const hint = hintOf(secrets);
			const scopes = scopesField(input.fields);
			const connection: IRow['connection'] = { id, type: input.type, name: input.name.trim(), level: copy(input.level), ownerName: ownerName(input.level), origin: '', fields: copy(input.fields), secretsSet: Object.keys(secrets), status: 'active', ...(hint !== undefined ? { secretHint: hint } : {}), ...(scopes !== undefined ? { grants: scopes } : {}) };
			const row: IRow = { connection, secrets };
			rows.set(id, row);
			return view(row);
		},

		async updateConnection(connectionId: string, changes: IUpdateConnectionInput) {
			// Step 1: the arguments, as the server checks them first: something to change, a name the
			// keyring accepts, and new secret fields sealed as a create seals them
			if (changes.name === undefined && changes.fields === undefined && changes.secretFields === undefined && changes.clearSecretFields === undefined) throw new Error('update changes at least one of name, fields, secretFields, clearSecretFields');
			if (changes.name !== undefined) {
				const problem = credentialNameProblem(changes.name);
				if (problem) throw new Error(`The connection name ${problem}`);
			}
			// A field left out is kept, so {} would change nothing: refused, as the server refuses it
			if (changes.secretFields !== undefined && Object.keys(changes.secretFields).length === 0) throw new Error(NO_EMPTY_SECRET_FIELDS);
			const sealedProblem = changes.secretFields !== undefined ? secretsProblem(changes.secretFields) : null;
			if (sealedProblem) throw new Error(sealedProblem);
			// The held optional secret fields removed: a list of names, at least one, none of them also given
			const cleared = changes.clearSecretFields;
			if (cleared !== undefined && (!Array.isArray(cleared) || cleared.length === 0 || !cleared.every((name) => typeof name === 'string' && name.length > 0))) throw new Error('clearSecretFields is a list of the secret fields to remove, at least one, each by name');
			const both = (cleared ?? []).filter((name) => changes.secretFields !== undefined && name in changes.secretFields).sort();
			if (both.length > 0) throw new Error(`${both.join(', ')} cannot be both given in secretFields and removed`);

			// Step 2: only a connection the caller may change; each kind of field sent is the type's, the fields
			// holding every required one, and no field is both secret and not as the connection will be
			const row = writable(connectionId);
			const clearRefusal = cleared !== undefined ? clearedProblem(typeOf(row.connection.type), row.connection.type, cleared) : null;
			if (clearRefusal) throw new Error(clearRefusal);
			const kept = Object.fromEntries(Object.entries(row.secrets).filter(([name]) => !(cleared ?? []).includes(name)));
			const secretsAfter = changes.secretFields !== undefined || cleared !== undefined ? { ...kept, ...(changes.secretFields ?? {}) } : row.secrets;
			const refusal = declaredProblem(typeOf(row.connection.type), row.connection.type, changes.fields, changes.secretFields, false) ?? apartProblem(changes.fields ?? row.connection.fields, secretsAfter);
			if (refusal) throw new Error(refusal);

			// Step 3: the name; fields replace; each secret field sent replaces its own, those removed go, the others held kept
			if (changes.name !== undefined) row.connection.name = changes.name.trim();
			if (changes.fields !== undefined) {
				// Scopes among the fields replace what it allows; none named keeps it, in the field too (as the server answers it)
				const fields = copy(changes.fields);
				const scopes = scopesField(fields);
				if (scopes !== undefined && changes.scopesLoaded !== undefined) {
					// As the server does (R254): only this save's removals and additions, applied to what is held now
					row.connection.grants = editedScopes(row.connection.grants ?? [], changes.scopesLoaded, scopes);
					fields[SCOPES_FIELD] = [...row.connection.grants];
				} else if (scopes !== undefined) row.connection.grants = scopes;
				else if (scopesField(row.connection.fields) !== undefined) fields[SCOPES_FIELD] = [...(row.connection.grants ?? [])];
				row.connection.fields = fields;
			}
			if (changes.secretFields !== undefined || cleared !== undefined) {
				row.secrets = secretsAfter;
				row.connection.secretsSet = Object.keys(row.secrets);
				// A removed key leaves no hint of what it held
				const hint = hintOf(row.secrets);
				if (hint !== undefined) row.connection.secretHint = hint;
				else delete row.connection.secretHint;
			}
			return view(row);
		},

		async getConnection(connectionId: string) {
			// One the caller can see, as the list shows it; one they cannot is answered as an unknown id
			const row = rows.get(connectionId);
			if (!row || !visible(row.connection.level)) throw new Error(NOT_YOURS);
			const shown = view(row);
			// Which secret fields it holds, by name, only for an active one: else not known, and said why
			if (row.connection.status !== 'active') return { ...shown, heldUnknown: true as const, heldUnknownReason: HELD_NOT_ACTIVE };
			return { ...shown, secretFieldsHeld: Object.keys(row.secrets).filter((name) => row.secrets[name].trim().length > 0).sort() };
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
