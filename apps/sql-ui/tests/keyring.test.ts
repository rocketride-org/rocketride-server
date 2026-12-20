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
// KEYRING — direct records name a keyring connection and store no secret
// =============================================================================
//
// What these prove: a move leaves no password in the store's written bytes
// or in the log, and one failed record leaves the others alone; a record
// counts as moved only once its rewrite is written, and a move over a record
// edited or deleted meanwhile is discarded; no record is in two moves at
// once; only connections allowing write are offered, and a CA certificate
// is carried into the connection; a record whose connection was deleted
// needs a connection; the temp pipeline's node has its connection chosen
// under the key and node id its run reads, a revival of a deleted record is
// refused, and a changed connection stops the live control first; a start
// never reaches a control of another connection (its project id names the
// connection) and restarts once one running the record's previous settings;
// a record naming no connection starts nothing; a retired record and
// connection pair is forgotten in the keyring once the list without it is
// written; the banner shows whenever any record still holds a password.
// =============================================================================

import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { CreateCredentialParams, CredentialRecord, CredentialSummary, RocketRideClient } from 'rocketride';
import type { DirectConnection, PipelineBoundConnection, SavedSqlConnection } from '../src/connect';
import {
	MOVE_BANNER_TEXT, allowsWrite, anyHoldsPassword, failuresNeedOwnBanner, choiceAfterListing, claimMoves, commitThenFinish, runOneSave, sessionRecordId, connectionForSave, connectionCreateParams, connectionNameFor, connectionNeed, discardedMoveMessage, holdsPassword, loginDraftOf, loginFromDraft,
	moveAllToConnections, moveRecordToConnection, withoutLogin,
} from '../src/connect/keyring';
import type { SqlKeyring } from '../src/connect/keyring';
import {
	deleteSavedConnection, getSavedConnection, getSavedConnections, loadSavedConnections, replaceSavedConnectionIfUnchanged, resetSavedConnections, upsertSavedConnection,
} from '../src/connect/savedConnections';
import { endpointForConnection, releaseDirectEndpoint, resolveEndpoint, revivalFor } from '../src/connect/resolver';
import { setDirectAppId } from '../src/connect';

/** The signed-in account a fake client answers: its organization's developer id names a temp pipeline's namespace. */
const ACCOUNT = () => ({ organization: { developerId: 'acme' } });

// =============================================================================
// FIXTURES
// =============================================================================

/** The passwords the old records hold: none may survive a move anywhere. */
const PASSWORD_A = 'hunter2-alpha';
const PASSWORD_B = 'secret-bravo';
const PASSWORD_C = 'nested-charlie';
const PASSWORD_D = 'echoed-delta';

/** A flat old record (the form's output before keyring connections). */
const RECORD_A: DirectConnection = {
	id: 'aaaa1111-0000',
	name: 'Shop DB',
	mode: 'direct',
	provider: 'rocketride.db_postgres',
	config: { host: 'db.example.com', port: 5433, user: 'shop', password: PASSWORD_A, database: 'shop', table: 'orders', allow_execute: true },
};

/** An old record with no host: its move fails before anything is created. */
const RECORD_B: DirectConnection = {
	id: 'bbbb2222-0000',
	name: 'Broken',
	mode: 'direct',
	provider: 'rocketride.db_mysql',
	config: { user: 'root', password: PASSWORD_B, database: 'crm' },
};

/** An old record in the profile form, with TLS settings. */
const RECORD_C: DirectConnection = {
	id: 'cccc3333-0000',
	name: 'Legacy',
	mode: 'direct',
	provider: 'rocketride.db_mysql',
	config: { profile: 'default', default: { host: 'mysql.local', user: 'app', password: PASSWORD_C, database: 'legacy', sslmode: 'require', table: 't' } },
};

/** An old record whose create the keyring refuses, echoing the password. */
const RECORD_D: DirectConnection = {
	id: 'dddd4444-0000',
	name: 'Echo',
	mode: 'direct',
	provider: 'rocketride.db_postgres',
	config: { host: 'echo.local', user: 'e', password: PASSWORD_D, database: 'echo' },
};

/** A pipeline-bound record: it never moves. */
const PIPELINE: PipelineBoundConnection = {
	id: 'pppp5555-0000',
	name: 'Orders',
	mode: 'pipeline',
	address: 'acme.orders',
	pipelineName: 'Orders',
	nodeId: 'db_postgres_1',
};

/** A record that already names a connection. */
const NAMED: DirectConnection = {
	id: 'nnnn6666-0000',
	name: 'Named',
	mode: 'direct',
	provider: 'rocketride.db_postgres',
	config: { database: 'named' },
	connectionId: 'conn-named',
};

// =============================================================================
// FAKES
// =============================================================================

/**
 * What the client receives when the keyring refuses a taken name: cmd_credentials' own words for the
 * file keyring's refusal of its `name` field (the hosted keyring's names no field and reads only "The
 * keyring does not keep a value this request gives it"). Neither carries a code or field of its own for
 * a taken name, so the move never reads it.
 */
const TAKEN_NAME_TEXT =
	'The keyring does not keep the name given: a name is 1 to 64 letters, digits, "-" or "_", ' +
	'and not one another connection of the type at that level already has';

/**
 * A refusal as the client SDK raises it: a CommandException-shaped error with the packet's code.
 *
 * @param message - The packet's message.
 * @returns The error.
 */
function clientRefusal(message: string): Error {
	return Object.assign(new Error(message), { name: 'CommandException', code: 'TASK_INVALID_ARGUMENT' });
}

/** A create's parameters with nothing but a name and a type, to take a name in a fake keyring. */
const CREATE_STUB: CreateCredentialParams = { type: 'postgres', scope: 'user', name: '', fields: {}, secretFields: {} };

/**
 * A keyring whose names are unique per scope and type, as both servers keep them: list shows every
 * connection, and create refuses a taken name with what the client really receives.
 *
 * @returns The keyring, every create it accepted, and a way to take a name behind its back.
 */
function uniqueNameKeyring(): { keyring: SqlKeyring; created: CreateCredentialParams[]; take: (name: string) => void } {
	const names = new Set<string>();
	const created: CreateCredentialParams[] = [];
	const keyring: SqlKeyring = {
		list: async () => [...names].map((name) => ({ id: `conn-${name}`, name }) as CredentialRecord),
		create: async (params) => {
			if (names.has(params.name)) throw clientRefusal(TAKEN_NAME_TEXT);
			names.add(params.name);
			created.push(params);
			return { id: `conn-${created.length}`, scope: 'user', scopeId: 'u1', scopeName: 'Pat', type: params.type, name: params.name, origin: '', status: 'active' } as CredentialSummary;
		},
		allow: async () => { throw new Error('not used'); },
		delete: async () => { throw new Error('not used'); },
		credentialType: async () => 'postgres',
	};
	return { keyring, created, take: (name) => { names.add(name); } };
}

/** A keyring that records every create and every delete, and refuses RECORD_D's create. */
function fakeKeyring(): { keyring: SqlKeyring; created: CreateCredentialParams[]; deleted: string[] } {
	const created: CreateCredentialParams[] = [];
	const deleted: string[] = [];
	const keyring: SqlKeyring = {
		list: async () => [] as CredentialRecord[],
		create: async (params) => {
			if (params.secretFields.password === PASSWORD_D) throw new Error(`refused: the password ${PASSWORD_D} is too weak`);
			created.push(params);
			return { id: `conn-${created.length}`, scope: 'user', scopeId: 'u1', scopeName: 'Pat', type: params.type, name: params.name, origin: '', status: 'active' } as CredentialSummary;
		},
		allow: async () => { throw new Error('not used'); },
		delete: async (connectionId) => { deleted.push(connectionId); },
		credentialType: async (provider) => (provider === 'rocketride.db_mysql' ? 'mysql' : 'postgres'),
	};
	return { keyring, created, deleted };
}

/**
 * A client whose user store holds `stored` and records the bytes of every
 * write that landed; while `store.failing` is set, every write fails. Its
 * keyring calls (a choice made or a retired pair's choice cleared, its
 * pipeline validated) are recorded in `forgets` in the order made. A start
 * answers a new control id, its database node bound to the connection last
 * chosen for it.
 */
