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
//   - the caller sees their own connections, their home team's, those of the
//     teams they administer and the workspace's, never another team's;
//   - names follow the keyring's rule, are stored with their spaces
//     collapsed, and compare without regard to case; one level holds one
//     connection of a type by a name;
//   - a connection is `used` when the caller's lookup of its type and name
//     finds it: their own, else their home team's, else the workspace's,
//     whatever its status (a disabled one found refuses the run, it is not
//     skipped);
//   - what a connection allows travels as `scopes`, a map by the node
//     setting it narrows, never among the fields (`fields.scopes` is refused);
//     each setting a create's map leaves out (every one, with no map) starts
//     allowing everything, as the server starts it, while an empty list
//     given stays empty; an update's map replaces the map whole; a map sent
//     is checked against the type's settings as the server checks it;
//   - an update that names the revision its editor loaded is refused once the
//     row was written since; a seeded row with a revision moves on each write;
//   - a create or update is checked as the server checks it: secret fields of
//     non-empty text, no field both secret and not, only the fields the type
//     declares, a create's holding every required one; each secret field an
//     update sends replaces the one held, the others kept, and `{}` is
//     refused;
//   - secrets are kept apart and never returned: `get` answers only the names
//     of the secret fields a connection holds.
//
// No host uses it: the hosts' seam is the server's (sdkApi.ts). It exists so
// the screens' tests run against the rules without a server.
// =============================================================================

import type { CredentialScopes } from 'rocketride';

import { flattenLeaves, isFlagged } from '../../components/node-config/model';
import { ALL, isScopePattern, scopePatternProblem, textValueOk } from '../../components/node-config/scopes';

import { credentialNameProblem, storedName } from './connectionForm';
import type { AgentConnectionsApi, ConnectionTestTarget, IAgentConnectionsContext, IConnectionRecord, IConnectionTestResult, IConnectionType, ICreateConnectionInput, IUpdateConnectionInput, LevelRef } from './api';
import { nameKey } from './connections';
import { canWriteLevel, levelKey, signInPaths, signInTypeOf, startingScopes, teamName } from './model';

// =============================================================================
// TYPES
// =============================================================================

/** A seeded connection, optionally with the secrets it holds. */
export type IMemoryConnectionSeed = Omit<IConnectionRecord, 'canEdit' | 'used'> & {
	/** Its secret fields (kept apart; only their names are ever returned). */
	secrets?: Record<string, string>;
};

