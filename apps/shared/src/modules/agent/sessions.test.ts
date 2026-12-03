// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the group delete that keeps a group holding a session
 * (R139): the check and the delete are one read-modify-write of the catalog,
 * queued behind every earlier one, so a conversation committed while a host
 * decided the group was empty keeps it. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';

import { configureSessions, deleteAgentGroupIfEmpty, getAgentGroups, saveAgentGroup, saveSessionMeta } from './sessions';

// =============================================================================
// Fixtures
// =============================================================================

/** The store's files, by path: what the stand-in client reads and writes. */
const files = new Map<string, unknown>();

/** A client over {@link files}: a missing file fails as the store says it. */
(globalThis as { __shellTestClient?: unknown }).__shellTestClient = {
	fsReadJson: async (path: string) => {
		if (!files.has(path)) throw new Error(`File not found: ${path}`);
		return JSON.parse(JSON.stringify(files.get(path)));
	},
	fsWriteJson: async (path: string, value: unknown) => {
		files.set(path, JSON.parse(JSON.stringify(value)));
	},
	fsDelete: async (path: string) => {
		files.delete(path);
	},
};

configureSessions('rocketride.playground');

/** A group row. */
function group(id: string) {
	return { id, title: id, date: 1 };
}

// =============================================================================
// Tests
// =============================================================================

describe('deleteAgentGroupIfEmpty', () => {
	beforeEach(() => files.clear());

	it('removes a group no session is under', async () => {
		await saveAgentGroup(group('acme.desk'));

		assert.equal(await deleteAgentGroupIfEmpty('acme.desk'), true);
		assert.deepEqual((await getAgentGroups()).map((g) => g.id), []);
	});

	it('keeps a group a session is under, and the session', async () => {
		await saveAgentGroup(group('acme.desk'));
		await saveSessionMeta({ sessionId: 's1', date: 2, title: 'kept', group: 'acme.desk' });

		assert.equal(await deleteAgentGroupIfEmpty('acme.desk'), false);
		assert.deepEqual((await getAgentGroups()).map((g) => g.id), ['acme.desk']);
	});

	it('keeps a group whose session committed after the caller looked, queued ahead of the delete', async () => {
		// A host saw the group empty; a conversation's row commits before its delete runs
		await saveAgentGroup(group('acme.desk'));
		const committed = saveSessionMeta({ sessionId: 's2', date: 3, title: 'late', group: 'acme.desk' });
		const removed = deleteAgentGroupIfEmpty('acme.desk');

		await committed;
		assert.equal(await removed, false);
		assert.deepEqual((await getAgentGroups()).map((g) => g.id), ['acme.desk']);
	});

	it('leaves another group alone', async () => {
		await saveAgentGroup(group('acme.desk'));
		await saveAgentGroup(group('acme.other'));

		await deleteAgentGroupIfEmpty('acme.desk');
		assert.deepEqual((await getAgentGroups()).map((g) => g.id), ['acme.other']);
	});
});