function fakeStoreClient(stored: SavedSqlConnection[]): { client: RocketRideClient; writes: string[]; store: { failing: boolean }; forgets: Array<[string, unknown]> } {
	const writes: string[] = [];
	const forgets: Array<[string, unknown]> = [];
	const store = { failing: false };
	const chosen = new Map<string, string | null>();
	let started = 0;
	const client = {
		getAccountInfo: ACCOUNT,
		fsMkdir: async () => undefined,
		fsReadJson: async () => JSON.parse(JSON.stringify(stored)),
		fsWriteJson: async (_path: string, value: unknown) => {
			if (store.failing) throw new Error('the store is unavailable');
			writes.push(JSON.stringify(value));
		},
		credentials: {
			use: async (agentKey: string, nodeId: string, credentialId: string | null) => {
				forgets.push(['credentials.use', { agentKey, nodeId, credentialId }]);
				chosen.set(nodeId, credentialId);
				return { agentKey, nodeId, choice: credentialId };
			},
		},
		validate: async (options: unknown) => {
			forgets.push(['validate', options]);
			return { errors: [], warnings: [] };
		},
		use: async (spec: { pipeline: { components: Array<{ id: string }> } }) => {
			const nodeId = spec.pipeline.components[1]!.id;
			return { token: `ctl-${++started}`, ignored: [], converged: 'started', credentials: { [nodeId]: chosen.get(nodeId) } };
		},
		terminate: async () => undefined,
	} as unknown as RocketRideClient;
	return { client, writes, store, forgets };
}

/** Every console.log line while a test runs, as text. */
let logged: string[] = [];
const realLog = console.log;

beforeEach(() => {
	logged = [];
	console.log = (...args: unknown[]) => { logged.push(args.map((a) => (a instanceof Error ? a.message : typeof a === 'string' ? a : JSON.stringify(a))).join(' ')); };
	resetSavedConnections();
});

afterEach(() => {
	console.log = realLog;
	resetSavedConnections();
});

// =============================================================================
// MOVING OLD RECORDS
// =============================================================================

