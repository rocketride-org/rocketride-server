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
// CONNECT — KEYRING (the connection a direct record logs in with)
// =============================================================================
//
// The database nodes hold no host, user or password: each fetches them from
// the keyring connection chosen for it when it starts. A
// direct saved connection therefore names a keyring connection by
// `connectionId` and stores no secret; the resolver chooses that connection
// for the temp pipeline's node before the pipeline starts (resolver.ts).
//
// Records saved before that still carry the node's old login fields, the
// password among them, in the user's server store. Every app the user runs
// can read that store, so this module also moves such a record into a
// keyring connection: it creates the connection from the record's host,
// port, user, password and database, then hands back the record rewritten
// to name the connection, with every login field removed. Each record is its
// own create-and-rewrite: one that fails leaves the others alone and is
// named in the result.
//
// Nothing here logs or returns a password: the log lines name a record by
// its id and name, and a failure's message has the record's password masked
// should a server ever echo it.
// =============================================================================

import { useSyncExternalStore } from 'react';
import type { CreateCredentialParams, CredentialRecord, CredentialSummary, RocketRideClient } from 'rocketride';
import type { DirectConnection, SavedSqlConnection } from './savedConnections';

// =============================================================================
// CONSTANTS
// =============================================================================

/**
 * The node config keys that belong to the connection now, never to the
 * node: the old login fields, and the TLS and read-only fields of the
 * database credential types (the forms the database nodes declare).
 */
const LOGIN_FIELDS: ReadonlySet<string> = new Set(['host', 'port', 'user', 'password', 'sslmode', 'sslrootcert', 'readUser', 'readPassword']);

/** The port a moved record's connection takes when the record named none, by credential type. */
const DEFAULT_PORTS: Readonly<Record<string, number>> = { postgres: 5432, mysql: 3306, mariadb: 3306 };

/** The access tier every database node asks its connection for (its `credentials.scopes`). */
const WRITE_SCOPE = 'write';

/** The longest connection name the keyring accepts. */
const CONNECTION_NAME_MAX = 64;

/** What a masked password reads as in a failure message. */
const MASK = '***';

/**
 * The names a create may take: the record's own, then `-2` up to this. A
 * connection made for a record whose rewrite never landed keeps the
 * record's name, so the next move takes the next free one.
 *
 * The free name is found by listing the person's connections, never by
 * reading a refusal: a taken name reaches the client with no code or field
 * of its own on either server (TASK_INVALID_ARGUMENT, the command's own
 * words; on the hosted keyring not even a name), so no wording can be
 * relied on.
 */
const MAX_NAME_ATTEMPTS = 9;

/** The sidebar banner's words while any direct record still holds a password. */
export const MOVE_BANNER_TEXT = 'Saved passwords here are stored in your workspace settings. Move them into connections, which keep them encrypted.';

/** The per-record action's words. */
export const MOVE_ONE_LABEL = 'Move these settings into a connection';

// =============================================================================
// TYPES
// =============================================================================

/**
 * The keyring calls this app makes, over the person's own level only: a
 * direct record's connection is always one the person owns, since a level
 * can choose only its own connections for a node.
 */
export interface SqlKeyring {
	/**
	 * The person's own connections, of one credential type when given.
	 *
	 * @param type - The credential type (`postgres`), or undefined for every type.
	 * @returns The connections; none carries a secret.
	 */
	list(type?: string): Promise<CredentialRecord[]>;
	/**
	 * Adds a connection.
	 *
	 * @param params - The create parameters (scope `user`).
	 * @returns The new connection's summary.
	 */
	create(params: CreateCredentialParams): Promise<CredentialSummary>;
	/**
	 * Adds scopes or targets to what a connection allows.
	 *
	 * @param connectionId - The connection.
	 * @param scopes - What it should allow, at least one.
	 * @returns The connection as it now is.
	 */
	allow(connectionId: string, scopes: string[]): Promise<CredentialRecord>;
	/**
	 * Removes a connection: only one a discarded move just made, which no record ever named.
	 *
	 * @param connectionId - The connection.
	 */
	delete(connectionId: string): Promise<void>;
	/**
	 * The credential type a database node declares in the services catalog.
	 *
	 * @param provider - The node's provider (`db_postgres`).
	 * @returns The type, or undefined when the node declares none.
	 */
	credentialType(provider: string): Promise<string | undefined>;
}

