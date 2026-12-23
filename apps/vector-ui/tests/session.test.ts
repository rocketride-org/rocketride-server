// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Session: `stats` at the saved address, a node that refuses it, and the
 * question that tells whether a node takes writes.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { ExplorerClient } from 'shared/explorer';
import { readStats, readWriteAccess } from '../src/connect';

const CONN = { id: 'v1', name: 'Docs', address: 'acme.kb', storeNodeId: 'rrvector_1' };

/**
 * A client whose every tool call gets one answer.
 *
 * @param answer - The answer; an Error is thrown.
 * @returns The client and its recorded calls.
 */
function fakeClient(answer: unknown) {
	const calls: unknown[] = [];
	const client = { tool: async (call: unknown) => { calls.push(call); if (answer instanceof Error) throw answer; return answer; } } as unknown as ExplorerClient;
	return { client, calls };
}

describe('the session', () => {
	it('calls `stats` at the saved address with the saved node', async () => {
		const { client, calls } = fakeClient({ success: true, count: 5, document_count: 4, model: 'm', vector_size: 384 });
		assert.equal((await readStats(client, CONN)).document_count, 4);
		assert.deepEqual(calls, [{ address: 'acme.kb', nodeId: 'rrvector_1', tool: 'stats', input: {} }]);
	});

	it('throws the sentence of a node whose tools are off', async () => {
		const { client } = fakeClient({ success: false, error: 'rrvector.stats is disabled for this node: tools are off' });
		await assert.rejects(readStats(client, CONN), /tools are off/);
	});

	it('says which setting to turn on when the node offers no `stats` tool', async () => {
		// What the server throws for a node whose "Expose as tools" is off.
		const { client } = fakeClient(new Error('No handler found for tool "stats" on node "rrvector_1"'));
		await assert.rejects(readStats(client, CONN), /Expose as tools/);
		await assert.rejects(readStats(fakeClient(new Error('connection lost')).client, CONN), /connection lost/);
	});

	it('keeps a null document count apart from 0', async () => {
		for (const count of [null, 0]) {
			const { client } = fakeClient({ success: true, count: 5, document_count: count, model: 'm', vector_size: 384 });
			assert.equal((await readStats(client, CONN)).document_count, count);
		}
	});

	it('asks about writes with an empty list, which changes nothing', async () => {
		const { client, calls } = fakeClient({ success: false, error: 'soft_delete requires a non-empty "object_ids" array' });
		assert.equal(await readWriteAccess(client, CONN), 'writable');
		assert.deepEqual(calls, [{ address: 'acme.kb', nodeId: 'rrvector_1', tool: 'soft_delete', input: { object_ids: [] } }]);
	});

	it('is read-only without the tool or when the node says writes are off, and unknown after any other failure', async () => {
		const access = (answer: unknown) => readWriteAccess(fakeClient(answer).client, CONN);
		assert.equal(await access(new Error('No handler found for tool "soft_delete" on node "rrvector_1"')), 'read-only');
		assert.equal(await access({ success: false, error: 'rrvector.soft_delete is disabled for this node: writes through tools are off' }), 'read-only');
		assert.equal(await access(new Error('connection lost')), 'unknown');
		assert.equal(await access({ success: false, error: 'the store could not be opened' }), 'unknown');
	});
});