describe('moving saved passwords into connections', () => {
	it('leaves no moved password in the written store bytes or the log, and a failure leaves the other records alone', async () => {
		const { client, writes } = fakeStoreClient([RECORD_A, RECORD_B, PIPELINE, RECORD_C, RECORD_D]);
		await loadSavedConnections(client);
		const { keyring, created } = fakeKeyring();

		const failures = await moveAllToConnections(keyring, getSavedConnections(), replaceSavedConnectionIfUnchanged);

		// The two that failed are named, each with why; the password is masked
		assert.deepEqual(failures.map((f) => [f.id, f.name]), [[RECORD_B.id, 'Broken'], [RECORD_D.id, 'Echo']]);
		assert.match(failures[0]!.message, /host/);
		assert.equal(failures[1]!.message, 'refused: the password *** is too weak');

		// What was last written: A and C moved, B, D and the pipeline record untouched
		const bytes = writes.at(-1)!;
		assert.ok(!bytes.includes(PASSWORD_A), 'the moved flat record left its password in the store');
		assert.ok(!bytes.includes(PASSWORD_C), 'the moved profile-form record left its password in the store');
		const written = JSON.parse(bytes) as SavedSqlConnection[];
		assert.deepEqual(written.map((c) => c.id), [RECORD_A.id, RECORD_B.id, PIPELINE.id, RECORD_C.id, RECORD_D.id]);
		assert.deepEqual(written[1], RECORD_B);
		assert.deepEqual(written[2], PIPELINE);
		assert.deepEqual(written[4], RECORD_D);

		// Each moved record names its connection and holds no login field in any shape
		assert.deepEqual(written[0], { id: RECORD_A.id, name: 'Shop DB', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'shop', table: 'orders', allow_execute: true }, connectionId: 'conn-1' });
		assert.deepEqual(written[3], { id: RECORD_C.id, name: 'Legacy', mode: 'direct', provider: 'rocketride.db_mysql', config: { profile: 'default', default: { database: 'legacy', table: 't' } }, connectionId: 'conn-2' });

		// The connections were made from the records' logins, at the person's own level
		assert.deepEqual(created[0], {
			type: 'postgres', scope: 'user', name: 'Shop-DB-aaaa1111',
			fields: { host: 'db.example.com', port: 5433, user: 'shop', scopes: ['write', 'shop'] },
			secretFields: { password: PASSWORD_A },
		});
		assert.deepEqual(created[1], {
			type: 'mysql', scope: 'user', name: 'Legacy-cccc3333',
			fields: { host: 'mysql.local', port: 3306, user: 'app', scopes: ['write', 'legacy'], sslmode: 'require' },
			secretFields: { password: PASSWORD_C },
		});

		// No password of any record, moved or failed, reached the log
		const log = logged.join('\n');
		for (const password of [PASSWORD_A, PASSWORD_B, PASSWORD_C, PASSWORD_D]) assert.ok(!log.includes(password), `the log holds ${password}`);
		assert.match(log, /could not move a saved connection.*Broken/);
	});

	it('moves only records that hold a password: pipeline-bound and named records are left as they are', async () => {
		const { keyring, created } = fakeKeyring();
		const commits: SavedSqlConnection[] = [];
		const failures = await moveAllToConnections(keyring, [PIPELINE, NAMED], async (_original, conn) => { commits.push(conn); return true; });
		assert.deepEqual(failures, []);
		assert.deepEqual(commits, []);
		assert.deepEqual(created, []);
	});

	it('strips login fields at the root, dotted, and inside a profile block', () => {
		assert.deepEqual(
			withoutLogin({ host: 'h', 'mysql.password': 'p', database: 'd', default: { user: 'u', sslrootcert: 'pem', table: 't' } }),
			{ database: 'd', default: { table: 't' } },
		);
	});

	it('moves a record again after a create whose rewrite was lost: the next free name, never the orphan', async () => {
		// A keyring whose names are unique per scope and per type: list shows them, and create refuses a taken one
		// as the client really receives it (no code or field of its own for a taken name)
		const { keyring, created } = uniqueNameKeyring();

		// Step 1: the first move creates its connection, and its rewrite never lands (nothing is committed)
		const lost = await moveRecordToConnection(keyring, RECORD_A);
		assert.equal(lost.connectionId, 'conn-1');

		// Step 2: the record still holds its password, so it moves again, under the next free name
		const moved: SavedSqlConnection[] = [];
		const failures = await moveAllToConnections(keyring, [RECORD_A], async (_original, conn) => { moved.push(conn); return true; });
		assert.deepEqual(failures, []);
		assert.equal(created.length, 2);
		assert.equal(created[1].name, connectionNameFor(RECORD_A.name, RECORD_A.id, 2));
		assert.notEqual(created[1].name, created[0].name);
		// The record names the new connection, not the orphan, and holds no password
		assert.equal(moved.length, 1);
		const rewritten = moved[0] as DirectConnection;
		assert.equal(rewritten.connectionId, 'conn-2');
		assert.equal(holdsPassword(rewritten), false);
	});

	it('picks the free name from the listing, throws a refusal as it is, and gives up when every name is taken', async () => {
		// A refusal, whatever its words, is thrown once and never retried: the next move lists again
		const { keyring, created } = uniqueNameKeyring();
		let tries = 0;
		const refusing: SqlKeyring = { ...keyring, create: async () => { tries++; throw clientRefusal(TAKEN_NAME_TEXT); } };
		await assert.rejects(moveRecordToConnection(refusing, RECORD_A), /does not keep the name given/);
		assert.equal(tries, 1);

		// A name another realm took after the listing: this move fails once, and the next takes the next name
		const racing = uniqueNameKeyring();
		const raced: SqlKeyring = {
			...racing.keyring,
			list: async () => { const rows = await racing.keyring.list(); racing.take(connectionNameFor(RECORD_A.name, RECORD_A.id)); return rows; },
		};
		await assert.rejects(moveRecordToConnection(raced, RECORD_A), /does not keep the name given/);
		const second = await moveRecordToConnection(racing.keyring, RECORD_A);
		assert.equal(racing.created[racing.created.length - 1].name, connectionNameFor(RECORD_A.name, RECORD_A.id, 2));
		assert.equal(holdsPassword(second), false);

		// Every name the record may take is already a connection: no create is tried, and the message says what to do
		for (let attempt = 1; attempt <= 9; attempt++) await keyring.create({ ...CREATE_STUB, name: connectionNameFor(RECORD_A.name, RECORD_A.id, attempt) });
		const before = created.length;
		await assert.rejects(moveRecordToConnection(keyring, RECORD_A), /up to -9; delete the unused ones/);
		assert.equal(created.length, before);
	});

	it('names a connection in the characters the keyring accepts, within 64', () => {
		assert.equal(connectionNameFor('My DB (prod)', '3f2a9c1e-5b7d'), 'My-DB-prod-3f2a9c1e');
		const long = connectionNameFor('x'.repeat(200), 'abcdef0123');
		assert.ok(long.length <= 64 && /^[A-Za-z0-9_-]+$/.test(long));
		const retry = connectionNameFor('x'.repeat(200), 'abcdef0123', 9);
		assert.ok(retry.length <= 64 && retry.endsWith('-abcdef01-9'));
	});

	it('starts the editor\'s new connection from an old record, a password shaped like ${NAME} included, as written', () => {
		assert.deepEqual(loginDraftOf(RECORD_A), { host: 'db.example.com', port: '5433', user: 'shop', password: PASSWORD_A, sslmode: '' });
		const placeholderShaped: DirectConnection = { ...RECORD_A, config: { host: 'h', user: 'u', password: '${ROCKETRIDE_PG_PASSWORD}', database: 'd' } };
		assert.equal(loginDraftOf(placeholderShaped).password, '${ROCKETRIDE_PG_PASSWORD}');
		assert.deepEqual(loginFromDraft({ host: ' h ', port: '', user: 'u', password: 'p', sslmode: '' }, 'postgres', 'd'), { host: 'h', port: 5432, user: 'u', password: 'p', database: 'd' });
		assert.throws(() => loginFromDraft({ host: 'h', port: '99999', user: 'u', password: 'p', sslmode: '' }, 'postgres', 'd'), /port/);
	});

	it('carries an old record\'s CA certificate from the editor\'s draft into the connection it creates', () => {
		const withCa: DirectConnection = { ...RECORD_A, config: { ...RECORD_A.config, sslmode: 'verify-ca', sslrootcert: '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----' } };
		const draft = loginDraftOf(withCa);
		assert.equal(draft.sslrootcert, withCa.config.sslrootcert);
		const login = loginFromDraft(draft, 'postgres', 'shop');
		assert.equal(login.sslrootcert, withCa.config.sslrootcert);
		const params = connectionCreateParams('postgres', 'n', login);
		assert.equal(params.fields?.sslrootcert, withCa.config.sslrootcert);
		assert.equal(params.fields?.sslmode, 'verify-ca');
		// A record naming none sends none: the system's certificates apply
		assert.equal('sslrootcert' in (connectionCreateParams('postgres', 'n', loginFromDraft(loginDraftOf(RECORD_A), 'postgres', 'shop')).fields ?? {}), false);
	});

	it('counts a record as moved only once its rewrite is written: a failed write is a failure, and the list keeps the stored record', async () => {
		const { client, writes, store } = fakeStoreClient([RECORD_A]);
		await loadSavedConnections(client);
		const { keyring, deleted } = fakeKeyring();
		store.failing = true;

		const failures = await moveAllToConnections(keyring, getSavedConnections(), replaceSavedConnectionIfUnchanged);

		// A failed write never removes the connection: the file may already carry the rewrite
		assert.deepEqual(deleted, []);

		// The record is named, why is said, and the password is not in it
		assert.deepEqual(failures.map((f) => f.id), [RECORD_A.id]);
		assert.match(failures[0]!.message, /could not be confirmed saved without its password, so they may still hold it: the store is unavailable/);
		assert.ok(!failures[0]!.message.includes(PASSWORD_A));

		// Nothing landed, and the list shows the record as the store holds it, not as moved
		assert.deepEqual(writes, []);
		assert.deepEqual(getSavedConnection(RECORD_A.id), RECORD_A);
		assert.equal(anyHoldsPassword(getSavedConnections()), true);

		// The log never says it moved, and holds no password
		const log = logged.join('\n');
		assert.ok(!/moved a saved connection/.test(log), 'the log says a record moved whose write failed');
		assert.ok(!log.includes(PASSWORD_A));
	});

	it('makes a store write observable: an upsert rejects when its write fails', async () => {
		const { client, store } = fakeStoreClient([]);
		await loadSavedConnections(client);
		await upsertSavedConnection(NAMED);
		store.failing = true;
		await assert.rejects(upsertSavedConnection({ ...NAMED, name: 'Renamed' }), /the store is unavailable/);
	});

	it('discards a move whose record was edited or deleted meanwhile: the stored record is kept, and nothing is written over it', async () => {
		// Edited while its connection was being made
		const edited: DirectConnection = { ...RECORD_A, name: 'Shop DB (renamed)' };
		const first = fakeStoreClient([RECORD_A]);
		await loadSavedConnections(first.client);
		const fake = fakeKeyring();
		const base = fake.keyring;
		const editing: SqlKeyring = { ...base, create: async (params) => { await upsertSavedConnection(edited); return base.create(params); } };
		const failures = await moveAllToConnections(editing, getSavedConnections(), replaceSavedConnectionIfUnchanged);
		assert.deepEqual(failures, [{ id: RECORD_A.id, name: 'Shop DB', message: discardedMoveMessage('Shop DB') }]);
		// The connection the discarded move made, which no record names, is removed
		assert.deepEqual(fake.deleted, ['conn-1']);
		assert.match(failures[0]!.message, /^the migration was discarded for Shop DB/);
		assert.deepEqual(getSavedConnection(RECORD_A.id), edited);
		assert.ok(first.writes.every((bytes) => !bytes.includes('connectionId')), 'a discarded move was written');

		// Deleted while its connection was being made: it never comes back
		resetSavedConnections();
		const second = fakeStoreClient([RECORD_A, NAMED]);
		await loadSavedConnections(second.client);
		const deleting: SqlKeyring = { ...base, create: async (params) => { deleteSavedConnection(RECORD_A.id); return base.create(params); } };
		const gone = await moveAllToConnections(deleting, getSavedConnections(), replaceSavedConnectionIfUnchanged);
		assert.deepEqual(gone.map((f) => f.message), [discardedMoveMessage('Shop DB')]);
		assert.equal(getSavedConnection(RECORD_A.id), undefined);
		assert.ok(!second.writes.at(-1)!.includes(RECORD_A.id), 'a deleted record came back');
		assert.deepEqual(fake.deleted, ['conn-1', 'conn-2']);
	});

	it('names the connection a discarded move made when it cannot be removed, so the person can delete it', async () => {
		const edited: DirectConnection = { ...RECORD_A, name: 'Shop DB (renamed)' };
		await loadSavedConnections(fakeStoreClient([RECORD_A]).client);
		const base = fakeKeyring().keyring;
		const refusing: SqlKeyring = {
			...base,
			create: async (params) => { await upsertSavedConnection(edited); return base.create(params); },
			delete: async () => { throw clientRefusal('The keyring could not be read; try again'); },
		};
		const failures = await moveAllToConnections(refusing, getSavedConnections(), replaceSavedConnectionIfUnchanged);
		const name = connectionNameFor(RECORD_A.name, RECORD_A.id);
		assert.deepEqual(failures.map((f) => f.message), [discardedMoveMessage('Shop DB', name)]);
		assert.match(failures[0]!.message, new RegExp(`The connection it made, ${name}, could not be removed.*Settings › Agent Connections`));
		assert.ok(!failures[0]!.message.includes(PASSWORD_A));
	});

	it('never puts a record in two moves at once, and "Move all" waits while any row move is in flight', () => {
		const inFlight = new Set<string>();
		// A row move claims only records holding a password
		assert.deepEqual(claimMoves([RECORD_A, PIPELINE, NAMED], inFlight, false).map((c) => c.id), [RECORD_A.id]);
		// A second move of the same record claims nothing
		assert.deepEqual(claimMoves([RECORD_A], inFlight, false), []);
		// "Move all" claims nothing while the row move is in flight
		assert.deepEqual(claimMoves([RECORD_A, RECORD_C], inFlight, true), []);
		// Once it ends, "Move all" claims every record holding a password
		inFlight.clear();
		assert.deepEqual(claimMoves([RECORD_A, PIPELINE, RECORD_C], inFlight, true).map((c) => c.id), [RECORD_A.id, RECORD_C.id]);
		assert.deepEqual([...inFlight], [RECORD_A.id, RECORD_C.id]);
	});

	it('offers only connections that allow write, which every database node asks for', () => {
		assert.equal(allowsWrite({ scopes: ['write', 'shop'] }), true);
		assert.equal(allowsWrite({ scopes: ['read', 'shop'] }), false);
		assert.equal(allowsWrite({ scopes: [] }), false);
	});

	it('reports an editor save and closes only once its write is through; a rejected write keeps the editor open', async () => {
		// A rejected write: no onSaved, no close, the error shown with the password masked, nothing deleted
		const calls: string[] = [];
		const errors: string[] = [];
		const done = { onSaved: () => calls.push('saved'), onClose: () => calls.push('closed'), onError: (m: string) => errors.push(m) };
		const rejecting = async (): Promise<void> => { throw new Error(`the store is unavailable (${PASSWORD_A})`); };
		assert.equal(await commitThenFinish(rejecting, RECORD_A, done, PASSWORD_A), false);
		assert.deepEqual(calls, []);
		assert.equal(errors.length, 1);
		assert.match(errors[0]!, /could not be saved to your workspace settings: the store is unavailable/);
		assert.ok(!errors[0]!.includes(PASSWORD_A));

		// A write that lands: saved, then closed, once each
		const written: SavedSqlConnection[] = [];
		assert.equal(await commitThenFinish(async (conn) => { written.push(conn); }, NAMED, done), true);
		assert.deepEqual(calls, ['saved', 'closed']);
		assert.deepEqual(written, [NAMED]);
	});

	it('ignores a second Save while the first one waits on its write, so it never saves a second record', async () => {
		const inFlight = { current: false };
		const busy: boolean[] = [];
		let saves = 0;
		let release: () => void = () => {};
		const pending = new Promise<void>((resolve) => { release = resolve; });

		// The first save waits on its write; the editor shows it running
		const first = runOneSave(inFlight, (b) => busy.push(b), async () => { saves++; await pending; });
		assert.deepEqual(busy, [true]);

		// A second click meanwhile runs nothing
		assert.equal(await runOneSave(inFlight, (b) => busy.push(b), async () => { saves++; }), false);
		assert.equal(saves, 1);

		// Once the write lands, the save is over
		release();
		assert.equal(await first, true);
		assert.deepEqual(busy, [true, false]);
		assert.equal(inFlight.current, false);
	});

	it('reuses the connection a failed save created when the retry has the same login, and makes a new one when the login changed', async () => {
		const held = { current: null as { connectionId: string; madeFrom: string } | null };
		const created: string[] = [];
		const create = async (): Promise<CredentialSummary> => {
			const id = `conn-${created.length + 1}`;
			created.push(id);
			return { id, name: id } as unknown as CredentialSummary;
		};
		const loginA = JSON.stringify(['postgres', { host: 'db', user: 'u', password: 'pw-1', database: 'shop' }]);
		const loginB = JSON.stringify(['postgres', { host: 'db', user: 'u', password: 'pw-2', database: 'shop' }]);

		const listed = async (): Promise<{ id: string }[]> => created.map((id) => ({ id }));

		// The first save makes the connection; its settings write fails and the person saves again unchanged
		assert.equal(await connectionForSave(held, loginA, create, listed), 'conn-1');
		assert.equal(await connectionForSave(held, loginA, create, listed), 'conn-1');
		assert.deepEqual(created, ['conn-1']);

		// A corrected password makes a new connection: the stale one is never reused
		assert.equal(await connectionForSave(held, loginB, create, listed), 'conn-2');
		assert.deepEqual(created, ['conn-1', 'conn-2']);

		// A refused create leaves nothing held, so the next try creates again
		const refusing = { current: null as { connectionId: string; madeFrom: string } | null };
		await assert.rejects(connectionForSave(refusing, loginA, async () => { throw new Error('the keyring is unavailable'); }, listed), /the keyring is unavailable/);
		assert.equal(refusing.current, null);
	});

	it('checks the held connection still exists before a retry reuses it: gone is replaced, an unreadable listing saves nothing', async () => {
		const login = JSON.stringify(['postgres', { host: 'db', user: 'u', password: 'pw', database: 'shop' }]);
		let made = 0;
		const create = async (): Promise<CredentialSummary> => ({ id: `conn-${++made}`, name: 'x' }) as unknown as CredentialSummary;

		// Still listed: reused, nothing made
		const kept = { current: { connectionId: 'conn-0', madeFrom: login } };
		assert.equal(await connectionForSave(kept, login, create, async () => [{ id: 'conn-0' }]), 'conn-0');
		assert.equal(made, 0);

		// Deleted since the failed save: a replacement is made and held
		const gone = { current: { connectionId: 'conn-0', madeFrom: login } };
		assert.equal(await connectionForSave(gone, login, create, async () => [{ id: 'someone-else' }]), 'conn-1');
		assert.deepEqual(gone.current, { connectionId: 'conn-1', madeFrom: login });

		// The listing fails: that failure, nothing created, nothing to save under
		const unreadable = { current: { connectionId: 'conn-0', madeFrom: login } };
		await assert.rejects(
			connectionForSave(unreadable, login, create, async () => { throw new Error('the server is unreachable'); }),
			/Could not read your connections, so the one this save made cannot be checked: the server is unreachable/,
		);
		assert.equal(made, 1);
		assert.equal(unreadable.current.connectionId, 'conn-0');
	});

	it('saves a new record under one id for the whole editor session, so a retry after an uncertain save never adds a second', () => {
		const held = { current: null as string | null };
		let minted = 0;
		const mint = (): string => `conn-${++minted}`;
		// A new record: the first save mints its id, and a retry (the owner did not answer in time) reuses it
		assert.equal(sessionRecordId(held, undefined, mint), 'conn-1');
		assert.equal(sessionRecordId(held, undefined, mint), 'conn-1');
		assert.equal(minted, 1);
		// An edited record always keeps its own id
		assert.equal(sessionRecordId({ current: null }, 'existing', mint), 'existing');
		assert.equal(minted, 1);
	});

	it('lets Save run again after a refused write', async () => {
		const inFlight = { current: false };
		const busy: boolean[] = [];
		await assert.rejects(runOneSave(inFlight, (b) => busy.push(b), async () => { throw new Error('the store is unavailable'); }), /the store is unavailable/);
		assert.deepEqual(busy, [true, false]);
		assert.equal(inFlight.current, false);

		let saves = 0;
		assert.equal(await runOneSave(inFlight, (b) => busy.push(b), async () => { saves++; }), true);
		assert.equal(saves, 1);
	});

	it('keeps the named connection when the listing fails, so a save never makes a duplicate in its place', () => {
		const writable = { id: 'conn-w', name: 'w', scopes: ['write', 'shop'] } as unknown as CredentialRecord;
		const readOnly = { id: 'conn-r', name: 'r', scopes: ['read', 'shop'] } as unknown as CredentialRecord;
		// The listing failed: the named choice stays, with no warning
		assert.deepEqual(choiceAfterListing('conn-w', null, 'new'), { choice: 'conn-w' });
		// Listed and writable: kept; gone or read-only: a new connection, saying which
		assert.deepEqual(choiceAfterListing('conn-w', [writable, readOnly], 'new'), { choice: 'conn-w' });
		assert.deepEqual(choiceAfterListing('conn-gone', [writable], 'new'), { choice: 'new', unusable: 'missing' });
		assert.deepEqual(choiceAfterListing('conn-r', [writable, readOnly], 'new'), { choice: 'new', unusable: 'read-only' });
		// A new connection chosen stays new
		assert.deepEqual(choiceAfterListing('new', [], 'new'), { choice: 'new' });
	});
});

