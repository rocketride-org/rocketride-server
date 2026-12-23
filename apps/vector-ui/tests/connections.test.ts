// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Saved connections: the workspace file, its reload, and a write that fails.
 */

import { afterEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import type { RocketRideClient } from 'rocketride';
import { listSavedConnections, loadSavedConnections, resetSavedConnections, upsertSavedConnection } from '../src/connect';
import type { SavedVectorConnection } from '../src/connect';

const PATH = '.workspace/rocketride.vector.json';
const DOCS: SavedVectorConnection = { id: 'v1', name: 'Docs', address: 'acme.kb', storeNodeId: 'rrvector_1' };

/**
 * A client over one workspace, whose files outlive a load.
 *
 * @param files - The files by path.
 * @param fail - The write failure, when writes fail.
 * @returns The client.
 */
function workspaceClient(files: Map<string, unknown>, fail?: Error): RocketRideClient {
	return {
		fsMkdir: async () => undefined,
		fsReadJson: async (path: string) => {
			if (!files.has(path)) throw new Error(`StorageError: File not found: ${path}`);
			return structuredClone(files.get(path));
		},
		fsWriteJson: async (path: string, value: unknown) => {
			if (fail) throw fail;
			files.set(path, structuredClone(value));
		},
	} as unknown as RocketRideClient;
}

/**
 * The app's connect module evaluated again, as a page reload does: a store
 * that shares nothing with the first but the workspace file.
 *
 * @returns The fresh module.
 */
function reloadedConnect(): typeof import('../src/connect') {
	const load = createRequire(__filename);
	for (const file of Object.keys(load.cache)) {
		if (/[\\/]src[\\/]connect[\\/]/.test(file)) delete load.cache[file];
	}
	return load('../src/connect') as typeof import('../src/connect');
}

afterEach(() => resetSavedConnections());

describe('the saved connections', () => {
	it('a saved connection is read back after the store is created again on the same workspace file', async () => {
		const files = new Map<string, unknown>();
		await loadSavedConnections(workspaceClient(files));
		await upsertSavedConnection(DOCS);
		assert.deepEqual([...files], [[PATH, [DOCS]]]);

		const reloaded = reloadedConnect();
		assert.deepEqual(reloaded.listSavedConnections(), []);
		await reloaded.loadSavedConnections(workspaceClient(files));
		assert.deepEqual(reloaded.listSavedConnections(), [DOCS]);
	});

	it('a failed write reaches the caller', async () => {
		const files = new Map<string, unknown>();
		await loadSavedConnections(workspaceClient(files, new Error('disk full')));
		await assert.rejects(upsertSavedConnection(DOCS), /disk full/);
		assert.equal(files.size, 0);
	});

	it('a stored record without an address or a store node is dropped', async () => {
		const files = new Map<string, unknown>([[PATH, [{ id: 'x', name: 'No address', storeNodeId: 'rrvector_1' }, { id: 'y', name: 'No node', address: 'acme.kb' }, null, DOCS]]]);
		await loadSavedConnections(workspaceClient(files));
		assert.deepEqual(listSavedConnections(), [DOCS]);
	});
});
