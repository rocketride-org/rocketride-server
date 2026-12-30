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
import { NO_STOP, runControlOf, stopAnswered, stopFacts, stopObserved, stopPressed } from './runControlState';
import type { IDrawnRun, IRunControlFacts } from './runControlState';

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

// -----------------------------------------------------------------------------
// The Stop: it belongs to the run it was pressed on
// -----------------------------------------------------------------------------

const PLAY: IDrawnRun = { controlId: '=control/play', live: true };
const PUBLISHED: IDrawnRun = { controlId: '=control/published', live: true };

test('a pressed Stop is out for the run it was pressed on, and over once the server answers it', () => {
	const pressed = stopPressed(NO_STOP, PLAY.controlId);
	assert.deepEqual(stopFacts(pressed, PLAY), { running: true, stopping: true });
	// Answered: the run is over, also while its last status still says live
	const answered = stopAnswered(pressed, PLAY.controlId, true);
	assert.deepEqual(stopFacts(answered, PLAY), { running: false, stopping: false });
});

test('a refused Stop gives the button back and the run goes on', () => {
	const refused = stopAnswered(stopPressed(NO_STOP, PLAY.controlId), PLAY.controlId, false);
	assert.deepEqual(stopFacts(refused, PLAY), { running: true, stopping: false });
});

test("the Play run's Stop never disables the published run the node draws next", () => {
	const pressed = stopPressed(NO_STOP, PLAY.controlId);
	// The Play run ended before its Stop answered, and the node draws the live published run
	assert.deepEqual(stopFacts(pressed, PUBLISHED), { running: true, stopping: false });
	const observed = stopObserved(pressed, PUBLISHED);
	// The Play run's answer, arriving now, says nothing of the published run
	assert.deepEqual(stopFacts(stopAnswered(observed, PLAY.controlId, true), PUBLISHED), { running: true, stopping: false });
});

test('a Stop still out is still out when the node draws its run again: no second press', () => {
	// Play, then the published run for a while, then the Play run again, its Stop not yet answered
	let state = stopPressed(NO_STOP, PLAY.controlId);
	state = stopObserved(state, PUBLISHED);
	state = stopObserved(state, PLAY);
	assert.deepEqual(stopFacts(state, PLAY), { running: true, stopping: true });
	// A source drawn as not live in between changes nothing either
	state = stopObserved(state, { controlId: null, live: false });
	assert.deepEqual(stopFacts(state, PLAY), { running: true, stopping: true });
	// Its own answer ends it
	assert.deepEqual(stopFacts(stopAnswered(state, PLAY.controlId, false), PLAY), { running: true, stopping: false });
});

test('every run the server answered a Stop of stays over, not only the last', () => {
	let state = stopAnswered(stopPressed(NO_STOP, PLAY.controlId), PLAY.controlId, true);
	state = stopAnswered(stopPressed(state, PUBLISHED.controlId), PUBLISHED.controlId, true);
	assert.deepEqual(stopFacts(state, PLAY), { running: false, stopping: false });
	assert.deepEqual(stopFacts(state, PUBLISHED), { running: false, stopping: false });
});

test('an answer for one run leaves a Stop pressed since on another out', () => {
	const second = stopPressed(stopObserved(stopPressed(NO_STOP, PLAY.controlId), PUBLISHED), PUBLISHED.controlId);
	assert.deepEqual(stopFacts(stopAnswered(second, PLAY.controlId, true), PUBLISHED), { running: true, stopping: true });
	assert.deepEqual(stopFacts(stopAnswered(second, PLAY.controlId, false), PUBLISHED), { running: true, stopping: true });
});

test('a stop by source waits for the status, and is over once the run is not live', () => {
	const unnamed: IDrawnRun = { controlId: null, live: true };
	const pressed = stopPressed(NO_STOP, null);
	// Its answer says nothing of the run: the wait goes on
	assert.deepEqual(stopFacts(stopAnswered(pressed, null, true), unnamed), { running: true, stopping: true });
	const ended = stopObserved(pressed, { controlId: null, live: false });
	// The next run of the source starts with its own button
	assert.deepEqual(stopFacts(ended, unnamed), { running: true, stopping: false });
	// A refusal gives the button back at once
	assert.deepEqual(stopFacts(stopAnswered(pressed, null, false), unnamed), { running: true, stopping: false });
});

test('observing the same run changes nothing', () => {
	const pressed = stopPressed(NO_STOP, PLAY.controlId);
	assert.equal(stopObserved(pressed, PLAY), pressed);
	assert.equal(stopObserved(NO_STOP, PLAY), NO_STOP);
});
