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
// APP INSTANCES — the stores and the bridge SQL Explorer actually ships
// =============================================================================
//
// The shared explorer suites build their own stores. These tests drive the
// app's own module-scope instances instead, so the names SQL Explorer passes
// are pinned where it passes them: the workspace preference keys and the
// statement field of its history, the file and the pre-address filter of its
// saved connections, and the sql.* op names its controller serves and its
// frames call. Every expected value is repeated here on purpose.
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { RocketRideClient } from 'rocketride';
import type { SavedSqlConnection } from '../src/connect';
import { getSavedConnections, loadSavedConnections, upsertSavedConnection } from '../src/connect';
import { attachPrefs, setRecording } from '../src/history/historyStore';
import { emitRun } from '../src/history/runEvents';
import { createSqlOpsClient } from '../src/ops';
import { createSidebarToolBridge } from '../src/sqlBridge';

// =============================================================================
// FAKES
// =============================================================================

/** The shell's preference accessor, as the history store takes it. */
type IPrefsApi = Parameters<typeof attachPrefs>[0];

/** The shell's tool channel, as the bridge and the ops client take it. */
type ToolChannel = Parameters<typeof createSqlOpsClient>[0];

/** A pipeline-bound connection. */
const PIPE: SavedSqlConnection = { id: 'p1', name: 'Orders', mode: 'pipeline', address: 'acme.p1', pipelineName: 'Pipeline A', nodeId: 'db_1' };

/** A direct connection. */
const DIRECT: SavedSqlConnection = { id: 'd1', name: 'Shop', mode: 'direct', provider: 'db_mysql', config: { host: 'localhost' } };

/** A fake channel that records publishes and op calls, and serves registered ops. */
interface IFakeChannel {
	channel: ToolChannel;
	/** Every publishState, as [topic, snapshot]. */
	published: Array<[string, unknown]>;
	/** Every op name called. */
	called: string[];
	/** The op names currently served. */
	served(): string[];
}

/**
 * Build a fake channel.
 *
 * @returns The fake and its records.
 */
function fakeChannel(): IFakeChannel {
	const published: Array<[string, unknown]> = [];
	const called: string[] = [];
	const ops = new Map<string, (params: unknown) => unknown>();
	const channel = {
		publishState: (topic: string, snapshot: unknown) => { published.push([topic, snapshot]); },
		onState: () => () => undefined,
		sendEvent: () => undefined,
		onEvent: () => () => undefined,
		call: async (op: string, params?: unknown) => {
			called.push(op);
			const handler = ops.get(op);
			if (!handler) throw new Error(`no op ${op}`);
			return handler(params);
		},
		serveOp: (op: string, handler: (params: unknown) => unknown) => {
			ops.set(op, handler);
			return () => { ops.delete(op); };
		},
	} as unknown as ToolChannel;
	return { channel, published, called, served: () => [...ops.keys()] };
}

// =============================================================================
// HISTORY
// =============================================================================

describe('the app history store', () => {
	it('writes the sql.history and sql.historyRecording preferences, byte for byte', () => {
		const values: Record<string, unknown> = {};
		const api = {
			getPref: (key: string) => values[key],
			setPref: (key: string, value: unknown) => { values[key] = JSON.parse(JSON.stringify(value)); },
		} as IPrefsApi;
		const detach = attachPrefs(api);
		try {
			emitRun('conn-a', { id: 'a-1', sql: 'SELECT 1', at: 10, ms: 3, outcome: 'rows', rows: 1, kind: 'read' });
			// The switch writes through, carrying the batched run with it.
			setRecording('conn-b', false);
			assert.equal(
				JSON.stringify(values),
				'{"sql.history":{"conn-a":[{"id":"a-1","sql":"SELECT 1","at":10,"ms":3,"outcome":"rows","rows":1,"kind":"read"}]},'
					+ '"sql.historyRecording":{"conn-b":false}}',
			);
		} finally {
			detach();
		}
	});
});

// =============================================================================
// SAVED CONNECTIONS AND THE BRIDGE
// =============================================================================

describe('the app saved connections and bridge', () => {
	it('reads and writes .workspace/rocketride.sql.json and drops pre-address records', async () => {
		const mkdirs: string[] = [];
		const reads: string[] = [];
		const writes: Array<[string, string]> = [];
		const legacy = { id: 'old', name: 'Legacy', mode: 'pipeline', projectId: 'p', source: 's', pipelineName: 'Old', nodeId: 'db_1' };
		const client = {
			fsMkdir: async (dir: string) => { mkdirs.push(dir); },
			fsReadJson: async (path: string) => {
				reads.push(path);
				return [legacy, PIPE];
			},
			fsWriteJson: async (path: string, value: unknown) => { writes.push([path, JSON.stringify(value)]); },
		} as unknown as RocketRideClient;
		await loadSavedConnections(client);
		assert.deepEqual(mkdirs, ['.workspace']);
		assert.deepEqual(reads, ['.workspace/rocketride.sql.json']);
		assert.deepEqual(getSavedConnections(), [PIPE]);
		upsertSavedConnection(DIRECT);
		assert.deepEqual(writes, [[
			'.workspace/rocketride.sql.json',
			'[{"id":"p1","name":"Orders","mode":"pipeline","address":"acme.p1","pipelineName":"Pipeline A","nodeId":"db_1"},'
				+ '{"id":"d1","name":"Shop","mode":"direct","provider":"db_mysql","config":{"host":"localhost"}}]',
		]]);
	});

	it('serves sql.resolveEndpoint and sql.releaseEndpoint on the controller, and the frames call them', async () => {
		const fake = fakeChannel();
		const controller = createSidebarToolBridge({ channel: fake.channel });
		try {
			assert.deepEqual(fake.published, [['connections', [PIPE, DIRECT]]]);
			assert.deepEqual(fake.served().sort(), ['sql.releaseEndpoint', 'sql.resolveEndpoint']);
			await assert.rejects(fake.channel.call('sql.resolveEndpoint', { connId: 'missing' }), /No saved connection 'missing'\./);
			// A known connection reaches the resolver, which needs this realm's client.
			await assert.rejects(fake.channel.call('sql.resolveEndpoint', { connId: 'p1' }), /Not connected to a server\./);

			const frame = createSqlOpsClient(fake.channel);
			await assert.rejects(frame.resolveEndpoint('missing'), /No saved connection 'missing'\./);
			assert.deepEqual(fake.called.slice(-1), ['sql.resolveEndpoint']);
			frame.releaseEndpoint('acme.p1:db_1');
			assert.deepEqual(fake.called.slice(-1), ['sql.releaseEndpoint']);
		} finally {
			controller.dispose();
		}
		assert.deepEqual(fake.served(), []);
	});
});
