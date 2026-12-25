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
// RESOLVER — a direct record's temp pipeline: starting, restarting, refusing
// =============================================================================
//
// What these prove: a revival of a record deleted or no longer direct is
// refused; a control running the record's previous settings is stopped and
// started once more, and refused when that happens again, with no holder
// left on a stopped control; a database node named tools gets an id of its
// own; the temp pipeline runs for the app that opened it; a run whose reply
// names no connection for the node, or another owner's, is stopped when this
// call started it and left running when it was live; a refusal is read into
// plain data that crosses the tool channel.
// =============================================================================

import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import type { RocketRideClient } from 'rocketride';
import type { DirectDatabase, PipelineDatabase } from '../src/connect';
import { deleteSavedDatabase, loadSavedDatabases, resetSavedDatabases, upsertSavedDatabase } from '../src/connect/savedDatabases';
import { endpointForDatabase, openRefusalOf, releaseDirectEndpoint, resolveEndpoint, revivalFor } from '../src/connect/resolver';
import * as resolverModule from '../src/connect/resolver';
import { createSqlSession } from '../src/connect/session';
import { setDirectAppId } from '../src/connect';
import { localSidebarBridge } from '../src/sqlBridge';
import type { SqlOpenFailure } from '../src/sqlBridge';

/** The test runner's module loader: the shell stub is set up through it. */
const load = createRequire(__filename);

// =============================================================================
// FIXTURES
// =============================================================================

/**
 * A direct record on the person's own `Sales DB`, under an id of the test's own.
 *
 * @param id - The record's id.
 * @param provider - The database node's provider.
 * @returns The record.
 */
const record = (id: string, provider = 'rocketride.db_postgres'): DirectDatabase => ({
	id,
	name: 'Bound',
	mode: 'direct',
	provider,
	connection: { type: 'postgres', name: 'Sales DB', level: 'user' },
	database: 'sales',
});

/**
 * ClickHouse's full definition, as the catalogue serves it from
 * nodes/src/nodes/db_clickhouse/services.json: no setting of its own for the
 * database, and a connection that narrows nothing. The database is a field of
 * its connection.
 */
const CLICKHOUSE = {
	credentials: { type: 'clickhouse', label: 'ClickHouse' },
	properties: [
		{ name: 'clickhouse.db_description', path: 'db_description', type: 'string' },
		{ name: 'clickhouse.table', path: 'table', type: 'string' },
		{ name: 'clickhouse.max_attempts', path: 'max_attempts', type: 'integer' },
		{ name: 'clickhouse.allow_execute', path: 'allow_execute', type: 'boolean' },
	],
};

/** A direct ClickHouse record: it names no database, which its connection holds. */
const CLICKHOUSE_RECORD: DirectDatabase = {
	id: 'c19',
	name: 'Analytics',
	mode: 'direct',
	provider: 'rocketride.db_clickhouse',
	connection: { type: 'clickhouse', name: 'Sales DB', level: 'user' },
};

/** A pipeline-bound record. */
const PIPELINE: PipelineDatabase = { id: 'p1', name: 'Orders', mode: 'pipeline', address: 'acme.orders', pipelineName: 'Orders', nodeId: 'db_postgres_1' };

/** The person's own `Sales DB`, as a start reply names it. */
const MINE = { id: 'k1', name: 'Sales DB', level: 'user' };

/**
 * A client whose user store holds `stored`.
 *
 * @param stored - What the store file holds.
 * @returns The client.
 */
function storeClient(stored: unknown[]): RocketRideClient {
	return {
		fsMkdir: async () => undefined,
		fsReadJson: async () => JSON.parse(JSON.stringify(stored)),
		fsReadJsonVersioned: async () => ({ value: JSON.parse(JSON.stringify(stored)) }),
		fsWriteJsonVersioned: async (_path: string, value: unknown[]) => { stored = value; },
	} as unknown as RocketRideClient;
}

/**
 * A client whose n-th start answers a new control id with `replies[n]` beside
 * it (or a started run on the person's own connection past the list),
 * recording every start and stop in the order made.
 *
 * @param replies - The start replies, past the token.
 * @returns The client and what it recorded.
 */
function replyingClient(replies: Array<Record<string, unknown>> = []): { client: RocketRideClient; calls: Array<[string, unknown]> } {
	const calls: Array<[string, unknown]> = [];
	let started = 0;
	const client = {
		getAccountInfo: () => ({ organization: { developerId: 'acme' } }),
		getService: async () => ({ properties: [{ name: 'database', path: 'database' }] }),
		use: async (spec: unknown) => {
			calls.push(['use', spec]);
			const reply = replies[started] ?? { converged: 'started', credentials: { db_postgres_1: MINE } };
			started += 1;
			return { token: `ctl-${started}`, ignored: [], ...reply };
		},
		terminate: async (address: string) => { calls.push(['terminate', address]); },
	} as unknown as RocketRideClient;
	return { client, calls };
}

