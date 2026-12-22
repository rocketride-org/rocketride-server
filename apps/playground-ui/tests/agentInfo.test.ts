// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The header's developer line (core/agentInfo.ts factsLine), over the fields the
 * contract read (`interfaces()`) answers with: a sent run is on `me` with no
 * version; a run on the team, org or public rung is always a publication's,
 * whose live control may answer with no version. A team is named by the name
 * the server gives this reader (its handle), not by its id.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { factsLine, loadAgent } from '../src/core/agentInfo';
import type { AgentInfo } from '../src/core/model';

/** An agent of acme's as the contract read answers it. */
const agent = (answer: Pick<AgentInfo, 'rung' | 'version' | 'team'>): Pick<AgentInfo, 'pipe' | 'listing' | 'rung' | 'version' | 'team'> => ({ pipe: 'acme.support', listing: { name: 'Support', publisher: 'acme' }, ...answer });

/** The header's line for one interfaces answer, read through a client that knows no listing. */
async function lineFor(answer: Record<string, unknown>): Promise<string> {
	const client = {
		interfaces: async () => ({ address: 'acme.docBrain', version: 1, interfaces: {}, sources: {}, ...answer }),
		call: async () => ({ apps: [] }),
	};
	return factsLine(await loadAgent(client as unknown as Parameters<typeof loadAgent>[0], 'acme.docBrain'));
}

test("factsLine: the person's own sent run shows no rung", () => {
	assert.equal(factsLine(agent({ rung: 'me', version: null })), 'acme · your Play run');
});

test('factsLine: a live control of a team, org or public publication names where it answered, with or without its version', () => {
	assert.equal(factsLine(agent({ rung: 'team', version: null, team: '@Development' })), 'acme · @Development', 'a live team control answers with no version');
	assert.equal(factsLine(agent({ rung: 'team', version: 3, team: '@Development' })), 'acme · v3 · @Development', 'and with its version');
	assert.equal(factsLine(agent({ rung: 'org', version: null })), 'acme · org');
	assert.equal(factsLine(agent({ rung: 'public', version: 2 })), 'acme · v2 · public');
});

test('factsLine: a publication to the person themselves names its version and rung', () => {
	assert.equal(factsLine(agent({ rung: 'me', version: 4 })), 'acme · v4 · me');
});

test('a team is named by its handle, not by its id', async () => {
	assert.equal(await lineFor({ rung: 'team', teamId: '=team/4f1c', handle: '@Development' }), 'acme · v1 · @Development');
});

test('a server that sends no handle: the team id as it came', async () => {
	assert.equal(await lineFor({ rung: 'team', teamId: '4f1c' }), 'acme · v1 · 4f1c');
});

test('the other places read as before', async () => {
	assert.equal(await lineFor({ rung: 'public' }), 'acme · v1 · public');
	assert.equal(await lineFor({ rung: 'me', version: null }), 'acme · your Play run');
});
