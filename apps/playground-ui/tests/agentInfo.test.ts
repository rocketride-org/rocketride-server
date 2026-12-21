// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Where an agent answered from, as the header's developer line says it
 * (core/agentInfo.ts): a team by the name the server gives this reader.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { factsLine, loadAgent } from '../src/core/agentInfo';

/** The header's line for one interfaces answer, read through a client that knows no listing. */
async function lineFor(answer: Record<string, unknown>): Promise<string> {
	const client = {
		interfaces: async () => ({ address: 'acme.docBrain', version: 1, interfaces: {}, sources: {}, ...answer }),
		call: async () => ({ apps: [] }),
	};
	return factsLine(await loadAgent(client as unknown as Parameters<typeof loadAgent>[0], 'acme.docBrain'));
}

test('a team is named by its handle, not by its id', async () => {
	assert.equal(await lineFor({ rung: 'team', teamId: '=team/4f1c', handle: '@Development' }), 'acme · v1 · @Development');
});

test('a server that sends no handle: the team id as it came', async () => {
	assert.equal(await lineFor({ rung: 'team', teamId: '4f1c' }), 'acme · v1 · 4f1c');
});

test('the other places read as before', async () => {
	assert.equal(await lineFor({ rung: 'public' }), 'acme · v1 · public');
	assert.equal(await lineFor({ rung: 'spec', version: null }), 'acme · your Play run');
});
