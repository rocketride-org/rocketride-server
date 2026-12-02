// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer session — tool calls by address, and the revival retry.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { ExplorerClient, ExplorerEndpoint } from './types';
import { createExplorerSession } from './session';

// =============================================================================
// FAKES
// =============================================================================

/** One recorded `client.tool()` call. */
interface IToolCall {
	address: string;
	nodeId: string;
	tool: string;
	input: Record<string, unknown>;
}

/**
 * Build a fake client whose `tool()` answers through `behave`.
 *
 * @param behave - Answer (or throw) per recorded call and its index.
 * @returns The client and the calls it recorded.
 */
function fakeClient(behave: (call: IToolCall, index: number) => unknown): { client: ExplorerClient; calls: IToolCall[] } {
	const calls: IToolCall[] = [];
	const client = {
		tool: async ({ address, nodeId, tool, input }: IToolCall) => {
			const call = { address, nodeId, tool, input };
			calls.push(call);
			return behave(call, calls.length - 1);
		},
	} as unknown as ExplorerClient;
	return { client, calls };
}

/** Fail the first call, answer `result` afterwards. */
const failFirst = (result: unknown) => (_call: IToolCall, index: number): unknown => {
	if (index === 0) throw new Error('tool call failed');
	return result;
};

/** A pipeline-bound endpoint. */
const ENDPOINT: ExplorerEndpoint = {
	key: 'acme.p1:db_1',
	address: 'acme.p1',
	pipelineName: 'Pipeline A',
	nodeId: 'db_1',
	nodeName: 'Orders DB',
};

/**
 * Hooks for an endpoint whose control can be revived under a new address.
 *
 * @returns The hooks and a revival counter.
 */
function revivable(): { addressFor: (key: string) => string | undefined; reviveFor: (key: string) => (() => Promise<void>) | undefined; revivals: () => number } {
	let address = 'acme.ctl-1';
	let revivals = 0;
	return {
		addressFor: (key) => (key === ENDPOINT.key ? address : undefined),
		reviveFor: (key) => (key === ENDPOINT.key ? async () => { revivals += 1; address = `acme.ctl-${revivals + 1}`; } : undefined),
		revivals: () => revivals,
	};
}

// =============================================================================
// ADDRESSING
// =============================================================================

describe('tool calls by address', () => {
	it('makes every call on the endpoint address and node', async () => {
		const fake = fakeClient(() => ({ ok: true }));
		const session = createExplorerSession(fake.client, ENDPOINT);
		await session.invoke('get_schema', { table: 'orders' });
		assert.deepEqual(fake.calls, [{ address: 'acme.p1', nodeId: 'db_1', tool: 'get_schema', input: { table: 'orders' } }]);
		assert.equal(session.endpoint, ENDPOINT);
	});

	it('reads the current address before every call', async () => {
		const fake = fakeClient(failFirst({ ok: true }));
		const hooks = revivable();
		const session = createExplorerSession(fake.client, ENDPOINT, { ...hooks, idempotentTools: ['dialect'] });
		await session.invoke('dialect', {});
		assert.deepEqual(fake.calls.map((c) => c.address), ['acme.ctl-1', 'acme.ctl-2']);
	});
});

// =============================================================================
// RETRY POLICY
// =============================================================================

describe('retry policy', () => {
	it('never retries without a revival', async () => {
		const fake = fakeClient(failFirst({ ok: true }));
		const session = createExplorerSession(fake.client, ENDPOINT, { idempotentTools: ['dialect'] });
		await assert.rejects(session.invoke('dialect', {}), /tool call failed/);
		assert.equal(fake.calls.length, 1);
	});

	it('does not re-send a call that is not idempotent, even with a revival at hand', async () => {
		const fake = fakeClient(failFirst({ ok: true }));
		const hooks = revivable();
		const session = createExplorerSession(fake.client, ENDPOINT, hooks);
		await assert.rejects(session.invoke('execute', { sql: 'INSERT' }), /tool call failed/);
		assert.equal(fake.calls.length, 1);
		assert.equal(hooks.revivals(), 0);
	});

	it('revives once and retries a tool listed as idempotent', async () => {
		const fake = fakeClient(failFirst({ tables: {} }));
		const hooks = revivable();
		const session = createExplorerSession(fake.client, ENDPOINT, { ...hooks, idempotentTools: ['get_schema'] });
		assert.deepEqual(await session.invoke('get_schema', {}), { tables: {} });
		assert.equal(hooks.revivals(), 1);
	});

	it('lets one call opt in or out of the retry', async () => {
		const optIn = fakeClient(failFirst({ rows: [] }));
		const inHooks = revivable();
		await createExplorerSession(optIn.client, ENDPOINT, inHooks).invoke('execute', { sql: 'SELECT 1' }, { idempotent: true });
		assert.equal(inHooks.revivals(), 1);

		const optOut = fakeClient(failFirst({ tables: {} }));
		const outHooks = revivable();
		const session = createExplorerSession(optOut.client, ENDPOINT, { ...outHooks, idempotentTools: ['get_schema'] });
		await assert.rejects(session.invoke('get_schema', {}, { idempotent: false }), /tool call failed/);
		assert.equal(outHooks.revivals(), 0);
	});

	it('surfaces the second failure after a revival', async () => {
		const fake = fakeClient(() => { throw new Error('still down'); });
		const hooks = revivable();
		const session = createExplorerSession(fake.client, ENDPOINT, { ...hooks, idempotentTools: ['dialect'] });
		await assert.rejects(session.invoke('dialect', {}), /still down/);
		assert.equal(fake.calls.length, 2);
		assert.equal(hooks.revivals(), 1);
	});
});
