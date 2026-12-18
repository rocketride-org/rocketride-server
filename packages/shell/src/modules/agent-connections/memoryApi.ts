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
// AGENT CONNECTIONS — the seam held in memory
// =============================================================================
//
// An AgentConnectionsApi held in memory, following the rules the seam states
// (api.ts), so the screens and their tests exercise the real behaviour:
//   - a level is written only by whoever may write it: the person their own,
//     a team its admins, the workspace its admins;
//   - the caller sees their own connections, their home team's and the
//     workspace's, never another team's;
//   - each level has one default connection per type: the one it set when a
//     run can use it, else its oldest connection of the type a run can use
//     (so the first it adds is its default with nothing stored, and a
//     deleted or disabled default passes on by itself);
//   - a use resolves by the ladder: the connection of their own the person
//     chose for it, else their default for the type, else their home team's,
//     else the workspace's, else none. A connection that cannot be used (disabled, needing a
//     sign-in, with a `problem`) is skipped at every rung;
//   - a use's picker lists the workspace's, the team's, then the person's
//     own; only the person's own can be chosen, and a team's or workspace's
//     line that is not the one used says why;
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
//   - deleting a connection sends every use that chose it back to the ladder;
//   - `usedBy` counts the caller's uses that resolve to a connection;
//   - names follow the keyring's rule; secrets are kept apart and never
//     returned (a connection carries only their paths and a short hint).
//
// No host uses it: the hosts' seam is the server's (sdkApi.ts). It exists so
// the screens' tests run against the rules without a server.
// =============================================================================

import { flattenLeaves, isFlagged } from '../../components/node-config/model';

import { credentialNameProblem } from './connectionForm';
import type { AgentConnectionsApi, ConnectionTestTarget, IAgentConnectionsContext, IConnection, IConnectionTestResult, IConnectionType, ICreateConnectionInput, IOverview, IUpdateConnectionInput, IUse, IUseOption, IUsing, LevelRef } from './api';
import { canWriteLevel, levelHeading, levelKey, missingScopes } from './model';

// =============================================================================
// TYPES
// =============================================================================

/** A seeded connection, optionally with the secrets it holds. */
export type IMemoryConnectionSeed = Omit<IConnection, 'usedBy' | 'canEdit' | 'isDefault'> & {
	/** Its secret fields (kept apart; only their paths and a hint are ever returned). */
	secrets?: Record<string, string>;
};

/** A seeded use: the node, and what the person chose for it (absent: the ladder decides). */
export type IMemoryUseSeed = Omit<IUse, 'using' | 'missing' | 'options' | 'choice'> & {
	/** A connection of the person's own. */
	choice?: string;
};

/** Options for {@link createMemoryAgentConnectionsApi}. */
export interface IMemoryAgentConnectionsOptions {
	/** The caller; absent parts take a person with no team who administers nothing. */
	context?: Partial<IAgentConnectionsContext>;
	/** The credential types. */
	types?: IConnectionType[];
	/** The uses: every node of an app or agent that reaches a service. */
	uses?: IMemoryUseSeed[];
	/** The connections set as their level's default for their type; a level and type none names takes its oldest usable connection. */
	defaults?: string[];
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
	connection: Omit<IConnection, 'usedBy' | 'canEdit' | 'isDefault'>;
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

/** The person's own level, and the workspace's. */
const USER: LevelRef = { kind: 'user' };
const ORG: LevelRef = { kind: 'org' };

/** The picker's note on the workspace's connection while the team provides one. */
export const TEAM_USED_NOTE = 'team connection is used';

/** The picker's note on a team's or the workspace's connection while the person has their own. */
export const OWN_USED_NOTE = 'your connection is used';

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
 * The scopes after a form's save, as the server applies them: what is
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
	// The caller, the types, and deep copies of the seeded uses and connections
	const ctx: IAgentConnectionsContext = { ...DEFAULT_CONTEXT, ...options.context };
	const types: IConnectionType[] = [...(options.types ?? [])];
	const uses: IMemoryUseSeed[] = copy(options.uses ?? []);
	const rows = new Map<string, IRow>();
	for (const seed of options.connections ?? []) {
		const { secrets = {}, ...connection } = copy(seed);
		rows.set(connection.id, { connection, secrets });
	}
	let nextId = 1;

	// Each level's EXPLICIT default per type, keyed `<level>|<type>`: only what was set. With none set, or
	// when the one set cannot be used, the default is the level's oldest connection of the type a run can use
	const defaults = new Map<string, string>();
	const slot = (level: LevelRef, type: string): string => `${levelKey(level)}|${type}`;
	for (const id of options.defaults ?? []) {
		const row = rows.get(id);
		if (row) defaults.set(slot(row.connection.level, row.connection.type), id);
	}

	/** The type of a name, as the server serves it; undefined when it serves none of that name. */
	const typeOf = (kind: string): IConnectionType | undefined => types.find((candidate) => candidate.type === kind);

	/** The caller's home team as a level, or null without one. */
	const homeLevel = (): LevelRef | null => (ctx.homeTeam ? { kind: 'team', teamId: ctx.homeTeam.id } : null);

	/** Whether a run can use a connection now. */
	const usable = (row: IRow): boolean => row.connection.status === 'active' && !row.connection.problem;