/** Where a saved connection stands with the keyring. */
export type ConnectionNeed =
	/** Openable: a pipeline-bound record, or a direct one naming a listed connection. */
	| 'ready'
	/** A direct record that still holds a password: it can be moved into a connection. */
	| 'move'
	/** A direct record with no connection it can use: none named, or the one named is gone. */
	| 'needs-connection';

/** A record that could not be moved, and why. */
export interface MoveFailure {
	/** The record's id. */
	id: string;
	/** The record's name, as the sidebar shows it. */
	name: string;
	/** Why, in words a person reads; never the password. */
	message: string;
}

/** A new connection's fields as the connection editor holds them: text as typed. */
export interface LoginDraft {
	/** The database server's host. */
	host: string;
	/** Its port, as typed ('' for the type's usual port). */
	port: string;
	/** The user the connection logs in as. */
	user: string;
	/** That user's password. */
	password: string;
	/** The TLS mode ('' for the type's default). */
	sslmode: string;
	/**
	 * The CA certificate an old record named, carried into the connection
	 * as it was; absent for one that trusts the system's certificates. The
	 * editor has no field for it.
	 */
	sslrootcert?: string;
}

/** What a moved record's connection is made from. */
export interface RecordLogin {
	/** The database server's host. */
	host: string;
	/** Its port. */
	port: number;
	/** The user the connection logs in as. */
	user: string;
	/** That user's password. */
	password: string;
	/** The database the record's node opens; the connection must allow it. */
	database: string;
	/** The TLS mode, when the record named one. */
	sslmode?: string;
	/** The CA certificate, when the record named one. */
	sslrootcert?: string;
}

// =============================================================================
// READING A RECORD'S CONFIG
// =============================================================================

/**
 * Whether a value is a plain object (a profile block of an old config).
 *
 * @param value - Any value.
 * @returns True for a non-array object.
 */
function isBlock(value: unknown): value is Record<string, unknown> {
	return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * The short name of a config key: the part after its last dot, as the
 * engine reads `postgresdb.host` as `host`.
 *
 * @param key - A config key.
 * @returns Its short name.
 */
function shortName(key: string): string {
	return key.slice(key.lastIndexOf('.') + 1);
}

/**
 * Reads one field of a node config in any of the shapes a saved record may
 * hold: flat at the root (bare or dotted), or inside an old profile block
 * (the selected profile first, then any other block).
 *
 * @param config - The record's node config.
 * @param name - The field's short name (`host`).
 * @returns The value, or undefined when the config holds none.
 */
export function readConfigField(config: Record<string, unknown>, name: string): unknown {
	// Step 1: the root, where a current (flat) config keeps every field
	for (const [key, value] of Object.entries(config)) {
		if (shortName(key) === name && !isBlock(value)) return value;
	}

	// Step 2: the old profile form, the selected profile's block before any other
	const profile = typeof config.profile === 'string' ? config.profile : undefined;
	const blocks = [profile !== undefined ? config[profile] : undefined, ...Object.values(config)].filter(isBlock);
	for (const block of blocks) {
		for (const [key, value] of Object.entries(block)) {
			if (shortName(key) === name) return value;
		}
	}
	return undefined;
}

/**
 * Whether a record's node config is in the old profile form: a root
 * `profile` key, the selector every database node's old config named its
 * profile by (`{"profile": "default", "default": {...}}`). A server that
 * does not convert that form refuses a node started with it. A current
 * config is nested by the node's own groups (`postgresdb: {...}`) and has no
 * `profile` key, so a group alone is not the old form.
 *
 * @param config - The record's node config.
 * @returns True for the old profile form.
 */
export function isOldProfileForm(config: Record<string, unknown>): boolean {
	return Object.prototype.hasOwnProperty.call(config, 'profile');
}

/**
 * A node config without its login fields, at the root and inside every old
 * profile block, so a rewritten record stores no secret in any shape.
 *
 * @param config - The record's node config.
 * @returns A copy without the login fields.
 */
export function withoutLogin(config: Record<string, unknown>): Record<string, unknown> {
	const kept: Record<string, unknown> = {};
	for (const [key, value] of Object.entries(config)) {
		// A login field at the root goes, bare or dotted
		if (LOGIN_FIELDS.has(shortName(key))) continue;
		// A profile block keeps its other fields
		kept[key] = isBlock(value) ? Object.fromEntries(Object.entries(value).filter(([name]) => !LOGIN_FIELDS.has(shortName(name)))) : value;
	}
	return kept;
}

/**
 * Whether a value is an environment reference (`${ROCKETRIDE_PG_PASSWORD}`),
 * as an older record may hold: a name, not a password stored in the record
 * (no pipeline takes one now, so it is never carried into the keyring).
 *
 * @param value - A config value.
 * @returns True for a reference.
 */
function isEnvReference(value: string): boolean {
	return /^\$\{[^}]+\}$/.test(value.trim());
}