/** Options for {@link createMemoryAgentConnectionsApi}. */
export interface IMemoryAgentConnectionsOptions {
	/** The caller; absent parts take a person with no team who administers nothing. */
	context?: Partial<IAgentConnectionsContext>;
	/** The credential types. */
	types?: IConnectionType[];
	/** The connections. */
	connections?: IMemoryConnectionSeed[];
	/** The test a connection, or one not added yet, runs; by default a saved one passes and an unsaved one has no test. */
	test?: (target: IConnectionRecord | ICreateConnectionInput) => IConnectionTestResult;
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
	connection: Omit<IConnectionRecord, 'canEdit' | 'used'>;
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

/** The server's answer for a connection the caller cannot see, or no connection: one answer for both. */
const NOT_YOURS = 'No credential with that id is yours to use';

/** Why the server's `get` does not say which secret fields a connection holds that is not active. */
const HELD_NOT_ACTIVE = 'A connection that is not active opens no secret: enable it to see which secret fields it holds';

/** The server's refusal of secretFields {} in an update: a secret field left out is kept, so it would change nothing. */
const NO_EMPTY_SECRET_FIELDS = "secretFields names at least one secret field: a secret field left out of an update is kept. To remove a connection's secret, delete the connection";

/** The name no field of a connection has: what it allows is kept beside its fields, as `scopes`. */
const SCOPES_FIELD = 'scopes';

/** The server's refusal of scopes among the fields. */
const SCOPES_AMONG_FIELDS = 'fields.scopes is not taken: what a connection allows is sent as scopes';

/** The server's refusal of an update whose revision the row has moved past. */
const REVISION_STALE = 'This connection was changed by someone else since it was opened: reload it and make the change again';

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
 * What is wrong with the secret fields a create or update sends, by the
 * server's rule: an object of non-empty text.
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
 * What is wrong with the secret fields an update removes, by the server's rule:
 * each is a secret field the type declares, and none is required. A field of a
 * credential mode is required only of a connection in that mode: one that
 * moves to another mode removes the old mode's key.
 *
 * @param type - The type, or undefined when the server serves none of that name.
 * @param kind - The type's name.
 * @param cleared - The names removed.
 * @param fields - The non-secret fields the connection will hold: the mode it will state (else the selector's default).
 * @returns The refusal, or null.
 */
function clearedProblem(type: IConnectionType | undefined, kind: string, cleared: readonly string[], fields: Record<string, unknown> = {}): string | null {
	if (!type?.fields) return `${kind} is no credential type this server serves`;
	const sealed = new Map<string, boolean>();
	const leaves = flattenLeaves(type.fields);
	const selectors = new Map(leaves.map((entry) => [entry.path, entry.property.default]));
	const chosen = (entry: (typeof leaves)[number]): boolean => entry.under.every(([selector, branch]) => (fields[selector] ?? selectors.get(selector)) === branch);
	for (const entry of leaves) if (isFlagged(entry.property, 'secret') || entry.property.type === 'oauth2') sealed.set(entry.path, isFlagged(entry.property, 'required') && chosen(entry));
	const unknown = cleared.filter((name) => !sealed.has(name)).sort();
	if (unknown.length > 0) return `clearSecretFields names ${unknown.join(', ')}: no secret field of a ${kind} connection, which takes ${[...sealed.keys()].join(', ') || 'none'}`;
	const required = cleared.filter((name) => sealed.get(name)).sort();
	if (required.length > 0) return `A ${kind} connection requires ${required.join(', ')}: a required secret field can be replaced, never removed`;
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
 * What is wrong with the fields a create or update sends for a type, by the
 * server's rule: each is a field the type declares under that path, secret or
 * not as it declares, and each kind sent holds every required field of that
 * kind on the branches the fields choose (a credential mode's own fields in
 * that mode only), but for secret fields an update sends as an edit (the held
 * ones are kept).
 *
 * @param type - The type, or undefined when the server serves none of that name.
 * @param kind - The type's name.
 * @param fields - The non-secret fields sent, or undefined.
 * @param secrets - The secret fields sent, or undefined.
 * @param secretsWhole - Whether the secret fields replace those held whole (a create).
 * @returns The refusal, or null when every field is declared and every required one is there.
 */
function declaredProblem(type: IConnectionType | undefined, kind: string, fields: Record<string, unknown> | undefined, secrets: Record<string, unknown> | undefined, secretsWhole = true): string | null {
	if (fields === undefined && secrets === undefined) return null;
	if (!type?.fields) return `${kind} is no credential type this server serves`;

	// The type's fields by path, secret or not, required or not; a sign-in's grant is sealed, as the form sends it. A
	// field of a credential mode is required only in the mode the fields state (else the selector's default)
	const plain = new Map<string, boolean>();
	const sealed = new Map<string, boolean>();
	const leaves = flattenLeaves(type.fields);
	const selectors = new Map(leaves.map((entry) => [entry.path, entry.property.default]));
	const chosen = (entry: (typeof leaves)[number]): boolean => entry.under.every(([selector, branch]) => (fields?.[selector] ?? selectors.get(selector)) === branch);
	for (const entry of leaves) {
		(isFlagged(entry.property, 'secret') || entry.property.type === 'oauth2' ? sealed : plain).set(entry.path, isFlagged(entry.property, 'required') && chosen(entry));
	}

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
 * Whether the secret fields an update gives are every secret field of the credential mode its connection will be in:
 * the server then replaces the held ones whole, so no held key is kept (a key of the mode it leaves among them).
 *
 * @param type - The connection's type.
 * @param fields - The fields after the update, the mode they state among them.
 * @param given - The secret fields the update gives; undefined when it gives none.
 * @returns True when they cover the mode's every secret field, of which it has at least one.
 */
function givesEverySecret(type: IConnectionType | undefined, fields: Record<string, unknown>, given: Record<string, unknown> | undefined): boolean {
	if (!type?.fields || given === undefined) return false;
	const leaves = flattenLeaves(type.fields);
	const selectors = new Map(leaves.map((entry) => [entry.path, entry.property.default]));
	const own = leaves.filter((entry) => (isFlagged(entry.property, 'secret') || entry.property.type === 'oauth2') && entry.under.every(([selector, branch]) => (fields[selector] ?? selectors.get(selector)) === branch));
	return own.length > 0 && own.every((entry) => entry.path in given);
}

/**
 * What a change of credential mode leaves wrong among the secrets the connection would hold, as the server refuses
 * it: a secret field of another mode still held, or a required key of the new mode not held. A sign-in's grant is
 * not asked for (a signed-out connection holds none).
 *
 * @param type - The connection's type.
 * @param kind - Its name, for the refusal.
 * @param fields - The fields after the update, the mode they state among them.
 * @param secrets - The secret fields the connection would hold after the update.
 * @returns The refusal, or null when the secrets fit the mode.
 */
function modeSecretsProblem(type: IConnectionType | undefined, kind: string, fields: Record<string, unknown>, secrets: Record<string, unknown>): string | null {
	if (!type?.fields) return null;
	const leaves = flattenLeaves(type.fields);
	const selectors = new Map(leaves.map((entry) => [entry.path, entry.property.default]));
	const chosen = (entry: (typeof leaves)[number]): boolean => entry.under.every(([selector, branch]) => (fields[selector] ?? selectors.get(selector)) === branch);
	const sealed = leaves.filter((entry) => isFlagged(entry.property, 'secret'));
	const other = sealed.filter((entry) => !chosen(entry) && !isEmptyValue(secrets[entry.path])).map((entry) => entry.path);
	if (other.length > 0) return `The ${kind} connection holds ${other.join(', ')}, a field of another credential mode: its own is ${String(fields.credentialMode ?? selectors.get('credentialMode'))}`;
	const missing = sealed.filter((entry) => chosen(entry) && isFlagged(entry.property, 'required') && isEmptyValue(secrets[entry.path])).map((entry) => entry.path);
	return missing.length > 0 ? `A ${kind} connection needs ${missing.join(', ')} in secretFields` : null;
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
 * What is wrong with a map of what a connection allows, by the server's rule
 * for each setting: one the type declares; a choice allows `*` or a list of
 * its declared choices; a number a range of two numbers, min not above
 * max, within the declared one; text a
 * list of values. The text rule's characters and patterns are the server's
 * alone.
 *
 * @param type - The type, or undefined when the server serves none of that name.
 * @param kind - The type's name.
 * @param scopes - The map sent.
 * @returns The refusal, or null when the map can be saved.
 */
function scopesProblem(type: IConnectionType | undefined, kind: string, scopes: CredentialScopes): string | null {
	const settings = new Map((type?.scopes ?? []).map((setting) => [setting.field, setting]));
	for (const [field, allowed] of Object.entries(scopes)) {
		const setting = settings.get(field);
		if (!setting) return `no ${kind} node lets a connection narrow "${field}"`;
		if (setting.kind === 'choice') {
			if (allowed === ALL) continue;
			if (!Array.isArray(allowed)) return `${setting.title} is a choice: a connection allows "*" or a list of its choices`;
			const known = new Set((setting.choices ?? []).map((choice) => choice.value));
			const unknown = allowed.find((value) => !known.has(value));
			if (unknown !== undefined) return `"${unknown}" is no choice of ${setting.title}`;
		} else if (setting.kind === 'number') {
			if (allowed === null || typeof allowed !== 'object' || Array.isArray(allowed)) return `${setting.title} is a number: a connection allows a range {"min": n, "max": m}`;
			if (!Number.isFinite(allowed.min) || !Number.isFinite(allowed.max) || allowed.min > allowed.max) return 'a range is {"min": n, "max": m}, two numbers, min not above max';
			if ((setting.min !== undefined && allowed.min < setting.min) || (setting.max !== undefined && allowed.max > setting.max)) return `${setting.title} runs from ${setting.min} to ${setting.max}: a connection allows a range within it`;
		} else {
			if (!Array.isArray(allowed)) return `${setting.title} is text: a connection allows a list of values`;
			for (const value of allowed) {
				if (!textValueOk(value, { segment: setting.segment === true })) return `scopes.${field} holds a value no connection can allow`;
				const reason = isScopePattern(value) ? scopePatternProblem(value) : null;
				if (reason !== null) return `scopes.${field} holds a pattern that is not one: ${reason}`;
			}
		}
	}
	return null;
}

/**
 * A deep copy of plain data, so nothing a caller holds can change the stand-in's state behind its back.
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
	// The caller, the types, and deep copies of the seeded connections
	const ctx: IAgentConnectionsContext = { ...DEFAULT_CONTEXT, ...options.context };
	const types: IConnectionType[] = [...(options.types ?? [])];
	const rows = new Map<string, IRow>();
	for (const seed of options.connections ?? []) {
		const { secrets = {}, ...connection } = copy(seed);
		rows.set(connection.id, { connection, secrets });
	}
	let nextId = 1;
	let nextRevision = 1;

	/** The type of a name, as the server serves it; undefined when it serves none of that name. */
	const typeOf = (kind: string): IConnectionType | undefined => types.find((candidate) => candidate.type === kind);

	/** The levels the caller's lookup reads, in order: their own, their home team's, the workspace's. */
	const ladder = (): LevelRef[] => [{ kind: 'user' }, ...(ctx.homeTeam ? [{ kind: 'team' as const, teamId: ctx.homeTeam.id }] : []), { kind: 'org' }];

	/** Whether the caller sees a level's connections: their own, their home team's, the teams they administer, the workspace's. */
	const visible = (level: LevelRef): boolean => level.kind !== 'team' || ctx.homeTeam?.id === level.teamId || ctx.teamsAdministered.some((team) => team.id === level.teamId);

	/** The row a type and name finds for the caller: the first level of their lookup that holds one, whatever its status. */
	const named = (type: string, name: string): IRow | undefined => {
		const key = nameKey(name);
		for (const level of ladder()) {
			const found = [...rows.values()].find((row) => row.connection.type === type && levelKey(row.connection.level) === levelKey(level) && nameKey(row.connection.name) === key);
			if (found) return found;
		}
		return undefined;
	};

	/** A row as the caller sees it: whether they may change it, and whether their lookup finds it. */
	const view = (row: IRow): IConnectionRecord => ({ ...copy(row.connection), canEdit: canWriteLevel(row.connection.level, ctx), used: named(row.connection.type, row.connection.name) === row });

	/** The row of an id the caller may change, or a refusal. */
	const writable = (connectionId: string): IRow => {
		const row = rows.get(connectionId);
		if (!row || !visible(row.connection.level)) throw new Error(NOT_YOURS);
		if (!canWriteLevel(row.connection.level, ctx)) throw new Error(levelRefusal(row.connection.level));
		return row;
	};

	/** The owner's display name for a level. */
	const ownerName = (level: LevelRef): string => (level.kind === 'user' ? ctx.user.name : level.kind === 'team' ? teamName(ctx, level.teamId) : ctx.workspace.name);

	/** Refuses a name another connection of the type already holds at the level (names compared without regard to case). */
	const refuseTaken = (type: string, level: LevelRef, name: string, except?: string): void => {
		const key = nameKey(name);
		const taken = [...rows.values()].some((row) => row.connection.id !== except && row.connection.type === type && levelKey(row.connection.level) === levelKey(level) && nameKey(row.connection.name) === key);
		if (taken) throw new Error(`A ${type} connection named ${storedName(name)} already exists there`);
	};

	return {
		async context() {
			return copy(ctx);
		},

		async connectionTypes() {
			return copy(types);
		},

		async listConnections() {
			return [...rows.values()].filter((row) => visible(row.connection.level)).map(view);
		},

		async createConnection(input: ICreateConnectionInput) {
			// Step 1: the arguments, as the server checks them before anything else
			const problem = credentialNameProblem(input.name);
			if (problem) throw new Error(`The connection name ${problem}`);
			if (SCOPES_FIELD in input.fields) throw new Error(SCOPES_AMONG_FIELDS);
			const refusal = secretsProblem(input.secretFields) ?? apartProblem(input.fields, input.secretFields) ?? declaredProblem(typeOf(input.type), input.type, input.fields, input.secretFields) ?? (input.scopes !== undefined ? scopesProblem(typeOf(input.type), input.type, input.scopes) : null);
			if (refusal) throw new Error(refusal);

			// Step 2: the level must be the caller's to write, and the name free there
			if (!canWriteLevel(input.level, ctx)) throw new Error(levelRefusal(input.level));
			refuseTaken(input.type, input.level, input.name);

			// Step 3: a fresh id, never a seeded one
			let id = `conn-${nextId++}`;
			while (rows.has(id)) id = `conn-${nextId++}`;

			// Step 4: the row; secrets apart
			// What it allows: each setting the map leaves out (every one, with no map) starts allowing everything
			const scopes = { ...startingScopes(typeOf(input.type)?.scopes ?? []), ...copy(input.scopes ?? {}) };
			const connection: IRow['connection'] = { id, type: input.type, name: storedName(input.name), level: copy(input.level), ownerName: ownerName(input.level), fields: copy(input.fields), scopes, status: 'active' };
			const row: IRow = { connection, secrets: { ...input.secretFields } };
			rows.set(id, row);
			return view(row);
		},

		async updateConnection(connectionId: string, changes: IUpdateConnectionInput) {
			// Step 1: the arguments, as the server checks them first
			if (changes.name === undefined && changes.fields === undefined && changes.secretFields === undefined && changes.clearSecretFields === undefined && changes.scopes === undefined && changes.status === undefined) throw new Error('update changes at least one of name, fields, secretFields, clearSecretFields, scopes, status');
			if (changes.name !== undefined) {
				const problem = credentialNameProblem(changes.name);
				if (problem) throw new Error(`The connection name ${problem}`);
			}
			if (changes.fields !== undefined && SCOPES_FIELD in changes.fields) throw new Error(SCOPES_AMONG_FIELDS);
			if (changes.secretFields !== undefined && Object.keys(changes.secretFields).length === 0) throw new Error(NO_EMPTY_SECRET_FIELDS);
			const sealedProblem = changes.secretFields !== undefined ? secretsProblem(changes.secretFields) : null;
			if (sealedProblem) throw new Error(sealedProblem);
			const cleared = changes.clearSecretFields;
			if (cleared !== undefined && (!Array.isArray(cleared) || cleared.length === 0 || !cleared.every((name) => typeof name === 'string' && name.length > 0))) throw new Error('clearSecretFields is a list of the secret fields to remove, at least one, each by name');
			const both = (cleared ?? []).filter((name) => changes.secretFields !== undefined && name in changes.secretFields).sort();
			if (both.length > 0) throw new Error(`${both.join(', ')} cannot be both given in secretFields and removed`);

			// Step 2: only a connection the caller may change; the fields sent are the type's
			const row = writable(connectionId);
			const clearRefusal = cleared !== undefined ? clearedProblem(typeOf(row.connection.type), row.connection.type, cleared, changes.fields ?? row.connection.fields) : null;
			if (clearRefusal) throw new Error(clearRefusal);
			const kept = Object.fromEntries(Object.entries(row.secrets).filter(([name]) => !(cleared ?? []).includes(name)));
			// Every secret field of the mode it will be in, given: they replace the held ones whole, as the server does
			const whole = givesEverySecret(typeOf(row.connection.type), changes.fields ?? row.connection.fields, changes.secretFields);
			const secretsAfter = whole ? { ...changes.secretFields } : changes.secretFields !== undefined || cleared !== undefined ? { ...kept, ...(changes.secretFields ?? {}) } : row.secrets;
			// A change of credential mode is held to the secrets the connection would then hold, as the server holds it
			const changesMode = changes.fields !== undefined && changes.fields.credentialMode !== undefined && changes.fields.credentialMode !== row.connection.fields.credentialMode;
			const modeRefusal = changesMode ? modeSecretsProblem(typeOf(row.connection.type), row.connection.type, changes.fields ?? {}, secretsAfter) : null;
			const refusal = declaredProblem(typeOf(row.connection.type), row.connection.type, changes.fields, changes.secretFields, false) ?? modeRefusal ?? apartProblem(changes.fields ?? row.connection.fields, secretsAfter) ?? (changes.scopes !== undefined ? scopesProblem(typeOf(row.connection.type), row.connection.type, changes.scopes) : null);
			if (refusal) throw new Error(refusal);
			if (changes.name !== undefined) refuseTaken(row.connection.type, row.connection.level, changes.name, row.connection.id);
			// The revision the editor loaded: a row written since is not written
			if (changes.revision !== undefined && changes.revision !== row.connection.revision) throw new Error(REVISION_STALE);

			// Step 3: the name; fields replace; the scopes map replaces; a new grant signs a signed-out sign-in connection in;
			// a status sent enables or disables it
			const type = typeOf(row.connection.type);
			const signsIn = row.connection.status === 'auth_required' && type !== undefined && signInTypeOf(type) !== null && signInPaths(type.fields).some((path) => Boolean(changes.secretFields?.[path]));
			if (changes.name !== undefined) row.connection.name = storedName(changes.name);
			if (changes.fields !== undefined) row.connection.fields = copy(changes.fields);
			if (changes.scopes !== undefined) row.connection.scopes = copy(changes.scopes);
			if (signsIn) row.connection.status = 'active';
			if (changes.status !== undefined) row.connection.status = changes.status;
			if (changes.secretFields !== undefined || cleared !== undefined) row.secrets = secretsAfter;
			// A row that carries a revision moves to the next one on each write
			if (row.connection.revision !== undefined) row.connection.revision = `${row.connection.revision}.${nextRevision++}`;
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
			const row = writable(connectionId);
			rows.delete(row.connection.id);
		},

		async testConnection(target: ConnectionTestTarget) {
			// A connection not added yet: the host's test, else there is none
			if ('input' in target) return options.test ? options.test(copy(target.input)) : { ok: false, available: false, message: 'A connection can be tested once it is added.' };
			// A saved one: unknown fails, known runs the host's test or passes
			const row = rows.get(target.connectionId);
			if (!row) return { ok: false, message: `No connection ${target.connectionId}` };
			return options.test ? options.test(view(row)) : { ok: true, available: true, message: 'Connected. The test passed.' };
		},

		secretsOf(connectionId: string) {
			const row = rows.get(connectionId);
			return row ? { ...row.secrets } : undefined;
		},
	};
}