beforeEach(() => resetSavedDatabases());
afterEach(() => resetSavedDatabases());

// =============================================================================
// STARTING AND REVIVING
// =============================================================================

describe('a direct record\'s temp pipeline', () => {
	it('refuses a revival once the record is deleted or no longer direct, never starting from the copy it was opened with', async () => {
		const db = record('c11');
		await loadSavedDatabases(storeClient([db]));
		const { client, calls } = replyingClient();
		const endpoint = await resolveEndpoint(client, db);
		const revive = revivalFor(endpoint.key)!;

		// Deleted: refused, nothing started
		await deleteSavedDatabase(db.id);
		await assert.rejects(revive(), /Bound was deleted or is no longer opened directly/);

		// The id now names a pipeline-bound record: refused too
		await upsertSavedDatabase({ ...PIPELINE, id: db.id });
		await assert.rejects(revive(), /no longer opened directly/);
		assert.deepEqual(calls.map(([name]) => name), ['use']);
		await releaseDirectEndpoint(client, endpoint.key);
	});

	it('starts a revival with the record as it is now: its connection name edited', async () => {
		const db = record('c12');
		await loadSavedDatabases(storeClient([db]));
		const { client, calls } = replyingClient();
		const endpoint = await resolveEndpoint(client, db);

		await upsertSavedDatabase({ ...db, connection: { ...db.connection, name: 'Sales replica' } });
		await revivalFor(endpoint.key)!();
		const spec = calls[1]![1] as { pipeline: { project_id: string; components: Array<{ config: Record<string, unknown> }> } };
		assert.equal(spec.pipeline.components[1]!.config.connection, 'Sales replica');
		// One project id per record, whatever connection it names: the documents and history stay its own
		assert.equal(spec.pipeline.project_id, 'sqldb-c12');
		await releaseDirectEndpoint(client, endpoint.key);
	});

	it('restarts once a control of the record that runs its previous settings', async () => {
		const { client, calls } = replyingClient([{ converged: 'none', ignored: ['pipeline'], credentials: { db_postgres_1: MINE } }]);
		const endpoint = await resolveEndpoint(client, record('c15'));

		// The attached control is stopped, and the second start answers with the record's own settings
		assert.deepEqual(calls.map(([name]) => name), ['use', 'terminate', 'use']);
		assert.equal(calls[1]![1], 'ctl-1');
		assert.equal(endpoint.address, 'ctl-2');
		await releaseDirectEndpoint(client, endpoint.key);
	});

	it('refuses a start that attaches to the previous settings again, running nothing against them', async () => {
		const stuck = { converged: 'none', ignored: ['pipeline'], credentials: { db_postgres_1: MINE } };
		const { client, calls } = replyingClient([stuck, stuck]);
		const db = record('c16');
		await assert.rejects(resolveEndpoint(client, db), /Bound is still running with its previous settings and could not be restarted with the new ones: close every query tab using it and open it again/);

		// One restart, never a second; the second control is stopped too, and no endpoint holds either
		assert.deepEqual(calls.map(([name]) => name), ['use', 'terminate', 'use', 'terminate']);
		assert.equal(calls[3]![1], 'ctl-2');
		assert.equal(endpointForDatabase(db).address, '');
		assert.equal(revivalFor(endpointForDatabase(db).key), undefined);
	});

	it('drops the cached address before stopping the control it names, so a refused restart leaves no holder on it', async () => {
		const db = record('c17');
		await loadSavedDatabases(storeClient([db]));
		const calls: Array<[string, unknown]> = [];
		let uses = 0;
		// Every start attaches to the one control, ctl-1: first with the record's settings, then (the
		// record edited meanwhile) with the previous ones, which no restart cures
		const client = {
			getService: async () => ({ properties: [{ name: 'database', path: 'database' }] }),
			use: async (spec: unknown) => {
				calls.push(['use', spec]);
				return { token: 'ctl-1', ignored: uses++ === 0 ? [] : ['pipeline'], converged: 'none', credentials: { db_postgres_1: MINE } };
			},
			terminate: async (address: string) => { calls.push(['terminate', address]); },
		} as unknown as RocketRideClient;
		const endpoint = await resolveEndpoint(client, db);
		assert.equal(endpointForDatabase(db).address, 'ctl-1');

		await upsertSavedDatabase({ ...db, database: 'other' });
		await assert.rejects(revivalFor(endpoint.key)!(), /still running with its previous settings/);
		assert.ok(calls.some(([name, address]) => name === 'terminate' && address === 'ctl-1'));
		assert.equal(endpointForDatabase(db).address, '');
		await releaseDirectEndpoint(client, endpoint.key);
	});

	it('gives a database node named tools an id of its own, never the tools source\'s', async () => {
		// The catalog offers a developer's database node too, and acme.tools is a name a developer may publish
		const { client, calls } = replyingClient([{ converged: 'started', credentials: { tools_2: MINE } }]);
		const endpoint = await resolveEndpoint(client, record('c18', 'acme.tools'));
		const spec = calls[0]![1] as { pipeline: { components: Array<{ id: string }> } };
		assert.deepEqual(spec.pipeline.components.map((c) => c.id), ['tools_1', 'tools_2']);
		await releaseDirectEndpoint(client, endpoint.key);
	});

	it('starts a ClickHouse record, whose database is its connection\'s, naming only the connection', async () => {
		const { client, calls } = replyingClient([{ converged: 'started', credentials: { db_clickhouse_1: MINE } }]);
		client.getService = async () => CLICKHOUSE as never;
		const endpoint = await resolveEndpoint(client, CLICKHOUSE_RECORD);
		const spec = calls[0]![1] as { pipeline: { components: Array<{ id: string; config: Record<string, unknown> }> } };
		assert.equal(spec.pipeline.components[1]!.id, 'db_clickhouse_1');
		assert.deepEqual(spec.pipeline.components[1]!.config, { connection: 'Sales DB', allow_execute: true });
		await releaseDirectEndpoint(client, endpoint.key);
	});

	it('refuses a ClickHouse record saved with a database of its own, starting nothing', async () => {
		const { client, calls } = replyingClient();
		client.getService = async () => CLICKHOUSE as never;
		await assert.rejects(
			resolveEndpoint(client, { ...CLICKHOUSE_RECORD, database: 'sales' }),
			/^Error: Analytics names the database sales, but its database node opens the database its connection names: edit it and save it again$/,
		);
		assert.deepEqual(calls, []);
	});

	it('refuses a record that names no database when its node has a setting for one, starting nothing', async () => {
		const { client, calls } = replyingClient();
		const { database: _dropped, ...bare } = record('c20');
		await assert.rejects(resolveEndpoint(client, bare), /^Error: Bound names no database, and its database node needs one: edit it and name the database$/);
		assert.deepEqual(calls, []);
	});

	it('runs for the app that opened it, and for none when no app is named', async () => {
		const { client, calls } = replyingClient();
		try {
			setDirectAppId('store.sql');
			const endpoint = await resolveEndpoint(client, record('c25'));
			assert.equal((calls[0]![1] as { appId?: string }).appId, 'store.sql');
			await releaseDirectEndpoint(client, endpoint.key);
		} finally {
			setDirectAppId(undefined);
		}
		const bare = replyingClient();
		const endpoint = await resolveEndpoint(bare.client, record('c26'));
		assert.equal('appId' in (bare.calls[0]![1] as object), false);
		await releaseDirectEndpoint(bare.client, endpoint.key);
	});
});

