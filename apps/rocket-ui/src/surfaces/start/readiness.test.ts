// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The start screen's readiness: ready only when the model the turn will ask belongs to a provider
// that can answer now (else the card, on that provider); a read that could not check is never ready;
// and the reads a return to the window asks for come once, with only the newest answer landing.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { modelAmong, type ModelChoice, type Provider } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';
import { ReadGate, readinessOf, showsPicker } from './readiness';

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
	assert.equal(card.kind, 'connect');
	assert.equal(card.kind === 'connect' && card.provider, 'openai', 'the card starts on the provider the turn would ask');
});

test('a read that could not check is never ready: failed, or key fields that could not be read; key fields not read while ready read again', () => {
	assert.deepEqual(readinessOf('failed', turnOver()), { kind: 'failed' });
	assert.deepEqual(readinessOf('reading', turnOver()), { kind: 'reading' });
	const none = setupOf({});
	assert.deepEqual(readinessOf({ setup: none, keyFields: null }, turnOver()), { kind: 'failed' });
	assert.deepEqual(readinessOf({ setup: none, keyFields: undefined }, turnOver()), { kind: 'reading' });
	const card = readinessOf({ setup: none, keyFields: new Map() }, turnOver());
	assert.equal(card.kind, 'connect');
	assert.equal(card.kind === 'connect' && card.provider, undefined, 'nothing reachable: no provider to start on');
});

test('a return to the window reads once: an event read is skipped while one runs and just after it, a forced one always starts', () => {
	let now = 0;
	const gate = new ReadGate(() => now, 1000);
	const first = gate.begin(true);
	assert.notEqual(first, null);
	assert.equal(gate.begin(false), null, 'focus while the mount read runs');
	assert.equal(first !== null && gate.end(first), true);
	now = 500;
	assert.equal(gate.begin(false), null, 'visibilitychange just after');
	now = 1600;
	const later = gate.begin(false);
	assert.notEqual(later, null, 'a later return reads again');
	const forced = gate.begin(true);
	assert.equal(later !== null && gate.end(later), false, 'a forced read supersedes it, so its answer is dropped');
	assert.equal(forced !== null && gate.end(forced), true);
});

test('a read in flight when the connection goes away never lands', () => {
	const gate = new ReadGate(() => 0, 0);
	const id = gate.begin(true);
	gate.drop();
	assert.equal(id !== null && gate.end(id), false);
	const next = gate.begin(false);
	assert.notEqual(next, null, 'nothing runs after a drop');
});

test('the picker shows only when ready; in connect the chip stands in for it', () => {
	const setup = setupOf({ reachable: [ANTHROPIC, OPENAI], ready: [ANTHROPIC] });
	const connect = readinessOf({ setup, keyFields: new Map() }, turnOver({ provider: 'openai', model: 'm-openai' }));
	assert.equal(connect.kind, 'connect');
	assert.equal(showsPicker(connect), false, 'the connect chip takes its slot');
	assert.equal(showsPicker(readinessOf({ setup, keyFields: new Map() }, turnOver({ provider: 'anthropic', model: 'm-anthropic' }))), true, 'ready');
	assert.equal(showsPicker({ kind: 'reading' }), false);
	assert.equal(showsPicker({ kind: 'failed' }), false);
});
