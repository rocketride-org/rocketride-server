// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Session: `stats` at the saved address, and a node that refuses it.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { ExplorerClient } from 'shared/explorer';
import { createVectorSession, endpointForConnection } from '../src/connect';

const ENDPOINT = endpointForConnection({ id: 'v1', name: 'Docs', address: 'acme.kb', storeNodeId: 'rrvector_1' });

/**
 * A client whose every tool call gets one answer.
 *
 * @param answer - The answer.
 * @returns The client and its recorded calls.
 */
function fakeClient(answer: unknown) {
	const calls: unknown[] = [];
	const client = { tool: async (call: unknown) => { calls.push(call); return answer; } } as unknown as ExplorerClient;
	return { client, calls };
}

describe('the session', () => {
	it('calls `stats` at the saved address with the saved node', async () => {
		const stats = { count: 5, document_count: 4, model: 'multi-qa-MiniLM-L6-cos-v1', vector_size: 384 };
		const { client, calls } = fakeClient({ success: true, ...stats });
		assert.deepEqual(await createVectorSession(client, ENDPOINT).stats(), stats);
		assert.deepEqual(calls, [{ address: 'acme.kb', nodeId: 'rrvector_1', tool: 'stats', input: {} }]);
	});

	it('throws the sentence of a node whose tools are off', async () => {
		const { client } = fakeClient({ success: false, error: 'rrvector.stats is disabled for this node: tools are off' });
		await assert.rejects(createVectorSession(client, ENDPOINT).stats(), /tools are off/);
	});
});