// =============================================================================
// A DELETED CONNECTION
// =============================================================================

describe('needs a connection', () => {
	it('marks a direct record whose connection is no longer listed', () => {
		assert.equal(connectionNeed(NAMED, new Set(['some-other-connection'])), 'needs-connection');
		assert.equal(connectionNeed(NAMED, new Set()), 'needs-connection');
	});

	it('takes a listed connection, or an unknown listing, as present', () => {
		assert.equal(connectionNeed(NAMED, new Set(['conn-named'])), 'ready');
		assert.equal(connectionNeed(NAMED, null), 'ready');
	});

	it('marks a direct record naming no connection, and offers a move for one holding a password, one shaped like ${NAME} included', () => {
		const unnamed: DirectConnection = { id: NAMED.id, name: NAMED.name, mode: 'direct', provider: NAMED.provider, config: NAMED.config };
		assert.equal(connectionNeed(unnamed, null), 'needs-connection');
		assert.equal(connectionNeed(RECORD_A, new Set()), 'move');
		const placeholderShaped: DirectConnection = { ...unnamed, config: { host: 'h', password: '${ROCKETRIDE_PG_PASSWORD}' } };
		assert.equal(connectionNeed(placeholderShaped, null), 'move');
	});

	it('never marks a pipeline-bound record', () => {
		assert.equal(connectionNeed(PIPELINE, new Set()), 'ready');
	});
});

