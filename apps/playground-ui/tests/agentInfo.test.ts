// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The header's developer line (core/agentInfo.ts factsLine), over the fields the
 * contract read (`interfaces()`) answers with: a sent run is on `me` with no
 * version; a run on the team, org or public rung is always a publication's,
 * whose live control may answer with no version.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { factsLine } from '../src/core/agentInfo';
import type { AgentInfo } from '../src/core/model';

/** An agent of acme's as the contract read answers it. */
const agent = (answer: Pick<AgentInfo, 'rung' | 'version'> & { teamId?: string }): Pick<AgentInfo, 'pipe' | 'listing' | 'rung' | 'version' | 'teamId'> => ({ pipe: 'acme.support', listing: { name: 'Support', publisher: 'acme' }, ...answer });

test("factsLine: the person's own sent run shows no rung", () => {
	assert.equal(factsLine(agent({ rung: 'me', version: null })), 'acme · your Play run');
});

test('factsLine: a live control of a team, org or public publication names where it answered, with or without its version', () => {
	assert.equal(factsLine(agent({ rung: 'team', version: null, teamId: 'tm-7' })), 'acme · team tm-7', 'a live team control answers with no version');
	assert.equal(factsLine(agent({ rung: 'team', version: 3, teamId: 'tm-7' })), 'acme · v3 · team tm-7', 'and with its version');
	assert.equal(factsLine(agent({ rung: 'org', version: null })), 'acme · org');
	assert.equal(factsLine(agent({ rung: 'public', version: 2 })), 'acme · v2 · public');
});

test('factsLine: a publication to the person themselves names its version and rung', () => {
	assert.equal(factsLine(agent({ rung: 'me', version: 4 })), 'acme · v4 · me');
});
