// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * The run control of a source node's menu: Stop while the run is live, Run
 * when nothing else in the menu starts the source, nothing without a server.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { runControlOf } from './runControlState';
import type { IRunControlFacts } from './runControlState';

const idle: IRunControlFacts = { connected: true, running: false, stopping: false, pending: false, hasStartButton: false };

test('an idle source offers Run', () => {
	assert.deepEqual(runControlOf(idle), { label: 'Run', action: 'run', variant: 'primary', disabled: false });
});

test('a pressed Run reads Starting and takes no second press', () => {
	assert.deepEqual(runControlOf({ ...idle, pending: true }), { label: 'Starting…', action: null, variant: 'primary', disabled: true });
});

test('a live run offers Stop, with or without a start button in the menu', () => {
	const stop = { label: 'Stop', action: 'stop', variant: 'danger', disabled: false };
	assert.deepEqual(runControlOf({ ...idle, running: true }), stop);
	assert.deepEqual(runControlOf({ ...idle, running: true, hasStartButton: true }), stop);
	// A press still on its way does not hide the Stop of a run that has begun
	assert.deepEqual(runControlOf({ ...idle, running: true, pending: true }), stop);
});

test('a pressed Stop reads Stopping until the run ends', () => {
	assert.deepEqual(runControlOf({ ...idle, running: true, stopping: true }), { label: 'Stopping…', action: null, variant: 'danger', disabled: true });
});

test('a source with its own start button shows no Run beside it', () => {
	assert.equal(runControlOf({ ...idle, hasStartButton: true }), null);
	assert.equal(runControlOf({ ...idle, hasStartButton: true, pending: true }), null);
});

test('nothing is offered without a server', () => {
	assert.equal(runControlOf({ ...idle, connected: false }), null);
	assert.equal(runControlOf({ ...idle, connected: false, running: true }), null);
});
