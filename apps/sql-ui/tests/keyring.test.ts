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
// whose connection was deleted needs a connection; the temp pipeline's node
// has its connection chosen under the key and node id its run reads; the
// banner shows whenever any record still holds a password.
// =============================================================================

import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { CreateCredentialParams, CredentialRecord, CredentialSummary, RocketRideClient } from 'rocketride';
import type { DirectConnection, PipelineBoundConnection, SavedSqlConnection } from '../src/connect';
import {
	MOVE_BANNER_TEXT, anyHoldsPassword, connectionNameFor, connectionNeed, holdsPassword, loginDraftOf, loginFromDraft, moveAllToConnections, moveRecordToConnection, withoutLogin,
} from '../src/connect/keyring';
import type { SqlKeyring } from '../src/connect/keyring';
import { getSavedConnections, loadSavedConnections, resetSavedConnections, upsertSavedConnection } from '../src/connect/savedConnections';
import { resolveEndpoint } from '../src/connect/resolver';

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
	provider: 'db_postgres',
	config: { host: 'db.example.com', port: 5433, user: 'shop', password: PASSWORD_A, database: 'shop', table: 'orders', allow_execute: true },
};

/** An old record with no host: its move fails before anything is created. */
const RECORD_B: DirectConnection = {
	id: 'bbbb2222-0000',
	name: 'Broken',
	mode: 'direct',
	provider: 'db_mysql',
	config: { user: 'root', password: PASSWORD_B, database: 'crm' },
};

/** An old record in the profile form, with TLS settings. */
const RECORD_C: DirectConnection = {
	id: 'cccc3333-0000',
	name: 'Legacy',
	mode: 'direct',
	provider: 'db_mysql',
	config: { profile: 'default', default: { host: 'mysql.local', user: 'app', password: PASSWORD_C, database: 'legacy', sslmode: 'require', table: 't' } },
};

/** An old record whose create the keyring refuses, echoing the password. */
const RECORD_D: DirectConnection = {
	id: 'dddd4444-0000',
	name: 'Echo',
	mode: 'direct',
	provider: 'db_postgres',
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
	provider: 'db_postgres',
	config: { database: 'named' },
	connectionId: 'conn-named',
};

// =============================================================================
// FAKES
// =============================================================================

/** A keyring that records every create and refuses RECORD_D's. */
function fakeKeyring(): { keyring: SqlKeyring; created: CreateCredentialParams[] } {
	const created: CreateCredentialParams[] = [];
	const keyring: SqlKeyring = {
		list: async () => [] as CredentialRecord[],
		create: async (params) => {
			if (params.secretFields.password === PASSWORD_D) throw new Error(`refused: the password ${PASSWORD_D} is too weak`);
			created.push(params);
			return { id: `conn-${created.length}`, scope: 'user', scopeId: 'u1', scopeName: 'Pat', type: params.type, name: params.name, origin: '', status: 'active' } as CredentialSummary;
		},
		allow: async () => { throw new Error('not used'); },
		credentialType: async (provider) => (provider === 'db_mysql' ? 'mysql' : 'postgres'),
	};
	return { keyring, created };
}