/**
 * The literal password a record's config holds, if any. An environment
 * reference is not one: the record never held the secret itself.
 *
 * @param conn - A saved connection.
 * @returns The password, or undefined.
 */
function passwordOf(conn: SavedSqlConnection): string | undefined {
	if (conn.mode !== 'direct') return undefined;
	const value = readConfigField(conn.config, 'password');
	return typeof value === 'string' && value.length > 0 && !isEnvReference(value) ? value : undefined;
}

// =============================================================================
// WHERE A RECORD STANDS
// =============================================================================

/**
 * Whether a saved connection still holds a password in the user's store.
 *
 * @param conn - A saved connection.
 * @returns True for a direct record whose config holds a literal password.
 */
export function holdsPassword(conn: SavedSqlConnection): boolean {
	return passwordOf(conn) !== undefined;
}

/**
 * Whether any saved connection still holds a password: the sidebar's banner
 * shows whenever this is true, whichever record is open.
 *
 * @param list - The saved connections.
 * @returns True when at least one record holds a password.
 */
export function anyHoldsPassword(list: readonly SavedSqlConnection[]): boolean {
	return list.some(holdsPassword);
}

/**
 * Whether the records a move could not take need a banner of their own. The
 * password banner names them while it shows, but it shows only while some
 * record holds a password: once the last one is deleted or edited during
 * its move, the failures (a discarded move, a connection left to clean up)
 * would go with it, unseen.
 *
 * @param failureCount - How many move failures are waiting to be seen.
 * @param passwordBannerShown - Whether the password banner shows.
 * @returns True when the failures must show on their own.
 */
export function failuresNeedOwnBanner(failureCount: number, passwordBannerShown: boolean): boolean {
	return failureCount > 0 && !passwordBannerShown;
}

/**
 * Where a saved connection stands with the keyring.
 *
 * @param conn - A saved connection.
 * @param listed - The ids of the person's own connections, or null while
 *                 they are not known (a named connection is then taken as present).
 * @returns `move` for a record holding a password, `needs-connection` for a
 *          direct record naming no connection or one no longer listed, else `ready`.
 */
export function connectionNeed(conn: SavedSqlConnection, listed: ReadonlySet<string> | null): ConnectionNeed {
	// Step 1: a pipeline-bound record logs in through its pipeline's own choices
	if (conn.mode !== 'direct') return 'ready';

	// Step 2: a password still in the store is moved before anything else
	if (holdsPassword(conn)) return 'move';

	// Step 3: a direct record must name a connection that still exists
	if (!conn.connectionId) return 'needs-connection';
	if (listed !== null && !listed.has(conn.connectionId)) return 'needs-connection';
	return 'ready';
}

// =============================================================================
// THE CONNECTION A RECORD MOVES INTO
// =============================================================================

/**
 * A keyring connection name for a record: the record's name in the
 * characters the keyring accepts (letters, digits, `-`, `_`), with the start
 * of the record's id after it so two records of one name never collide.
 *
 * @param recordName - The record's name.
 * @param recordId - The record's id.
 * @param attempt - Which try this is: 1 for the record's own name, 2 and up
 *                  for the name with `-<attempt>` after it.
 * @returns A name of at most 64 characters.
 */