// =============================================================================
// THE CONNECTION THE RUN GOT
// =============================================================================

describe('the connection a direct record\'s run got', () => {
	it('refuses a run whose reply names no connection for the node, stopping it only when this call started it', async () => {
		for (const [id, reply] of [['c42', { converged: 'started' }], ['c43', { converged: 'started', credentials: { tools_1: MINE } }]] as const) {
			const { client, calls } = replyingClient([reply]);
			await assert.rejects(resolveEndpoint(client, record(id)), /^Error: The run started for Bound did not say which connection it logs in with, so it was stopped before anything ran: open the database again$/);
			assert.deepEqual(calls.map(([name]) => name), ['use', 'terminate']);
		}
		// A stop the server refused is never told as one that happened
		const unstoppable = replyingClient([{ converged: 'started' }]);
		unstoppable.client.terminate = async () => { throw new Error('the server is gone'); };
		await assert.rejects(resolveEndpoint(unstoppable.client, record('c45')), /^Error: The run started for Bound did not say which connection it logs in with, and stopping it failed: close every query tab using it, then open the database again$/);
		const attached = replyingClient([{ converged: 'none' }]);
		await assert.rejects(resolveEndpoint(attached.client, record('c44')), /^Error: Bound is already open in a run that did not say which connection it logs in with, so that run was not used and was left running/);
		assert.deepEqual(attached.calls.map(([name]) => name), ['use']);
	});

	it('leaves a live run on another owner\'s connection running, and refuses it', async () => {
		const db = record('c41');
		const { client, calls } = replyingClient([{ converged: 'none', credentials: { db_postgres_1: { id: 'k7', name: 'Sales DB', level: 'org' } } }]);
		await assert.rejects(resolveEndpoint(client, db), (err: Error & { code?: unknown }) => {
			assert.equal(err.code, 'SQL_CONNECTION_LEVEL_CHANGED');
			assert.equal(err.message, 'The name "Sales DB" now finds the organization\'s connection; when Bound was saved it found yours. Nothing was run.');
			return true;
		});
		assert.deepEqual(calls.map(([name]) => name), ['use']);
		assert.equal(endpointForDatabase(db).address, '');
	});

	it('tells an open document of its record when a revival finds the name moved to another owner, and no longer after it stops watching', async () => {
		const db = record('c47');
		await loadSavedDatabases(storeClient([db]));
		const team = { converged: 'started', credentials: { db_postgres_1: { id: 'k2', name: 'Sales DB', level: 'team' } } };
		const { client } = replyingClient([{ converged: 'started', credentials: { db_postgres_1: MINE } }, team, team]);
		const endpoint = await resolveEndpoint(client, db);
		const told: Array<{ code?: unknown; levelChange?: unknown }> = [];
		const watch = (resolverModule as unknown as { watchLevelChange?: (key: string, listener: (err: Error & { code?: unknown; levelChange?: unknown }) => void) => () => void }).watchLevelChange;
		const stop = watch?.(endpoint.key, (err) => void told.push({ code: err.code, levelChange: err.levelChange }));
		await assert.rejects(revivalFor(endpoint.key)!(), /now finds your team's connection/);
		assert.deepEqual(told, [{ code: 'SQL_CONNECTION_LEVEL_CHANGED', levelChange: { saved: 'user', found: { id: 'k2', name: 'Sales DB', level: 'team' } } }]);
		stop?.();
		await assert.rejects(revivalFor(endpoint.key)!(), /now finds your team's connection/);
		assert.equal(told.length, 1, 'a document that stopped watching is not told');
		await releaseDirectEndpoint(client, endpoint.key);
	});

	it('stops an open record in the sidebar, as its open would, when any call on it finds the name moved: a schema refresh, a query', async () => {
		const db = record('c48');
		await loadSavedDatabases(storeClient([db]));
		const team = { converged: 'started', credentials: { db_postgres_1: { id: 'k2', name: 'Sales DB', level: 'team' } } };
		const { client } = replyingClient([{ converged: 'started', credentials: { db_postgres_1: MINE } }, team, team, team]);
		// Every tool call finds the record's run gone: its connection was deleted
		Object.assign(client, { tool: async () => { throw Object.assign(new Error('Task is not registered'), { code: 'TASK_NOT_REGISTERED' }); } });
		// The full app's realm client, as the sidebar's open takes it
		load('shell').ConnectionManager = { getInstance: () => ({ getClient: () => client, isConnected: () => true }) };

		// The record opens from the sidebar; its refusals reach the sidebar's stop
		const told: SqlOpenFailure[] = [];
		const stop = localSidebarBridge.subscribeError((failure) => void told.push(failure));
		localSidebarBridge.openDatabase(db);
		await new Promise((resolve) => setImmediate(resolve));
		assert.deepEqual(told, [], 'the record opened');

		// Refresh Schema, then a query: each shows the stop with whose connection the name finds now
		const session = createSqlSession(client, endpointForDatabase(db));
		const change = { saved: 'user', found: { id: 'k2', name: 'Sales DB', level: 'team' } };
		const stopped = { message: 'The name "Sales DB" now finds your team\'s connection; when Bound was saved it found yours. Nothing was run.', code: 'SQL_CONNECTION_LEVEL_CHANGED', levelChange: change, databaseId: 'c48' };
		await assert.rejects(session.refreshSchema(), /now finds your team's connection/);
		assert.deepEqual(told.at(-1), stopped);
		told.length = 0;
		await assert.rejects(session.execute('SELECT 1', { idempotent: true }), /now finds your team's connection/);
		assert.deepEqual(told, [stopped]);
		stop();
		await releaseDirectEndpoint(client, endpointForDatabase(db).key);
	});

	it('checks the run a restart started too', async () => {
		const db = record('c46');
		const { client, calls } = replyingClient([
			{ converged: 'none', ignored: ['pipeline'], credentials: { db_postgres_1: MINE } },
			{ converged: 'started', credentials: { db_postgres_1: { id: 'k2', name: 'Sales DB', level: 'team' } } },
		]);
		await assert.rejects(resolveEndpoint(client, db), /now finds your team's connection/);
		assert.deepEqual(calls.map(([name]) => name), ['use', 'terminate', 'use', 'terminate']);
		assert.equal(endpointForDatabase(db).address, '');
	});
});

// =============================================================================
// READING A REFUSAL
// =============================================================================

describe('a refusal read into plain data', () => {
	/** A `TASK_AUTH_REQUIRED` refusal as the SDK raises it, naming two nodes. */
	const refusal = Object.assign(new Error('Nodes cannot run on the connection they name'), {
		code: 'TASK_AUTH_REQUIRED',
		missing: [
			{ node: 'llm_1', type: 'anthropic', label: 'Anthropic', reason: 'name_not_found', name: 'Claude', text: 'no Anthropic connection called "Claude" is available to you' },
			{ node: 'db_postgres_1', type: 'postgres', label: 'PostgreSQL', reason: 'not_allowed', name: 'Sales DB', level: 'team', credentialId: 'k3', scopes: ['sales'], text: 'Sales DB (your team\'s) does not allow sales' },
		],
	});

	it('takes the database node\'s entry, whole as the server sent it but for its node, and shows its sentence', () => {
		assert.deepEqual(openRefusalOf(refusal, 'db_postgres_1'), {
			message: 'Sales DB (your team\'s) does not allow sales',
			code: 'TASK_AUTH_REQUIRED',
			missing: { type: 'postgres', label: 'PostgreSQL', reason: 'not_allowed', name: 'Sales DB', level: 'team', credentialId: 'k3', scopes: ['sales'], text: 'Sales DB (your team\'s) does not allow sales' },
		});
	});

	it('reads the same refusal again once it crossed the tool channel as one entry', () => {
		const once = openRefusalOf(refusal, 'db_postgres_1');
		const { message, ...carried } = once;
		assert.deepEqual(openRefusalOf(Object.assign(new Error(message), carried)), once);
	});

	/** The question a refusal carries when the database node's use waits for its owner's answer. */
	const question = {
		subject: { kind: 'app', publisherOrgId: 'o-rr', publisher: 'rocketride', name: 'rocketride.sql', version: 3 },
		uses: [{ node: 'db_postgres_1', type: 'postgres', label: 'PostgreSQL', name: 'Sales DB', level: 'user', connectionId: 'k3', settings: { database: 'sales' }, platformNode: true, answerable: true, granted: false }],
	};
	/** The database node's entry of a refusal that waits for an answer. */
	const waiting = { node: 'db_postgres_1', type: 'postgres', label: 'PostgreSQL', reason: 'consent_needed', name: 'Sales DB', level: 'user', text: 'Sales DB (yours) has not been allowed for this agent' };

	it('keeps the question of a refusal that waits only for an answer, also once it crossed the tool channel', () => {
		const asked = Object.assign(new Error('Nodes cannot run on the connection they name'), { code: 'TASK_AUTH_REQUIRED', missing: [waiting], consent: question });
		const once = openRefusalOf(asked, 'db_postgres_1');
		assert.deepEqual(once, {
			message: 'Sales DB (yours) has not been allowed for this agent',
			code: 'TASK_AUTH_REQUIRED',
			missing: { type: 'postgres', label: 'PostgreSQL', reason: 'consent_needed', name: 'Sales DB', level: 'user', text: 'Sales DB (yours) has not been allowed for this agent' },
			consent: question,
		});
		const { message, ...carried } = once;
		assert.deepEqual(openRefusalOf(Object.assign(new Error(message), carried)), once);
	});

	it('keeps no question when the refusal also names a connection problem, which is fixed first', () => {
		const mixed = Object.assign(new Error('Nodes cannot run on the connection they name'), { code: 'TASK_AUTH_REQUIRED', missing: [...refusal.missing, waiting], consent: question });
		assert.equal('consent' in openRefusalOf(mixed, 'db_postgres_1'), false);
	});

	it('reads a level change, and keeps any other error\'s words', () => {
		const change = { saved: 'user', found: { id: 'k9', name: 'Sales DB', level: 'team' } };
		assert.deepEqual(openRefusalOf(Object.assign(new Error('moved'), { code: 'SQL_CONNECTION_LEVEL_CHANGED', levelChange: change })), { message: 'moved', code: 'SQL_CONNECTION_LEVEL_CHANGED', levelChange: change });
		assert.deepEqual(openRefusalOf(new Error('socket hang up')), { message: 'socket hang up' });
		assert.deepEqual(openRefusalOf('plain words'), { message: 'plain words' });
	});
});
