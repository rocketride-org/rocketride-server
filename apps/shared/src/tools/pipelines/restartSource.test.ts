// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the restart every host makes: the pipeline goes on
 * the live control only, nothing is sent when none runs, and a refused
 * restart reaches the caller. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { restartSource } from './restartSource';
import type { IRestartClient } from './restartSource';

// =============================================================================
// Fixtures
// =============================================================================

/** A client that records its calls; `token` is what getTaskToken answers. */
function fakeClient(token: string | undefined): IRestartClient & { restarts: unknown[] } {
	const restarts: unknown[] = [];
	return {
		restarts,
		getTaskToken: async () => token,
		restart: async (options) => {
			restarts.push(options);
		},
	};
}

// =============================================================================
// Tests
// =============================================================================

describe('restartSource', () => {
	it('puts the pipeline on the live control', async () => {
		const client = fakeClient('ctl-1');
		const pipeline = { schema: 2, project_id: 'p', components: [] };
		assert.equal(await restartSource(client, 'p', 'chat_1', pipeline), true);
		assert.deepEqual(client.restarts, [{ token: 'ctl-1', projectId: 'p', source: 'chat_1', pipeline }]);
	});

	it('restarts nothing when no control runs', async () => {
		const client = fakeClient(undefined);
		assert.equal(await restartSource(client, 'p', 'chat_1', {}), false);
		assert.deepEqual(client.restarts, []);
	});

	it('lets a refused restart reach the caller', async () => {
		const client: IRestartClient = { getTaskToken: async () => 'ctl-1', restart: async () => Promise.reject(new Error('refused')) };
		await assert.rejects(() => restartSource(client, 'p', 's', {}), /refused/);
	});
});