// =============================================================================
// CHOOSE BEFORE USE
// =============================================================================

describe('the temp pipeline\'s connection choice', () => {
	/**
	 * A client that records `credentials.use`, `use` and `terminate` in the order they
	 * are made; each start answers a new control id, its database node bound to
	 * the connection last chosen for it, and the n-th start's `ignored` is
	 * `ignored[n]` (none past the list).
	 */
	function recordingClient(ignored: string[][] = []): { client: RocketRideClient; calls: Array<[string, unknown]> } {
		const calls: Array<[string, unknown]> = [];
		const chosen = new Map<string, string | null>();
		let started = 0;
		const client = {
			getAccountInfo: ACCOUNT,
			credentials: {
				use: async (agentKey: string, nodeId: string, credentialId: string | null) => {
					calls.push(['credentials.use', { agentKey, nodeId, credentialId }]);
					chosen.set(nodeId, credentialId);
					return { agentKey, nodeId, choice: credentialId };
				},
			},
			use: async (spec: { pipeline: { components: Array<{ id: string }> } }) => {
				calls.push(['use', spec]);
				const nodeId = spec.pipeline.components[1]!.id;
				return { token: `ctl-${started + 1}`, ignored: ignored[started++] ?? [], converged: 'started', credentials: { [nodeId]: chosen.get(nodeId) } };
			},
			terminate: async (address: string) => { calls.push(['terminate', address]); },
		} as unknown as RocketRideClient;
		return { client, calls };
	}

	/** The project id a recorded `use` call started under. */
	const projectOf = (call: [string, unknown] | undefined): string => (call![1] as { pipeline: { project_id: string } }).pipeline.project_id;

	it('refuses a revival once the record is deleted or no longer direct, never starting from the copy it was opened with', async () => {
		const conn: DirectConnection = { id: 'c11', name: 'Gone', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'g' }, connectionId: 'conn-k1' };
		await loadSavedConnections(fakeStoreClient([conn]).client);
		const { client, calls } = recordingClient();
		const endpoint = await resolveEndpoint(client, conn);
		const revive = revivalFor(endpoint.key)!;

		// Deleted: refused, nothing chosen or started
		deleteSavedConnection(conn.id);
		await assert.rejects(revive(), /Gone was deleted or is no longer a direct connection/);

		// The id now names a pipeline-bound record: refused too
		await upsertSavedConnection({ ...PIPELINE, id: conn.id });
		await assert.rejects(revive(), /no longer a direct connection/);
		assert.deepEqual(calls.map(([name]) => name), ['credentials.use', 'use']);
		await releaseDirectEndpoint(client, endpoint.key);
	});

	it('stops a live temp pipeline started with the previous connection before reopening the record with its new one', async () => {
		const conn: DirectConnection = { id: 'c12', name: 'Switch', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 's' }, connectionId: 'conn-k1' };
		await loadSavedConnections(fakeStoreClient([conn]).client);
		const { client, calls } = recordingClient();

		// Opened twice with the same connection: the live control is attached to, never stopped
		const endpoint = await resolveEndpoint(client, conn);
		await resolveEndpoint(client, conn);
		assert.deepEqual(calls.map(([name]) => name), ['credentials.use', 'use', 'credentials.use', 'use']);

		// The record now names another connection: the live control is stopped before the new choice and start
		await upsertSavedConnection({ ...conn, connectionId: 'conn-k2' });
		const moved = await resolveEndpoint(client, getSavedConnection(conn.id)!);
		assert.deepEqual(calls.slice(4).map(([name]) => name), ['terminate', 'credentials.use', 'use']);
		assert.equal(calls[4]![1], 'ctl-2');
		assert.equal((calls[5]![1] as { credentialId: unknown }).credentialId, 'conn-k2');

		// Under a project id of its own, which no control of the old connection
		// answers on; the documents and history stay keyed by the record
		assert.equal(projectOf(calls[1]), 'sqlconn-c12-conn-k1');
		assert.equal(projectOf(calls[6]), 'sqlconn-c12-conn-k2');
		assert.equal(moved.key, endpoint.key);

		// A revival with the connection unchanged stops nothing
		await revivalFor(endpoint.key)!();
		assert.deepEqual(calls.slice(7).map(([name]) => name), ['credentials.use', 'use']);
		for (let held = 0; held < 3; held++) await releaseDirectEndpoint(client, endpoint.key);
	});

	it('refuses a start whose record was deleted or moved while the previous connection\'s control was being stopped', async () => {
		const conn: DirectConnection = { id: 'c13', name: 'Racing', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'r' }, connectionId: 'conn-k1' };
		await loadSavedConnections(fakeStoreClient([conn]).client);
		const { client, calls } = recordingClient();
		const endpoint = await resolveEndpoint(client, conn);

		// Moved to k2, and while the k1 control is being stopped the record is
		// moved on to k3: the k2 pair it started for is retired, so its choice
		// is never made again and nothing starts for it
		await upsertSavedConnection({ ...conn, connectionId: 'conn-k2' });
		(client as unknown as { terminate: (a: string) => Promise<void> }).terminate = async (address: string) => {
			calls.push(['terminate', address]);
			await upsertSavedConnection({ ...conn, connectionId: 'conn-k3' });
		};
		await assert.rejects(resolveEndpoint(client, getSavedConnection(conn.id)!), /Racing was deleted or moved to another connection while it was starting/);
		assert.deepEqual(calls.map(([name]) => name), ['credentials.use', 'use', 'terminate']);

		// Deleted during the stop: refused the same way
		(client as unknown as { terminate: (a: string) => Promise<void> }).terminate = async (address: string) => {
			calls.push(['terminate', address]);
			deleteSavedConnection(conn.id);
		};
		await resolveEndpoint(client, getSavedConnection(conn.id)!);
		await upsertSavedConnection({ ...conn, connectionId: 'conn-k4' });
		await assert.rejects(resolveEndpoint(client, getSavedConnection(conn.id)!), /while it was starting/);
		assert.equal(calls.filter(([name]) => name === 'use').length, 2);
		for (let held = 0; held < 2; held++) await releaseDirectEndpoint(client, endpoint.key);
	});

	it('never attaches to a control started under another connection, whatever realm started it', async () => {
		// A fresh realm (a reload, another document) knows no live control:
		// the record's connection is still in its project id, so a control a
		// stop that failed left behind under the old one is never answered
		const conn: DirectConnection = { id: 'c14', name: 'Fresh', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'f' }, connectionId: 'conn-k1' };
		const first = recordingClient();
		const endpoint = await resolveEndpoint(first.client, conn);
		await releaseDirectEndpoint(first.client, endpoint.key);

		const second = recordingClient();
		await resolveEndpoint(second.client, { ...conn, connectionId: 'conn-k2' });
		assert.deepEqual(second.calls.map(([name]) => name), ['credentials.use', 'use']);
		assert.notEqual(projectOf(second.calls[1]), projectOf(first.calls[1]));
		assert.equal((second.calls[0]![1] as { agentKey: string }).agentKey, `acme.${projectOf(second.calls[1])}`);
		await releaseDirectEndpoint(second.client, endpoint.key);
	});

	it('drops the cached address before stopping the control it names, so a refused restart leaves no holder on it', async () => {
		const conn: DirectConnection = { id: 'c17', name: 'Cached', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'old' }, connectionId: 'conn-k1' };
		await loadSavedConnections(fakeStoreClient([conn]).client);
		const calls: Array<[string, unknown]> = [];
		let uses = 0;
		// Every start attaches to the one control, ctl-1: first with the record's settings, then (the
		// record edited meanwhile) with the previous ones, which no restart cures
		const client = {
			getAccountInfo: ACCOUNT,
			credentials: { use: async (agentKey: string, nodeId: string, credentialId: string | null) => ({ agentKey, nodeId, choice: credentialId }) },
			use: async (spec: unknown) => {
				calls.push(['use', spec]);
				return { token: 'ctl-1', ignored: uses++ === 0 ? [] : ['pipeline'], converged: 'none', credentials: { db_postgres_1: 'conn-k1' } };
			},
			terminate: async (address: string) => { calls.push(['terminate', address]); },
		} as unknown as RocketRideClient;
		const endpoint = await resolveEndpoint(client, conn);
		assert.equal(endpointForConnection(conn).address, 'ctl-1');

		await upsertSavedConnection({ ...conn, config: { database: 'new' } });
		await assert.rejects(revivalFor(endpoint.key)!(), /still running with its previous settings/);

		// ctl-1 was stopped, and the endpoint no longer names it (R352)
		assert.ok(calls.some(([name, address]) => name === 'terminate' && address === 'ctl-1'));
		assert.equal(endpointForConnection(conn).address, '');
		await releaseDirectEndpoint(client, endpoint.key);
	});

	it('restarts once a control of the connection that runs the record\'s previous settings', async () => {
		const conn: DirectConnection = { id: 'c15', name: 'Edited', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'new' }, connectionId: 'conn-k1' };
		const { client, calls } = recordingClient([['pipeline']]);
		const endpoint = await resolveEndpoint(client, conn);

		// The attached control is stopped, and the second start answers with the record's own settings
		assert.deepEqual(calls.map(([name]) => name), ['credentials.use', 'use', 'terminate', 'use']);
		assert.equal(calls[2]![1], 'ctl-1');
		assert.equal(endpoint.address, 'ctl-2');
		await releaseDirectEndpoint(client, endpoint.key);
	});

	it('refuses a start that attaches to the previous settings again, running nothing against them', async () => {
		const conn: DirectConnection = { id: 'c16', name: 'Stuck', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'new' }, connectionId: 'conn-k1' };
		const { client, calls } = recordingClient([['pipeline'], ['pipeline']]);
		await assert.rejects(resolveEndpoint(client, conn), /Stuck is still running with its previous settings and could not be restarted with the new ones: close every query tab using it and open it again/);

		// One restart, never a second; the second control is stopped too, and no endpoint holds either
		assert.deepEqual(calls.map(([name]) => name), ['credentials.use', 'use', 'terminate', 'use', 'terminate']);
		assert.equal(calls[2]![1], 'ctl-1');
		assert.equal(calls[4]![1], 'ctl-2');
		assert.equal(endpointForConnection(conn).address, '');
		assert.equal(revivalFor(endpointForConnection(conn).key), undefined);
	});

	it('chooses the record\'s connection under <developerId>.<project id> for <provider>_1, before the pipeline starts', async () => {
		const { client, calls } = recordingClient();
		const conn: DirectConnection = { id: 'c9', name: 'Shop', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'shop', host: 'stale', password: 'stale-secret' }, connectionId: 'conn-k1' };
		await resolveEndpoint(client, conn);

		assert.deepEqual(calls.map(([name]) => name), ['credentials.use', 'use']);
		const choose = calls[0]![1] as { agentKey: string; nodeId: string; credentialId: unknown };
		const spec = calls[1]![1] as { pipeline: { project_id: string; components: Array<{ id: string; provider: string; config: Record<string, unknown> }> } };

		// The key is the account's developer id and the very project id the
		// pipeline starts under, and the node is the database component it starts
		assert.equal(choose.agentKey, 'acme.sqlconn-c9-conn-k1'); // gitleaks:allow (a test agent key, not a secret)
		assert.equal(choose.agentKey, `acme.${spec.pipeline.project_id}`);
		assert.equal(choose.nodeId, 'db_postgres_1');
		assert.equal(choose.nodeId, spec.pipeline.components.find((c) => c.provider === 'rocketride.db_postgres')!.id);
		// The person's own choice for this use: their default for the type may be another connection
		assert.equal(choose.credentialId, 'conn-k1');

		// The node config the pipeline starts with carries no login field
		assert.deepEqual(spec.pipeline.components[1]!.config, { database: 'shop' });
	});

	it('chooses under the app\'s namespace when the temp pipeline runs for an app, and refuses a start with no namespace', async () => {
		const conn: DirectConnection = { id: 'c25', name: 'Labelled', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'l' }, connectionId: 'conn-k1' };
		const { client, calls } = recordingClient();
		try {
			// The run lives in the app's namespace, so its choice is kept there: the server keys it so
			setDirectAppId('store.sql');
			const endpoint = await resolveEndpoint(client, conn);
			assert.equal((calls[0]![1] as { agentKey: string }).agentKey, 'store.sqlconn-c25-conn-k1');
			assert.equal((calls[1]![1] as { appId?: string }).appId, 'store.sql');
			await releaseDirectEndpoint(client, endpoint.key);
		} finally {
			setDirectAppId(undefined);
		}

		// No app, and an organization with no developer id: no key the run could read, so nothing is chosen or started
		const bare = recordingClient();
		(bare.client as unknown as { getAccountInfo: () => unknown }).getAccountInfo = () => ({ organization: { developerId: null } });
		await assert.rejects(resolveEndpoint(bare.client, { ...conn, id: 'c26' }), /has no developer id/);
		assert.deepEqual(bare.calls, []);
	});

	it('gives a database node named tools an id of its own, never the tools source\'s', async () => {
		// The catalog offers a developer's database node too, and acme.tools is a name a developer may publish
		const { client, calls } = recordingClient();
		const conn: DirectConnection = { id: 'c18', name: 'Tools', mode: 'direct', provider: 'acme.tools', config: { database: 't' }, connectionId: 'conn-k1' };
		const endpoint = await resolveEndpoint(client, conn);

		const choose = calls[0]![1] as { nodeId: string };
		const spec = calls[1]![1] as { pipeline: { components: Array<{ id: string; provider: string }> } };
		const ids = spec.pipeline.components.map((c) => c.id);
		assert.deepEqual(ids, ['tools_1', 'tools_2']);
		assert.equal(choose.nodeId, spec.pipeline.components.find((c) => c.provider === 'acme.tools')!.id);
		await releaseDirectEndpoint(client, endpoint.key);
	});

	it('refuses a record naming no connection before any control starts, choosing nothing', async () => {
		const { client, calls } = recordingClient();
		await assert.rejects(
			resolveEndpoint(client, { id: 'c10', name: 'Old', mode: 'direct', provider: 'rocketride.db_mysql', config: { database: 'x' } }),
			/Old names no connection: choose one for it, then open it again/,
		);
		assert.deepEqual(calls, []);
	});
});