	/** A level's default connection of a type: the one it set when a run can use it, else its oldest a run can use. */
	const defaultAt = (level: LevelRef | null, type: string): IRow | undefined => {
		if (!level) return undefined;
		const key = slot(level, type);
		const named = rows.get(defaults.get(key) ?? '');
		if (named && usable(named)) return named;
		// Rows are kept in the order they were added, so the first is the oldest
		return [...rows.values()].find((row) => slot(row.connection.level, row.connection.type) === key && usable(row));
	};

	/** Whether a connection is its level's default for its type. */
	const isDefault = (row: IRow): boolean => defaultAt(row.connection.level, row.connection.type) === row;

	/** The connection a use resolves to for the caller, by the ladder. */
	const resolve = (use: IMemoryUseSeed): IRow | undefined => {
		// The connection of their own they chose for the use, else their default, else their team's, else the workspace's
		const chosen = use.choice ? rows.get(use.choice) : undefined;
		if (chosen && chosen.connection.level.kind === 'user' && chosen.connection.type === use.type && usable(chosen)) return chosen;
		return defaultAt(USER, use.type) ?? defaultAt(homeLevel(), use.type) ?? defaultAt(ORG, use.type);
	};

	/** How many of the caller's uses resolve to a connection. */
	const usedBy = (connectionId: string): number => uses.filter((use) => resolve(use)?.connection.id === connectionId).length;

	/** A row as the caller sees it: with its use count, whether it is a default, and whether they may change it. */
	const view = (row: IRow): IConnection => ({ ...copy(row.connection), usedBy: usedBy(row.connection.id), isDefault: isDefault(row), canEdit: canWriteLevel(row.connection.level, ctx) });

	/** A connection as a use names it. */
	const usingOf = (row: IRow): IUsing => ({ connectionId: row.connection.id, name: row.connection.name, level: copy(row.connection.level), ownerName: row.connection.ownerName });

	/** A use's picker: the workspace's, the team's, then the person's own. */
	const optionsOf = (use: IMemoryUseSeed): IUseOption[] => {
		const line = (row: IRow, selectable: boolean, note?: string): IUseOption => ({ ...usingOf(row), selectable, isDefault: isDefault(row), canEdit: canWriteLevel(row.connection.level, ctx), ...(note ? { note } : {}) });
		const team = defaultAt(homeLevel(), use.type);
		const org = defaultAt(ORG, use.type);
		const own = [...rows.values()].filter((row) => row.connection.level.kind === 'user' && row.connection.type === use.type && usable(row));
		const lines: IUseOption[] = [];
		// A team's or the workspace's is listed, never chosen: it is used when nothing comes before it
		const ownNote = own.length > 0 ? OWN_USED_NOTE : undefined;
		if (org) lines.push(line(org, false, ownNote ?? (team ? TEAM_USED_NOTE : undefined)));
		if (team) lines.push(line(team, false, ownNote));
		for (const row of own) lines.push(line(row, true));
		return lines;
	};

	/** A use as the caller sees it: resolved, with what is missing and its picker. */
	const seen = (use: IMemoryUseSeed): IUse => {
		const { choice, ...node } = copy(use);
		const row = resolve(use);
		return { ...node, using: row ? usingOf(row) : null, missing: row ? missingScopes(view(row), use, typeOf(use.type)) : [], choice: choice ?? null, options: optionsOf(use) };
	};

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

	/** Whether the caller sees a level's connections: their own, their home team's and the workspace's. */
	const visible = (level: LevelRef): boolean => level.kind !== 'team' || ctx.homeTeam?.id === level.teamId;

	return {
		async overview(): Promise<IOverview> {
			return { ctx: copy(ctx), connections: [...rows.values()].filter((row) => visible(row.connection.level)).map(view), uses: uses.map(seen) };
		},

		async connectionTypes() {
			return copy(types);
		},

		async setUse(agentKey: string, nodeId: string, choice: string | null) {
			// Step 1: the use must exist
			const use = uses.find((candidate) => candidate.agentKey === agentKey && candidate.nodeId === nodeId);
			if (!use) throw new Error(`No node ${nodeId} in ${agentKey}`);

			// Step 2: no choice lets the ladder decide
			if (choice === null) {
				delete use.choice;
				return;
			}

			// Step 3: a connection of the person's own, of the use's type; their default needs no record on the use
			const row = rows.get(choice);
			if (!row) throw new Error(`No connection ${choice}`);
			if (row.connection.level.kind !== 'user' || row.connection.type !== use.type) throw new Error(`${row.connection.name} cannot be chosen for this node: it takes a connection of your own, of its type`);
			if (!usable(row)) throw new Error(`${row.connection.name} cannot be used now, so it cannot be chosen`);
			if (isDefault(row)) delete use.choice;
			else use.choice = choice;
		},

		async setDefault(connectionId: string) {
			// Only whoever may change a connection makes it its level's default
			const row = writable(connectionId);
			defaults.set(slot(row.connection.level, row.connection.type), connectionId);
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
			// The first of its type at its level is that level's default with nothing stored (the oldest usable)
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
					// As the server does: only this save's removals and additions, applied to what is held now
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
			// Step 1: the row goes, and every use that chose it goes back to the ladder
			const row = writable(connectionId);
			rows.delete(connectionId);
			for (const use of uses) if (use.choice === connectionId) delete use.choice;

			// Step 2: a default that was set goes with it; the level's oldest usable connection of the type takes over
			const key = slot(row.connection.level, row.connection.type);
			if (defaults.get(key) === connectionId) defaults.delete(key);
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
