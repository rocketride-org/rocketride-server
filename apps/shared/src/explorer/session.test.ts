// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer session — a failed call is retried only for an idempotent tool
 * with a revival hook.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { ExplorerClient, ExplorerEndpoint } from './types';
import { createExplorerSession } from './session';

const ENDPOINT: ExplorerEndpoint = { key: 'acme.p1:db_1', address: 'acme.p1', pipelineName: 'Pipeline A', nodeId: 'db_1', nodeName: 'Orders DB' };

/**
 * A client whose first tool call fails, and revival hooks that count.
 *
 * @returns The client, the addresses it was called on, and the revival count.
 */
function setup() {
	const addresses: string[] = [];
	let revivals = 0;
	const client = {
		tool: async ({ address }: { address: string }) => {
			addresses.push(address);
			if (addresses.length === 1) throw new Error('tool call failed');
			return { ok: true };
		},
	} as unknown as ExplorerClient;
	const hooks = {
		addressFor: () => `acme.ctl-${revivals + 1}`,
		reviveFor: () => async () => { revivals += 1; },
	};
	return { client, hooks, addresses, revivals: () => revivals };
}

describe('revival retry', () => {
	it('revives once and retries an idempotent tool on the new address', async () => {
		const t = setup();
		const session = createExplorerSession(t.client, ENDPOINT, { ...t.hooks, idempotentTools: ['get_schema'] });
		assert.deepEqual(await session.invoke('get_schema', {}), { ok: true });
		assert.deepEqual(t.addresses, ['acme.ctl-1', 'acme.ctl-2']);
		assert.equal(t.revivals(), 1);
	});

	it('does not retry a tool that is not idempotent', async () => {
		const t = setup();
		const session = createExplorerSession(t.client, ENDPOINT, { ...t.hooks, idempotentTools: ['get_schema'] });
		await assert.rejects(session.invoke('execute', { sql: 'INSERT' }), /tool call failed/);
		assert.equal(t.revivals(), 0);
	});

	it('does not retry without a revival hook', async () => {
		const t = setup();
		const session = createExplorerSession(t.client, ENDPOINT, { idempotentTools: ['get_schema'] });
		await assert.rejects(session.invoke('get_schema', {}), /tool call failed/);
		assert.deepEqual(t.addresses, ['acme.p1']);
	});
});