// =============================================================================
// THE CONNECTION THE RUN LOGS IN WITH
// =============================================================================

describe('the connection a direct record\'s run logs in with', () => {
	/**
	 * A client whose n-th start answers a new control id with `replies[n]`
	 * beside it, recording every choice, start and stop in the order made.
	 */
	function replyingClient(replies: Array<Record<string, unknown>>): { client: RocketRideClient; calls: Array<[string, unknown]> } {
		const calls: Array<[string, unknown]> = [];
		let started = 0;
		const client = {
			getAccountInfo: ACCOUNT,
			credentials: {
				use: async (agentKey: string, nodeId: string, credentialId: string | null) => {
					calls.push(['credentials.use', credentialId]);
					return { agentKey, nodeId, choice: credentialId };
				},
			},
			use: async () => {
				calls.push(['use', null]);
				return { token: `ctl-${started + 1}`, ignored: [], ...replies[started++] };
			},
			terminate: async (address: string) => { calls.push(['terminate', address]); },
		} as unknown as RocketRideClient;
		return { client, calls };
	}

	/** A record whose run logs in with conn-k1, under an id of the test's own. */
	const record = (id: string): DirectConnection => ({ id, name: 'Bound', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'b' }, connectionId: 'conn-k1' });

	it('refuses a run this call started on another connection than the saved one, and stops it', async () => {
		// The choice stores nothing for the person's default, so a default that moved before the run read it binds another
		const conn = record('c40');
		const { client, calls } = replyingClient([{ converged: 'started', credentials: { db_postgres_1: 'conn-k2' } }]);
		await assert.rejects(resolveEndpoint(client, conn), (err: Error) => {
			assert.equal(err.message, 'The run started for Bound would log in with another connection than the one saved for it, so it was stopped before anything ran: open the connection again');
			return true;
		});
		assert.deepEqual(calls, [['credentials.use', 'conn-k1'], ['use', null], ['terminate', 'ctl-1']]);
		assert.equal(endpointForConnection(conn).address, '');
		assert.equal(revivalFor(endpointForConnection(conn).key), undefined);
	});

	it('refuses a live run it attached to on another connection, and leaves that run running', async () => {
		const conn = record('c41');
		const { client, calls } = replyingClient([{ converged: 'none', credentials: { db_postgres_1: 'conn-k2' } }]);
		await assert.rejects(resolveEndpoint(client, conn), (err: Error) => {
			assert.equal(err.message, 'Bound is already open in a run that logs in with another connection than the one saved for it, so that run was not used and was left running: close every query tab using it, then open the connection again');
			return true;
		});
		assert.deepEqual(calls.map(([name]) => name), ['credentials.use', 'use']);
		assert.equal(endpointForConnection(conn).address, '');
	});

	it('refuses a run whose reply names no connection for the node, stopping it only when this call started it', async () => {
		for (const [id, reply] of [['c42', { converged: 'started' }], ['c43', { converged: 'started', credentials: { tools_1: 'conn-k1' } }]] as const) {
			const { client, calls } = replyingClient([reply]);
			await assert.rejects(resolveEndpoint(client, record(id)), /^Error: The run started for Bound did not say which connection it logs in with, so it was stopped before anything ran: open the connection again$/);
			assert.deepEqual(calls.map(([name]) => name), ['credentials.use', 'use', 'terminate']);
		}
		const attached = replyingClient([{ converged: 'none' }]);
		await assert.rejects(resolveEndpoint(attached.client, record('c44')), /^Error: Bound is already open in a run that did not say which connection it logs in with, so that run was not used and was left running/);
		assert.deepEqual(attached.calls.map(([name]) => name), ['credentials.use', 'use']);
	});

	it('uses a run whose node logs in with the saved connection', async () => {
		const conn = record('c45');
		const { client, calls } = replyingClient([{ converged: 'started', credentials: { db_postgres_1: 'conn-k1' } }]);
		const endpoint = await resolveEndpoint(client, conn);
		assert.equal(endpoint.address, 'ctl-1');
		assert.deepEqual(calls.map(([name]) => name), ['credentials.use', 'use']);
		await releaseDirectEndpoint(client, endpoint.key);
	});

	it('checks the run a restart started too: one on another connection is stopped and refused', async () => {
		const conn = record('c46');
		const { client, calls } = replyingClient([
			{ converged: 'none', ignored: ['pipeline'], credentials: { db_postgres_1: 'conn-k1' } },
			{ converged: 'started', credentials: { db_postgres_1: 'conn-k2' } },
		]);
		await assert.rejects(resolveEndpoint(client, conn), /would log in with another connection than the one saved for it/);
		assert.deepEqual(calls, [['credentials.use', 'conn-k1'], ['use', null], ['terminate', 'ctl-1'], ['use', null], ['terminate', 'ctl-2']]);
		assert.equal(endpointForConnection(conn).address, '');
	});
});

