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
import { loadSavedConnections, resetSavedConnections, upsertSavedConnection } from '../src/connect';
import type { SavedVectorConnection } from '../src/connect';

const PATH = '.workspace/rocketride.vector.json';
const DOCS: SavedVectorConnection = { id: 'v1', name: 'Docs', address: 'acme.kb', storeNodeId: 'rrvector_1' };
const FAQ: SavedVectorConnection = { ...DOCS, id: 'v2', name: 'FAQ' };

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
		assert.notEqual(reloaded.loadSavedConnections, loadSavedConnections);
		await reloaded.loadSavedConnections(workspaceClient(files));
		// A write stores the whole list, so it shows what was loaded.
		await reloaded.upsertSavedConnection(FAQ);
		assert.deepEqual(files.get(PATH), [DOCS, FAQ]);
	});

	it('a failed write reaches the caller', async () => {
		const files = new Map<string, unknown>();
		await loadSavedConnections(workspaceClient(files, new Error('disk full')));
		await assert.rejects(upsertSavedConnection(DOCS), /disk full/);
		assert.equal(files.size, 0);
	});

	it('a stored record missing any field is dropped', async () => {
		const { id, name, address, storeNodeId } = DOCS;
		const files = new Map<string, unknown>([[PATH, [{ name, address, storeNodeId }, { id, address, storeNodeId }, { id, name, storeNodeId }, { id, name, address }, { ...DOCS, name: '' }, null, DOCS]]]);
		await loadSavedConnections(workspaceClient(files));
		await upsertSavedConnection(FAQ);
		assert.deepEqual(files.get(PATH), [DOCS, FAQ]);
	});
});