export function connectionNameFor(recordName: string, recordId: string, attempt = 1): string {
	// Step 1: the id's start, letters and digits only, and the attempt after it from the second try on
	const id = recordId.replace(/[^A-Za-z0-9]/g, '').slice(0, 8) || 'conn';
	const suffix = attempt > 1 ? `${id}-${attempt}` : id;

	// Step 2: the name, every run of refused characters one dash
	const slug = recordName.replace(/[^A-Za-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '') || 'sql';
	return `${slug.slice(0, CONNECTION_NAME_MAX - suffix.length - 1)}-${suffix}`;
}

/** A connection a direct save created, kept in case that save's write fails and is retried. */
export interface CreatedForRetry {
	/** The connection's id. */
	connectionId: string;
	/** What it was made from: the connection type and the login, database included. */
	madeFrom: string;
}

/**
 * The connection a direct save logs in with when it makes one. A save whose
 * connection was created but whose settings write failed keeps the editor
 * open; retried with the same type and login, it reuses that connection
 * rather than create a second one, as long as a fresh listing still holds
 * it: one deleted meanwhile is replaced, and a listing that fails is that
 * failure, so the save never names a connection it cannot confirm. A retry
 * with a changed login makes a new one, so a stale password is never reused.
 *
 * @param held - The connection this editor session's last save created, held across renders (a React ref).
 * @param madeFrom - What this save would make it from (see {@link CreatedForRetry.madeFrom}).
 * @param create - Makes the connection.
 * @param list - Lists the person's connections of the type, fresh; it throws when the listing fails.
 * @returns The connection's id.
 */
export async function connectionForSave(
	held: { current: CreatedForRetry | null },
	madeFrom: string,
	create: () => Promise<CredentialSummary>,
	list: () => Promise<readonly { id: string }[]>,
): Promise<string> {
	if (held.current && held.current.madeFrom === madeFrom) {
		const kept = held.current.connectionId;
		let rows: readonly { id: string }[];
		try {
			rows = await list();
		} catch (err) {
			throw new Error(`Could not read your connections, so the one this save made cannot be checked: ${messageOf(err)}. Try again.`);
		}
		if (rows.some((row) => row.id === kept)) return kept;
		// Deleted since the save that made it: a replacement is made below
		held.current = null;
	}
	const created = await create();
	held.current = { connectionId: created.id, madeFrom };
	return created.id;
}

/**
 * Creates a record's connection under the first name the person does not
 * already have among their connections of the type: the record's own, then
 * `-2`, `-3` … A name is taken when an earlier create succeeded and its
 * record's rewrite never landed (the store write failed, the tab closed, two
 * realms raced). The existing connection is never reused: its password
 * cannot be compared with the record's. A refusal is thrown as it is: should
 * another realm take the name between the listing and the create, this move
 * fails once and the next one lists again.
 *
 * @param keyring - The keyring calls.
 * @param type - The credential type.
 * @param recordName - The record's name.
 * @param recordId - The record's id.
 * @param login - What the connection is made from.
 * @returns The new connection's summary.
 * @throws What the keyring refused, or when every name the record may take is taken.
 */
export async function createRecordConnection(keyring: SqlKeyring, type: string, recordName: string, recordId: string, login: RecordLogin): Promise<CredentialSummary> {
	// Step 1: the names the person's connections of this type already hold
	const taken = new Set((await keyring.list(type)).map((row) => row.name));

	// Step 2: the first free one, then the create
	for (let attempt = 1; attempt <= MAX_NAME_ATTEMPTS; attempt++) {
		const name = connectionNameFor(recordName, recordId, attempt);
		if (!taken.has(name)) return keyring.create(connectionCreateParams(type, name, login));
	}
	throw new Error(`you already have connections named for this record up to -${MAX_NAME_ATTEMPTS}; delete the unused ones and move it again`);
}

/**
 * The port a record names, as an integer, or the credential type's usual
 * port when it names none.
 *
 * @param value - The record's `port` value.
 * @param type - The credential type.
 * @returns The port.
 * @throws When the record names a port that is not one, or none and the type has no usual port.
 */
function portOf(value: unknown, type: string): number {
	// Step 1: none named takes the type's usual port
	if (value === undefined || value === null || value === '') {
		const fallback = DEFAULT_PORTS[type];
		if (fallback === undefined) throw new Error('it names no port');
		return fallback;
	}

	// Step 2: a number or a numeric string between 1 and 65535
	const port = typeof value === 'number' ? value : Number(String(value).trim());
	if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('its port is not a port number');
	return port;
}

/**
 * The text of a config value, trimmed, or '' for anything that is not text.
 *
 * @param value - A config value.
 * @returns The text.
 */
function textOf(value: unknown): string {
	if (typeof value === 'number') return String(value);
	return typeof value === 'string' ? value.trim() : '';
}

/**
 * What a record's connection is made from: its host, port, user, password
 * and database, with its TLS fields when present.
 *
 * @param conn - A direct record that holds a password.
 * @param type - The credential type its node declares.
 * @returns The login.
 * @throws When the record lacks a field the connection needs, in words naming it.
 */
export function recordLoginOf(conn: DirectConnection, type: string): RecordLogin {
	// Step 1: the fields a database connection requires
	const host = textOf(readConfigField(conn.config, 'host'));
	const user = textOf(readConfigField(conn.config, 'user'));
	const database = textOf(readConfigField(conn.config, 'database'));
	const password = passwordOf(conn);
	if (!host) throw new Error('it names no host');
	if (!user) throw new Error('it names no user');
	if (!database) throw new Error('it names no database');
	if (!password) throw new Error('it holds no password');

	// Step 2: the TLS fields ride along only when the record named them
	const sslmode = textOf(readConfigField(conn.config, 'sslmode'));
	const sslrootcert = textOf(readConfigField(conn.config, 'sslrootcert'));
	return {
		host,
		port: portOf(readConfigField(conn.config, 'port'), type),
		user,
		password,
		database,
		...(sslmode ? { sslmode } : {}),
		...(sslrootcert ? { sslrootcert } : {}),
	};
}

/**
 * The editor's starting fields for a new connection: a record that still
 * holds its old login starts from it, so saving moves it; any other record
 * starts empty. An environment reference is not carried as a password: the
 * editor cannot resolve it, so the person types the password. The record's
 * CA certificate rides along when it names one.
 *
 * @param conn - The record being edited, or null for a new one.
 * @returns The draft.
 */
export function loginDraftOf(conn: SavedSqlConnection | null): LoginDraft {
	if (conn?.mode !== 'direct') return { host: '', port: '', user: '', password: '', sslmode: '' };
	const text = (name: string): string => textOf(readConfigField(conn.config, name));
	const sslrootcert = text('sslrootcert');
	return { host: text('host'), port: text('port'), user: text('user'), password: passwordOf(conn) ?? '', sslmode: text('sslmode'), ...(sslrootcert ? { sslrootcert } : {}) };
}

/**
 * A new connection's login from the editor's fields.
 *
 * @param draft - The fields as typed.
 * @param type - The credential type.
 * @param database - The database the record's node opens.
 * @returns The login.
 * @throws When a required field is empty or the port is not a port, in words naming the field.
 */
export function loginFromDraft(draft: LoginDraft, type: string, database: string): RecordLogin {
	// Step 1: the fields a database connection requires
	const host = draft.host.trim();
	const user = draft.user.trim();
	if (!host) throw new Error('Enter the database server\'s host.');
	if (!user) throw new Error('Enter the user the connection logs in as.');
	if (!draft.password) throw new Error('Enter that user\'s password.');

	// Step 2: the port as typed, or the type's usual one; TLS only when chosen
	let port: number;
	try {
		port = portOf(draft.port.trim(), type);
	} catch {
		throw new Error('Enter the port the database server listens on.');
	}
	const sslmode = draft.sslmode.trim();
	const sslrootcert = draft.sslrootcert?.trim() ?? '';
	return { host, port, user, password: draft.password, database, ...(sslmode ? { sslmode } : {}), ...(sslrootcert ? { sslrootcert } : {}) };
}

/**
 * Whether a connection allows the write tier every database node asks its
 * connection for. One that does not cannot be named by a direct record,
 * and this app never grants it: that changes what the connection may do,
 * which is its owner's decision.
 *
 * @param row - One of the person's connections.
 * @returns True when its scopes include `write`.
 */
export function allowsWrite(row: Pick<CredentialRecord, 'scopes'>): boolean {
	return (row.scopes ?? []).includes(WRITE_SCOPE);
}

/**
 * The create parameters of a connection: the person's own level, allowing
 * the write tier and the record's database, the password as its one secret.
 *
 * @param type - The credential type.
 * @param name - The connection's name.
 * @param login - What it is made from.
 * @returns The parameters for `credentials.create`.
 */
export function connectionCreateParams(type: string, name: string, login: RecordLogin): CreateCredentialParams {
	return {
		type,
		scope: 'user',
		name,
		fields: {
			host: login.host,
			port: login.port,
			user: login.user,
			scopes: [WRITE_SCOPE, login.database],
			...(login.sslmode ? { sslmode: login.sslmode } : {}),
			...(login.sslrootcert ? { sslrootcert: login.sslrootcert } : {}),
		},
		secretFields: { password: login.password },
	};
}

/**
 * A message with a secret masked, so a server that echoed it could never
 * carry it into the sidebar or the log.
 *
 * @param message - The message.
 * @param secret - The secret, or undefined.
 * @returns The message with every occurrence of the secret masked.
 */
function masked(message: string, secret: string | undefined): string {
	return secret ? message.split(secret).join(MASK) : message;
}

/**
 * The words of what a failed call threw.
 *
 * @param err - What it threw.
 * @returns Its message.
 */
function messageOf(err: unknown): string {
	return err instanceof Error ? err.message : String(err);
}

// =============================================================================
// MOVING
// =============================================================================

/**
 * Moves one record into a keyring connection: creates the connection from
 * the record's login, then returns the record rewritten to name it, with
 * every login field removed. The caller commits the rewritten record; until
 * then the stored record is untouched, so a failure changes nothing.
 *
 * @param keyring - The keyring calls.
 * @param conn - A direct record that holds a password.
 * @returns The rewritten record.
 * @throws When the node declares no credential type, the record lacks a
 *         field the connection needs, or the keyring refuses the create; the
 *         message never carries the password.
 */
export async function moveRecordToConnection(keyring: SqlKeyring, conn: DirectConnection): Promise<DirectConnection> {
	return (await moveRecord(keyring, conn)).moved;
}

/**
 * Moves one record into a keyring connection, as moveRecordToConnection
 * does, keeping the connection it made too: a move discarded afterwards
 * removes that connection by its id, and names it should that fail.
 *
 * @param keyring - The keyring calls.
 * @param conn - A direct record that holds a password.
 * @returns The rewritten record and the connection it names.
 * @throws As moveRecordToConnection.
 */
async function moveRecord(keyring: SqlKeyring, conn: DirectConnection): Promise<{ moved: DirectConnection; connection: CredentialSummary }> {
	const secret = passwordOf(conn);
	try {
		// Step 1: the credential type the record's node logs in with
		const type = await keyring.credentialType(conn.provider);
		if (!type) throw new Error(`${conn.provider} declares no connection type`);

		// Step 2: the connection, made from the record's own login
		const login = recordLoginOf(conn, type);
		const connection = await createRecordConnection(keyring, type, conn.name, conn.id, login);

		// Step 3: the record names it and keeps no login field
		const moved: DirectConnection = { id: conn.id, mode: 'direct', name: conn.name, provider: conn.provider, config: withoutLogin(conn.config), connectionId: connection.id };
		return { moved, connection };
	} catch (err) {
		// Whatever failed, its words leave here with the password masked
		throw new Error(masked(messageOf(err), secret));
	}
}

/**
 * Writes one moved record to the store, durably, over the record the move
 * began from (savedConnections.replaceSavedConnectionIfUnchanged).
 *
 * @param original - The record as it was when the move began.
 * @param moved - Its rewrite.
 * @returns True once written; false when the stored record changed or is
 *          gone since the move began, with nothing written.
 * @throws When the write failed.
 */
export type MoveCommit = (original: DirectConnection, moved: DirectConnection) => Promise<boolean>;

/**
 * What a record whose move was discarded reads as: it changed or went away
 * while its connection was being made, so its stored record is kept.
 *
 * @param name - The record's name.
 * @returns The message.
 */
export function discardedMoveMessage(name: string, leftover?: string): string {
	const message = `the migration was discarded for ${name}, because it was changed or deleted while it moved; its stored settings are kept`;
	return leftover === undefined
		? message
		: `${message}. The connection it made, ${leftover}, could not be removed and holds that password: delete it in Settings › Agent Connections`;
}

/**
 * Writes a record the editor saved, and only once the write is through
 * reports it saved and closes the editor. A rejected write keeps the editor
 * open with the error (the password masked), and leaves any connection the
 * save made in place: the write's outcome can be uncertain, and that
 * connection may then hold the login's only copy.
 *
 * @param commit - Writes the record: the owner realm's store write, whose promise settles with the write.
 * @param record - The record saved.
 * @param done - What happens next: the saved and close callbacks, and where an error is shown.
 * @param secret - A password the error must never carry, if the save had one.
 * @returns True when the record was written and the editor closed.
 */
export async function commitThenFinish(
	commit: (conn: SavedSqlConnection) => void | Promise<void>,
	record: SavedSqlConnection,
	done: { onSaved?: (saved: SavedSqlConnection) => void; onClose: () => void; onError: (message: string) => void },
	secret?: string,
): Promise<boolean> {
	try {
		await commit(record);
	} catch (err) {
		done.onError(masked(`The connection could not be saved to your workspace settings: ${messageOf(err)}`, secret));
		return false;
	}
	done.onSaved?.(record);
	done.onClose();
	return true;
}

/**
 * Runs one editor save at a time. A Save pressed while a save is still
 * waiting on its write does nothing, so a second click never mints a second
 * record; a save that settles, written or refused, lets the next one run.
 *
 * @param inFlight - Whether a save is running, held across renders (a React ref).
 * @param setBusy - Shows the save as running (the editor's `saving` state).
 * @param save - The save itself.
 * @returns True when this call ran the save; false when one was already running.
 */
export async function runOneSave(inFlight: { current: boolean }, setBusy: (busy: boolean) => void, save: () => Promise<void>): Promise<boolean> {
	if (inFlight.current) return false;
	inFlight.current = true;
	setBusy(true);
	try {
		await save();
	} finally {
		inFlight.current = false;
		setBusy(false);
	}
	return true;
}

/**
 * The id an editor saves its record under. An edited record keeps its own;
 * a new one gets one id for the whole editor session, so a save retried
 * after an uncertain outcome (the owner realm did not answer in time, its
 * write perhaps still landing) replaces the record a first write may have
 * made, and never adds a second.
 *
 * @param held - The session's id for a new record, held across renders (a React ref); null until the first save.
 * @param editingId - The edited record's id, or undefined for a new record.
 * @param mint - Makes a new id.
 * @returns The id to save under.
 */
export function sessionRecordId(held: { current: string | null }, editingId: string | undefined, mint: () => string): string {
	if (editingId) return editingId;
	held.current ??= mint();
	return held.current;
}

/**
 * What the editor's connection choice becomes once the person's connections
 * are listed: a named connection still listed and allowing write stays; one
 * gone or read-only falls back to a new connection, saying which. A listing
 * that failed (null) says nothing about the named connection, so the choice
 * stays on it with no warning, and no new connection is made in its place.
 *
 * @param current - The choice before the listing: a connection id, or `newChoice`.
 * @param rows - The person's connections of the type, or null when the listing failed.
 * @param newChoice - The choice that means "a new connection".
 * @returns The choice, and why a named connection cannot be used, when it cannot.
 */
export function choiceAfterListing(current: string, rows: readonly CredentialRecord[] | null, newChoice: string): { choice: string; unusable?: 'missing' | 'read-only' } {
	if (current === newChoice || rows === null) return { choice: current };
	const named = rows.find((row) => row.id === current);
	if (named && allowsWrite(named)) return { choice: current };
	return { choice: newChoice, unusable: named ? 'read-only' : 'missing' };
}

/**
 * Claims records for a move, so no record is in two moves at once: the
 * records holding a password that no move in flight holds, their ids added
 * to `inFlight`. "Move all" claims nothing while any move is in flight.
 *
 * @param records - The records asked for.
 * @param inFlight - The ids of the records moving now; the claimed ones are added.
 * @param all - True for "Move all".
 * @returns The records this move may take.
 */
export function claimMoves(records: readonly SavedSqlConnection[], inFlight: Set<string>, all: boolean): SavedSqlConnection[] {
	if (all && inFlight.size > 0) return [];
	const claimed = records.filter((conn) => holdsPassword(conn) && !inFlight.has(conn.id));
	claimed.forEach((conn) => inFlight.add(conn.id));
	return claimed;
}

/**
 * Moves every record that holds a password, one at a time, each its own
 * create-and-rewrite: a record that fails is named in the result and the
 * others go on. A record counts as moved only once its rewrite is written;
 * a failed write, or a record changed or deleted meanwhile, is a failure.
 *
 * @param keyring - The keyring calls.
 * @param list - The saved connections.
 * @param commit - Writes one rewritten record to the store, durably.
 * @returns The records that could not be moved, in list order.
 */
export async function moveAllToConnections(keyring: SqlKeyring, list: readonly SavedSqlConnection[], commit: MoveCommit): Promise<MoveFailure[]> {
	const failures: MoveFailure[] = [];
	for (const conn of list) {
		// Only a direct record still holding a password moves
		if (conn.mode !== 'direct' || !holdsPassword(conn)) continue;
		try {
			// Step 1: its create and its rewrite
			const { moved, connection } = await moveRecord(keyring, conn);

			// Step 2: the rewrite written over the record the move began
			// from; it counts only once the write landed
			let written: boolean;
			try {
				written = await commit(conn, moved);
			} catch (err) {
				throw new Error(masked(`its connection was made, but your workspace settings could not be confirmed saved without its password, so they may still hold it: ${messageOf(err)}`, passwordOf(conn)));
			}
			// Step 3: a discarded move (the record changed or went away while
			// it moved) leaves a connection nothing names, holding the
			// password: it is removed, best effort, and named if that fails.
			// A failed write (above) never removes it: the file may already
			// carry the rewrite, and the connection is then the login's one copy
			if (!written) {
				let leftover: string | undefined;
				try {
					await keyring.delete(connection.id);
				} catch (err) {
					leftover = connection.name;
					console.log('[sql-ui] could not remove the connection a discarded move made', connection.id, messageOf(err));
				}
				throw new Error(discardedMoveMessage(conn.name, leftover));
			}
			console.log('[sql-ui] moved a saved connection into a keyring connection', conn.id, conn.name);
		} catch (err) {
			// One failure is named and leaves every other record alone
			const message = messageOf(err);
			failures.push({ id: conn.id, name: conn.name, message });
			console.log('[sql-ui] could not move a saved connection into a keyring connection', conn.id, conn.name, message);
		}
	}
	return failures;
}

// =============================================================================
// THE KEYRING OVER A CLIENT
// =============================================================================

/**
 * The credential type a full service definition declares in its
 * `credentials` block.
 *
 * @param service - The full service definition.
 * @returns The type, or undefined.
 */
export function credentialTypeOfService(service: unknown): string | undefined {
	if (!isBlock(service) || !isBlock(service.credentials)) return undefined;
	const type = service.credentials.type;
	return typeof type === 'string' && type.length > 0 ? type : undefined;
}

/**
 * The keyring calls over a realm's client: the person's own level only.
 *
 * @param client - The realm's connected client.
 * @returns The keyring calls.
 */
export function keyringFromClient(client: RocketRideClient): SqlKeyring {
	return {
		list: (type) => client.credentials.list({ scope: 'user', ...(type ? { type } : {}) }),
		create: (params) => client.credentials.create(params),
		allow: (connectionId, scopes) => client.credentials.allow(connectionId, scopes),
		delete: (connectionId) => client.credentials.delete(connectionId),
		credentialType: async (provider) => credentialTypeOfService(await client.getService(provider)),
	};
}

// =============================================================================
// THE PERSON'S CONNECTIONS (per realm)
// =============================================================================

/** The ids of the person's own connections, or null while not known. */
let listedIds: ReadonlySet<string> | null = null;
const listedListeners = new Set<() => void>();
/** Monotonic refresh counter: an outdated in-flight listing never wins. */
let listSeq = 0;

/**
 * Re-reads the person's own connections. A failure (a server without the
 * keyring among them) leaves the ids unknown, so no record is marked as
 * needing a connection on a guess.
 *
 * @param keyring - The keyring calls.
 */
export async function refreshListedConnections(keyring: SqlKeyring): Promise<void> {
	const seq = ++listSeq;
	let next: ReadonlySet<string> | null;
	try {
		next = new Set((await keyring.list()).map((row) => row.id));
	} catch (err) {
		console.log('[sql-ui] could not list keyring connections', messageOf(err));
		next = null;
	}
	if (seq !== listSeq) return;
	listedIds = next;
	listedListeners.forEach((fn) => fn());
}

/**
 * Subscribes to the ids of the person's own connections.
 *
 * @returns The ids, or null while not known.
 */
export function useListedConnectionIds(): ReadonlySet<string> | null {
	return useSyncExternalStore(
		(cb) => { listedListeners.add(cb); return () => listedListeners.delete(cb); },
		() => listedIds,
	);
}