// =============================================================================
// A RETIRED PAIR IS FORGOTTEN
// =============================================================================

describe('a retired record and connection pair', () => {
	/** Wait for the work queued behind a landed write (the forget runs after it). */
	const settle = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

	/** The pipeline a recorded `validate` call validated. */
	type Validated = { pipeline: { project_id: string; components: Array<{ id: string; provider: string }> }; source: string };

	it('leaves the keyring when the record moves to another connection: its choice cleared, its listing removed', async () => {
		const conn: DirectConnection = { id: 'c20', name: 'Moving', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'm' }, connectionId: 'conn-k1' };
		const { client, forgets } = fakeStoreClient([conn]);
		await loadSavedConnections(client);

		await upsertSavedConnection({ ...conn, connectionId: 'conn-k2' });
		await settle();

		// The person's own choice for the old pair's node is cleared, for the node it was made for
		assert.deepEqual(forgets.map(([name]) => name), ['credentials.use', 'validate']);
		assert.deepEqual(forgets[0]![1], { agentKey: 'acme.sqlconn-c20-conn-k1', nodeId: 'db_postgres_1', credentialId: null }); // gitleaks:allow (a test agent key, not a secret)

		// Its pipeline is validated with no credentialed node, under the same
		// key, so the requirements the Agent Connections listing shows go
		const validated = forgets[1]![1] as Validated;
		assert.equal(validated.pipeline.project_id, 'sqlconn-c20-conn-k1');
		assert.deepEqual(validated.pipeline.components.map((c) => c.provider), ['rocketride.tools']);
		assert.equal(validated.source, 'tools_1');
		assert.equal((validated as { appId?: string }).appId, undefined);
	});

	it('forgets a pair of an app\'s temp pipelines in the app\'s namespace, its validate naming the app', async () => {
		const conn: DirectConnection = { id: 'c27', name: 'App', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'a' }, connectionId: 'conn-k1' };
		const { client, forgets } = fakeStoreClient([conn]);
		await loadSavedConnections(client);
		try {
			setDirectAppId('store.sql');
			deleteSavedConnection(conn.id);
			await settle();
		} finally {
			setDirectAppId(undefined);
		}

		// The choice cleared under the key the app's runs read, and the requirements removed under the same one
		assert.deepEqual(forgets.map(([name]) => name), ['credentials.use', 'validate']);
		assert.equal((forgets[0]![1] as { agentKey: string }).agentKey, 'store.sqlconn-c27-conn-k1');
		assert.equal((forgets[1]![1] as { appId?: string }).appId, 'store.sql');
	});

	it('forgets a pair in the namespace of the app it was opened for, whatever app is active when it is retired', async () => {
		const conn: DirectConnection = { id: 'c30', name: 'Opened', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'o' }, connectionId: 'conn-k1' };
		const { client, forgets } = fakeStoreClient([conn]);
		await loadSavedConnections(client);
		try {
			setDirectAppId('store.sql');
			const endpoint = await resolveEndpoint(client, conn);
			await releaseDirectEndpoint(client, endpoint.key);
			// Deleted while another app is the one open in the shell
			setDirectAppId('other.app');
			forgets.length = 0;
			deleteSavedConnection(conn.id);
			await settle();
		} finally {
			setDirectAppId(undefined);
		}
		assert.deepEqual(forgets.map(([name]) => name), ['credentials.use', 'validate']);
		assert.deepEqual(forgets[0]![1], { agentKey: 'store.sqlconn-c30-conn-k1', nodeId: 'db_postgres_1', credentialId: null }); // gitleaks:allow (a test agent key, not a secret)
		assert.equal((forgets[1]![1] as { appId?: string }).appId, 'store.sql');
	});

	it('forgets a pair in every namespace it was opened in, once in each', async () => {
		const conn: DirectConnection = { id: 'c31', name: 'Twice', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 't' }, connectionId: 'conn-k1' };
		const { client, forgets } = fakeStoreClient([conn]);
		await loadSavedConnections(client);
		try {
			// Opened for an app, for no app (the account's namespace), and for the first app again
			for (const appId of ['store.sql', undefined, 'store.sql']) {
				setDirectAppId(appId);
				const endpoint = await resolveEndpoint(client, getSavedConnection(conn.id)!);
				await releaseDirectEndpoint(client, endpoint.key);
			}
			setDirectAppId('other.app');
			forgets.length = 0;
			await upsertSavedConnection({ ...conn, connectionId: 'conn-k2' });
			await settle();
		} finally {
			setDirectAppId(undefined);
		}
		const cleared = forgets.filter(([name]) => name === 'credentials.use').map(([, call]) => (call as { agentKey: string }).agentKey);
		assert.deepEqual(cleared, ['store.sqlconn-c31-conn-k1', 'acme.sqlconn-c31-conn-k1']); // gitleaks:allow (a test agent key, not a secret)
		const validated = forgets.filter(([name]) => name === 'validate').map(([, options]) => (options as { appId?: string }).appId);
		assert.deepEqual(validated, ['store.sql', undefined]);
	});

	it('reads a record saved without the apps it was opened for, or with them in another shape, as opened for the active app', async () => {
		const base = { name: 'Older', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'o' }, connectionId: 'conn-k1' } as const;
		const stored = [
			{ ...base, id: 'c32' },
			{ ...base, id: 'c33', openedFor: 'store.sql' },
			{ ...base, id: 'c34', openedFor: [42, 'shop.sql'] },
		] as unknown as SavedSqlConnection[];
		const { client, forgets } = fakeStoreClient(stored);
		await loadSavedConnections(client);
		try {
			setDirectAppId('other.app');
			for (const id of ['c32', 'c33', 'c34']) deleteSavedConnection(id);
			await settle();
		} finally {
			setDirectAppId(undefined);
		}
		// No field, or one that is no list: the active app's namespace; a list keeps the app ids it holds
		const cleared = forgets.filter(([name]) => name === 'credentials.use').map(([, call]) => (call as { agentKey: string }).agentKey);
		assert.deepEqual(cleared, ['other.sqlconn-c32-conn-k1', 'other.sqlconn-c33-conn-k1', 'shop.sqlconn-c34-conn-k1']); // gitleaks:allow (a test agent key, not a secret)
	});

	it('writes the apps a pair was opened for with its record, keeps them through an edit of the pair, and starts a moved record with none', async () => {
		const conn: DirectConnection = { id: 'c35', name: 'Kept apps', mode: 'direct', provider: 'rocketride.db_postgres', config: { database: 'k' }, connectionId: 'conn-k1' };
		const { client, writes } = fakeStoreClient([conn]);
		await loadSavedConnections(client);
		try {
			setDirectAppId('store.sql');
			const endpoint = await resolveEndpoint(client, conn);
			await releaseDirectEndpoint(client, endpoint.key);
		} finally {
			setDirectAppId(undefined);
		}
		await settle();
		assert.equal(writes.length, 1, 'the app the pair was opened for was not written');
		assert.deepEqual((JSON.parse(writes[0]!) as DirectConnection[])[0]!.openedFor, ['store.sql']);

		// An editor save of the same pair, built without the field, keeps it
		await upsertSavedConnection({ ...conn, name: 'Renamed' });
		assert.deepEqual((getSavedConnection(conn.id) as DirectConnection).openedFor, ['store.sql']);

		// Moved to another connection: that pair was opened nowhere yet, whatever the save carried
		await upsertSavedConnection({ ...(getSavedConnection(conn.id) as DirectConnection), connectionId: 'conn-k2' });
		assert.equal((getSavedConnection(conn.id) as DirectConnection).openedFor, undefined);
	});

	it('leaves the keyring when the record is deleted, and stays when only its settings change', async () => {
		const conn: DirectConnection = { id: 'c21', name: 'Kept', mode: 'direct', provider: 'rocketride.db_mysql', config: { database: 'a' }, connectionId: 'conn-k3' };
		const { client, forgets } = fakeStoreClient([conn]);
		await loadSavedConnections(client);

		// The same connection with another database: the pair still serves the record
		await upsertSavedConnection({ ...conn, config: { database: 'b' } });
		await settle();
		assert.equal(forgets.length, 0);

		deleteSavedConnection(conn.id);
		await settle();
		assert.deepEqual(forgets.map(([name]) => name), ['credentials.use', 'validate']);
		assert.equal((forgets[0]![1] as { agentKey: string }).agentKey, 'acme.sqlconn-c21-conn-k3'); // gitleaks:allow (a test agent key, not a secret)
		assert.equal((forgets[1]![1] as Validated).pipeline.project_id, 'sqlconn-c21-conn-k3');
	});

	it('keeps the choice of a pair a later change brought back before the first write landed (A -> B -> A)', async () => {
		const conn: DirectConnection = { id: 'c24', name: 'Back', mode: 'direct', provider: 'rocketride.db_mysql', config: {}, connectionId: 'conn-k7' };
		const { client, forgets } = fakeStoreClient([conn]);
		await loadSavedConnections(client);

		// Moved to k8 and back to k7 within one write's latency (R351): the
		// first write retired k7, which is the record's pair again by the time
		// it lands; only k8, retired by the second, is forgotten
		const away = upsertSavedConnection({ ...conn, connectionId: 'conn-k8' });
		const back = upsertSavedConnection(conn);
		await Promise.all([away, back]);
		await settle();
		assert.deepEqual(forgets.map(([name]) => name), ['credentials.use', 'validate']);
		assert.equal((forgets[0]![1] as { agentKey: string }).agentKey, 'acme.sqlconn-c24-conn-k8'); // gitleaks:allow (a test agent key, not a secret)
		assert.equal((forgets[1]![1] as Validated).pipeline.project_id, 'sqlconn-c24-conn-k8');
	});

	it('forgets nothing when the write retiring it failed, and survives a keyring that refuses', async () => {
		const held: DirectConnection = { id: 'c22', name: 'Held', mode: 'direct', provider: 'rocketride.db_mysql', config: {}, connectionId: 'conn-k4' };
		const other: DirectConnection = { id: 'c23', name: 'Other', mode: 'direct', provider: 'rocketride.db_mysql', config: {}, connectionId: 'conn-k6' };
		const { client, forgets, store } = fakeStoreClient([held, other]);
		await loadSavedConnections(client);

		// A write that failed: the old pair still serves the stored record
		store.failing = true;
		await assert.rejects(upsertSavedConnection({ ...held, connectionId: 'conn-k5' }));
		await settle();
		assert.equal(forgets.length, 0);

		// A refused clear is logged, and the listing is still removed
		store.failing = false;
		(client as unknown as { credentials: { use: () => Promise<never> } }).credentials.use = async () => { throw new Error('keyring down'); };
		deleteSavedConnection(other.id);
		await settle();
		assert.deepEqual(forgets.map(([name]) => name), ['validate']);
		assert.equal((forgets[0]![1] as Validated).pipeline.project_id, 'sqlconn-c23-conn-k6');
		assert.ok(logged.some((line) => line.includes('could not clear the connection choice of a retired temp pipeline')));
	});
});

