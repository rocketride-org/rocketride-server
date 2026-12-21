// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The start screen's readiness: ready only when the model the turn will ask belongs to a provider
// that can answer now (else the card, on that provider); a read that could not check is never ready.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { modelAmong, type ModelChoice, type Provider } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';
import { readinessOf } from './readiness';

const listed = (id: string): Provider => ({ id, title: id, credentialType: id, models: { kind: 'listed', offers: [{ model: `m-${id}`, title: id }], default: `m-${id}` } });
const ANTHROPIC = listed('anthropic');
const OPENAI = listed('openai');

/** The turn's rule over `wanted` (AgentSession.readyModel). */
const turnOver =
	(...wanted: Array<ModelChoice | undefined>) =>
	(setup: ModelSetup): ModelChoice | undefined =>
		modelAmong(setup.reachable, wanted, (id) => setup.ready.some((p) => p.id === id));

const setupOf = (o: Partial<ModelSetup>): ModelSetup => ({ providers: [ANTHROPIC, OPENAI], reachable: [], ready: [], unchosen: new Map(), shared: new Map(), ...o });

test("ready only when the turn's model is a ready provider's: a last pick on a reachable provider no one chose shows the card on that provider", () => {
	const setup = setupOf({ reachable: [ANTHROPIC, OPENAI], ready: [ANTHROPIC] });
	const keyFields = new Map([['anthropic', 'k']]);
	assert.deepEqual(readinessOf({ setup, keyFields }, turnOver(undefined, undefined)), { kind: 'ready' });
	const card = readinessOf({ setup, keyFields }, turnOver(undefined, { provider: 'openai', model: 'm-openai' }));
	assert.equal(card.kind === 'connect' && card.provider, 'openai');
});

test('a read that could not check is never ready: failed, or key fields that could not be read', () => {
	const none = setupOf({});
	assert.deepEqual(readinessOf('failed', turnOver()), { kind: 'failed' });
	assert.deepEqual(readinessOf({ setup: none, keyFields: null }, turnOver()), { kind: 'failed' });
	assert.equal(readinessOf({ setup: none, keyFields: new Map() }, turnOver()).kind, 'connect');
});