/** A client whose user store holds `stored` and records every write's bytes. */
function fakeStoreClient(stored: SavedSqlConnection[]): { client: RocketRideClient; writes: string[] } {
	const writes: string[] = [];
	const client = {
		fsMkdir: async () => undefined,
		fsReadJson: async () => JSON.parse(JSON.stringify(stored)),
		fsWriteJson: async (_path: string, value: unknown) => { writes.push(JSON.stringify(value)); },
	} as unknown as RocketRideClient;
	return { client, writes };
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

		const failures = await moveAllToConnections(keyring, getSavedConnections(), upsertSavedConnection);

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
		assert.deepEqual(written[0], { id: RECORD_A.id, name: 'Shop DB', mode: 'direct', provider: 'db_postgres', config: { database: 'shop', table: 'orders', allow_execute: true }, connectionId: 'conn-1' });
		assert.deepEqual(written[3], { id: RECORD_C.id, name: 'Legacy', mode: 'direct', provider: 'db_mysql', config: { profile: 'default', default: { database: 'legacy', table: 't' } }, connectionId: 'conn-2' });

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
		const failures = await moveAllToConnections(keyring, [PIPELINE, NAMED], (conn) => commits.push(conn));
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
		// A keyring whose names are unique per scope, refusing a taken one in the server's own words
		const names = new Set<string>();
		const created: CreateCredentialParams[] = [];
		const keyring: SqlKeyring = {
			list: async () => [] as CredentialRecord[],
			create: async (params) => {
				if (names.has(params.name)) throw new Error(`This scope already has a ${params.type} account named '${params.name}'`);
				names.add(params.name);
				created.push(params);
				return { id: `conn-${created.length}`, scope: 'user', scopeId: 'u1', scopeName: 'Pat', type: params.type, name: params.name, origin: '', status: 'active' } as CredentialSummary;
			},
			allow: async () => { throw new Error('not used'); },
			credentialType: async () => 'postgres',
		};

		// Step 1: the first move creates its connection, and its rewrite never lands (nothing is committed)
		const lost = await moveRecordToConnection(keyring, RECORD_A);
		assert.equal(lost.connectionId, 'conn-1');

		// Step 2: the record still holds its password, so it moves again, under the next free name
		const moved: SavedSqlConnection[] = [];
		const failures = await moveAllToConnections(keyring, [RECORD_A], (conn) => moved.push(conn));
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

	it('retries only a taken name, and only so many times', async () => {
		// A refusal for any other reason is not retried
		let tries = 0;
		const refusing: SqlKeyring = {
			list: async () => [] as CredentialRecord[],
			create: async () => { tries++; throw new Error('the keyring is unavailable'); },
			allow: async () => { throw new Error('not used'); },
			credentialType: async () => 'postgres',
		};
		await assert.rejects(moveRecordToConnection(refusing, RECORD_A), /unavailable/);
		assert.equal(tries, 1);

		// Every name taken: it gives up after the bound, naming the refusal
		tries = 0;
		const full: SqlKeyring = { ...refusing, create: async (params) => { tries++; throw new Error(`This scope already has a postgres account named '${params.name}'`); } };
		await assert.rejects(moveRecordToConnection(full, RECORD_A), /already has a postgres account named/);
		assert.equal(tries, 9);
	});

	it('names a connection in the characters the keyring accepts, within 64', () => {
		assert.equal(connectionNameFor('My DB (prod)', '3f2a9c1e-5b7d'), 'My-DB-prod-3f2a9c1e');
		const long = connectionNameFor('x'.repeat(200), 'abcdef0123');
		assert.ok(long.length <= 64 && /^[A-Za-z0-9_-]+$/.test(long));
		const retry = connectionNameFor('x'.repeat(200), 'abcdef0123', 9);
		assert.ok(retry.length <= 64 && retry.endsWith('-abcdef01-9'));
	});

	it('starts the editor\'s new connection from an old record, but never from an environment reference', () => {
		assert.deepEqual(loginDraftOf(RECORD_A), { host: 'db.example.com', port: '5433', user: 'shop', password: PASSWORD_A, sslmode: '' });
		const envRef: DirectConnection = { ...RECORD_A, config: { host: 'h', user: 'u', password: '${ROCKETRIDE_PG_PASSWORD}', database: 'd' } };
		assert.equal(loginDraftOf(envRef).password, '');
		assert.deepEqual(loginFromDraft({ host: ' h ', port: '', user: 'u', password: 'p', sslmode: '' }, 'postgres', 'd'), { host: 'h', port: 5432, user: 'u', password: 'p', database: 'd' });
		assert.throws(() => loginFromDraft({ host: 'h', port: '99999', user: 'u', password: 'p', sslmode: '' }, 'postgres', 'd'), /port/);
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

	it('marks a direct record naming no connection, and offers a move for one holding a password', () => {
		const unnamed: DirectConnection = { id: NAMED.id, name: NAMED.name, mode: 'direct', provider: NAMED.provider, config: NAMED.config };
		assert.equal(connectionNeed(unnamed, null), 'needs-connection');
		assert.equal(connectionNeed(RECORD_A, new Set()), 'move');
		const envRef: DirectConnection = { ...unnamed, config: { host: 'h', password: '${ROCKETRIDE_PG_PASSWORD}' } };
		assert.equal(connectionNeed(envRef, null), 'needs-connection');
	});

	it('never marks a pipeline-bound record', () => {
		assert.equal(connectionNeed(PIPELINE, new Set()), 'ready');
	});
});

// =============================================================================
// CHOOSE BEFORE USE
// =============================================================================

describe('the temp pipeline\'s connection choice', () => {
	/** A client that records `choose` and `use` in the order they are made. */
	function recordingClient(): { client: RocketRideClient; calls: Array<[string, unknown]> } {
		const calls: Array<[string, unknown]> = [];
		const client = {
			credentials: {
				choose: async (agentKey: string, nodeId: string, changes: unknown) => {
					calls.push(['choose', { agentKey, nodeId, changes }]);
					return { teams: {} };
				},
			},
			use: async (spec: unknown) => {
				calls.push(['use', spec]);
				return { token: 'ctl-1' };
			},
			terminate: async () => undefined,
		} as unknown as RocketRideClient;
		return { client, calls };
	}

	it('chooses the record\'s connection under dev:<project id> for <provider>_1, before the pipeline starts', async () => {
		const { client, calls } = recordingClient();
		const conn: DirectConnection = { id: 'c9', name: 'Shop', mode: 'direct', provider: 'db_postgres', config: { database: 'shop', host: 'stale', password: 'stale-secret' }, connectionId: 'conn-k1' };
		await resolveEndpoint(client, conn);

		assert.deepEqual(calls.map(([name]) => name), ['choose', 'use']);
		const choose = calls[0]![1] as { agentKey: string; nodeId: string; changes: unknown };
		const spec = calls[1]![1] as { pipeline: { project_id: string; components: Array<{ id: string; provider: string; config: Record<string, unknown> }> } };

		// The key is the dev key of the very project id the pipeline starts
		// under, and the node is the database component it starts
		assert.equal(choose.agentKey, 'dev:sqlconn-c9');
		assert.equal(choose.agentKey, `dev:${spec.pipeline.project_id}`);
		assert.equal(choose.nodeId, 'db_postgres_1');
		assert.equal(choose.nodeId, spec.pipeline.components.find((c) => c.provider === 'db_postgres')!.id);
		assert.deepEqual(choose.changes, [{ level: { kind: 'user' }, connectionId: 'conn-k1' }]);

		// The node config the pipeline starts with carries no login field
		assert.deepEqual(spec.pipeline.components[1]!.config, { database: 'shop' });
	});

	it('chooses nothing for a record naming no connection: the server refuses the run', async () => {
		const { client, calls } = recordingClient();
		await resolveEndpoint(client, { id: 'c10', name: 'Old', mode: 'direct', provider: 'db_mysql', config: { database: 'x' } });
		assert.deepEqual(calls.map(([name]) => name), ['use']);
	});
});

// =============================================================================
// THE BANNER
// =============================================================================

describe('the saved-passwords banner', () => {
	it('says exactly what the passwords risk and what moving does', () => {
		assert.equal(MOVE_BANNER_TEXT, 'Saved passwords here are stored in your workspace settings. Move them into connections, which keep them encrypted.');
	});

	it('shows whenever any record holds a password, wherever it sits in the list', () => {
		assert.equal(anyHoldsPassword([PIPELINE, NAMED, RECORD_C]), true);
		assert.equal(anyHoldsPassword([RECORD_A]), true);
		assert.equal(holdsPassword(RECORD_C), true);
	});

	it('does not show when no record holds one: moved, named, pipeline-bound, or an environment reference', () => {
		const moved: DirectConnection = { ...RECORD_A, config: withoutLogin(RECORD_A.config), connectionId: 'conn-1' };
		const envRef: DirectConnection = { ...RECORD_A, config: { host: 'h', password: '${ROCKETRIDE_PG_PASSWORD}' } };
		assert.equal(anyHoldsPassword([]), false);
		assert.equal(anyHoldsPassword([PIPELINE, NAMED, moved, envRef]), false);
	});
});