// =============================================================================
// THE BANNER
// =============================================================================

describe('the saved-passwords banner', () => {
	it('says exactly what the passwords risk and what moving does', () => {
		assert.equal(MOVE_BANNER_TEXT, 'Saved passwords here are stored in your workspace settings. Move them into connections, which keep them encrypted.');
	});

	it('keeps move failures in sight once no record holds a password, so a discarded move is never lost with the banner', () => {
		// The last password-bearing record was deleted during its move: no banner, but its failure still shows
		assert.equal(anyHoldsPassword([PIPELINE, NAMED]), false);
		assert.equal(failuresNeedOwnBanner(1, anyHoldsPassword([PIPELINE, NAMED])), true);
		// While the password banner shows, it carries them; with none waiting, nothing shows
		assert.equal(failuresNeedOwnBanner(1, true), false);
		assert.equal(failuresNeedOwnBanner(0, false), false);
	});

	it('shows whenever any record holds a password, wherever it sits in the list, one shaped like ${NAME} included', () => {
		assert.equal(anyHoldsPassword([PIPELINE, NAMED, RECORD_C]), true);
		assert.equal(anyHoldsPassword([RECORD_A]), true);
		assert.equal(holdsPassword(RECORD_C), true);
		const placeholderShaped: DirectConnection = { ...RECORD_A, config: { host: 'h', password: '${ROCKETRIDE_PG_PASSWORD}' } };
		assert.equal(anyHoldsPassword([PIPELINE, NAMED, placeholderShaped]), true);
	});

	it('does not show when no record holds one: moved, named or pipeline-bound', () => {
		const moved: DirectConnection = { ...RECORD_A, config: withoutLogin(RECORD_A.config), connectionId: 'conn-1' };
		assert.equal(anyHoldsPassword([]), false);
		assert.equal(anyHoldsPassword([PIPELINE, NAMED, moved]), false);
	});
});
