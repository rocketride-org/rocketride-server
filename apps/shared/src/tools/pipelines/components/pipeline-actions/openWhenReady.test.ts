// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

// =============================================================================
// OPEN WHEN READY — the stopped node's button and the wanted open, pure (W1)
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { TASK_STATE } from '../../types';
import { actionButtons } from './openTool';
import type { IOpenToolNote } from './openTool';
import { afterPress, isRunEnded, isRunLive, REQUEST_SOURCE_APP, startActionButton, startToolButton, wantOpen, wantedOpenMessage, wantedOpenStep } from './openWhenReady';
import type { IRunStatus, IStartToolButton } from './openWhenReady';

// ==== Fixtures ===============================================================

const starting: IRunStatus = { state: TASK_STATE.STARTING, completed: false };
const initializing: IRunStatus = { state: TASK_STATE.INITIALIZING, completed: false };
const running: IRunStatus = { state: TASK_STATE.RUNNING, completed: false };
const stopping: IRunStatus = { state: TASK_STATE.STOPPING, completed: false };
const completed: IRunStatus = { state: TASK_STATE.COMPLETED, completed: true };
const cancelled: IRunStatus = { state: TASK_STATE.CANCELLED, completed: false };
const none: IRunStatus = { state: TASK_STATE.NONE, completed: false };

const PLAYGROUND_NOTE: IOpenToolNote = { appId: 'rocketride.playground', nodeId: 'webhook_1', address: 'acme.claimsDesk.webhook_1', label: 'Open in Playground' };
const SQL_NOTE: IOpenToolNote = { appId: 'rocketride.sql', nodeId: 'webhook_1', address: 'acme.claimsDesk.webhook_1', label: 'Explore' };

/** The button a stopped request source shows, with the host able to start it. */
function playgroundButton(): IStartToolButton {
	const button = startToolButton({ isSource: true, sourceKind: 'request', live: false, canStart: true });
	assert.ok(button);
	return button;
}

// ==== Run phase ==============================================================

test('a run is live while it starts, initializes or runs, and not once it is completed', () => {
	assert.equal(isRunLive(starting), true);
	assert.equal(isRunLive(initializing), true);
	assert.equal(isRunLive(running), true);
	assert.equal(isRunLive(stopping), false);
	assert.equal(isRunLive(completed), false);
	assert.equal(isRunLive(cancelled), false);
	assert.equal(isRunLive(none), false);
	assert.equal(isRunLive(undefined), false);
	// The completed flag ends a run whatever its state still says
	assert.equal(isRunLive({ state: TASK_STATE.RUNNING, completed: true }), false);
});

test('a run has ended when it completed, was cancelled, or carries the completed flag', () => {
	assert.equal(isRunEnded(completed), true);
	assert.equal(isRunEnded(cancelled), true);
	assert.equal(isRunEnded({ state: TASK_STATE.RUNNING, completed: true }), true);
	assert.equal(isRunEnded(running), false);
	assert.equal(isRunEnded(stopping), false);
	assert.equal(isRunEnded(none), false);
	assert.equal(isRunEnded(undefined), false);
});

// ==== Which button a node shows ==============================================

test('a stopped request source shows the Playground button, in the Playground word', () => {
	const button = playgroundButton();
	assert.equal(button.appId, REQUEST_SOURCE_APP);
	assert.equal(button.appId, 'rocketride.playground');
	assert.equal(button.label, 'Open in Playground');
	assert.equal(button.waitText, 'The Playground opens when it is ready');
});

test('scan and listener sources, and a source that declares no kind, never get it', () => {
	for (const sourceKind of ['scan', 'listener', undefined, null, '', 'remote']) {
		assert.equal(startToolButton({ isSource: true, sourceKind, live: false, canStart: true }), null, String(sourceKind));
	}
});

test('a node that is not a source has none, even when its service says request (the Pipeline Tool)', () => {
	assert.equal(startToolButton({ isSource: false, sourceKind: 'request', live: false, canStart: true }), null);
});

test('a source entered by tool calls (the Tools endpoint) has no button yet', () => {
	assert.equal(startToolButton({ isSource: true, sourceKind: 'request', hostsTools: true, live: false, canStart: true }), null);
});

test('a live node has none here: its button comes from its own note', () => {
	assert.equal(startToolButton({ isSource: true, sourceKind: 'request', live: true, canStart: true }), null);
});

test('a host that cannot start and open shows none', () => {
	assert.equal(startToolButton({ isSource: true, sourceKind: 'request', live: false, canStart: false }), null);
});

test('the strip draws the start button alone, as a primary press, disabled with the strip', () => {
	const button = playgroundButton();
	assert.deepEqual(startActionButton(button, false), { key: 'start/rocketride.playground', kind: 'start', label: 'Open in Playground', disabled: false });
	assert.equal(startActionButton(button, true).disabled, true);
	// Its key never collides with a note's button for the same app
	const noteKeys = actionButtons([PLAYGROUND_NOTE], true, false).map((b) => b.key);
	assert.ok(!noteKeys.includes(startActionButton(button, false).key));
});

// ==== The wanted open ========================================================

test('pressing on a node that never ran records the wanted app, waiting, nothing seen yet', () => {
	const wanted = wantOpen(playgroundButton(), undefined);
	assert.deepEqual(wanted, { appId: 'rocketride.playground', waitText: 'The Playground opens when it is ready', baseline: undefined, started: false });
	// No status yet: keep waiting, the same record
	const step = wantedOpenStep(wanted, undefined, []);
	assert.equal(step.kind, 'wait');
	assert.equal(step.kind === 'wait' && step.wanted, wanted);
});

test('a press that started no run drops its own record at once, so no later run opens the front end', () => {
	const pressed = wantOpen(playgroundButton(), completed);
	assert.equal(afterPress(pressed, pressed, false), null);
	// It started one, or the host cannot tell: the status decides, as before
	assert.equal(afterPress(pressed, pressed, true), pressed);
	assert.equal(afterPress(pressed, pressed, undefined), pressed);
	// A newer press's record is never dropped by an older press's answer
	const newer = wantOpen(playgroundButton(), completed);
	assert.equal(afterPress(newer, pressed, false), newer);
	assert.equal(afterPress(null, pressed, false), null);
});

test('the run starting marks the record seen; the note arriving opens it', () => {
	let wanted = wantOpen(playgroundButton(), undefined);
	const first = wantedOpenStep(wanted, starting, []);
	assert.equal(first.kind, 'wait');
	if (first.kind !== 'wait') return;
	assert.equal(first.wanted.started, true);
	wanted = first.wanted;
	// Already seen: the same record comes back, so the caller sets nothing
	const second = wantedOpenStep(wanted, initializing, []);
	assert.equal(second.kind === 'wait' && second.wanted, wanted);
	// The note: open the Playground at the note's address and node
	assert.deepEqual(wantedOpenStep(wanted, running, [SQL_NOTE, PLAYGROUND_NOTE]), { kind: 'open', tool: PLAYGROUND_NOTE });
});

test('the note opens it even when it arrives with the first live status', () => {
	assert.deepEqual(wantedOpenStep(wantOpen(playgroundButton(), undefined), running, [PLAYGROUND_NOTE]), { kind: 'open', tool: PLAYGROUND_NOTE });
});

test("another front end's note is not the wanted one: keep waiting", () => {
	const step = wantedOpenStep(wantOpen(playgroundButton(), undefined), running, [SQL_NOTE]);
	assert.equal(step.kind, 'wait');
});

test('a note left on a status that is not live never opens: the open waits for the run', () => {
	const wanted = wantOpen(playgroundButton(), completed);
	assert.equal(wantedOpenStep(wanted, completed, [PLAYGROUND_NOTE]).kind, 'wait');
});

test("the previous run's end is not this run's: a record pressed on it waits", () => {
	// Pressed on a node that last completed: the same status object is still there
	const wanted = wantOpen(playgroundButton(), completed);
	assert.equal(wantedOpenStep(wanted, completed, []).kind, 'wait');
});

test('a start that fails drops the record and opens nothing', () => {
	// Seen live, then failed: completed with errors
	let wanted = wantOpen(playgroundButton(), completed);
	const seen = wantedOpenStep(wanted, starting, []);
	assert.equal(seen.kind, 'wait');
	if (seen.kind !== 'wait') return;
	wanted = seen.wanted;
	assert.deepEqual(wantedOpenStep(wanted, { state: TASK_STATE.COMPLETED, completed: true }, []), { kind: 'drop' });
	// Never seen live: the failure is a status other than the one pressed on
	const fresh = wantOpen(playgroundButton(), completed);
	assert.deepEqual(wantedOpenStep(fresh, { state: TASK_STATE.COMPLETED, completed: true }, []), { kind: 'drop' });
	assert.deepEqual(wantedOpenStep(wantOpen(playgroundButton(), undefined), completed, []), { kind: 'drop' });
});

test('stopping the run drops the record', () => {
	let wanted = wantOpen(playgroundButton(), undefined);
	const seen = wantedOpenStep(wanted, running, []);
	if (seen.kind !== 'wait') assert.fail('expected wait');
	wanted = seen.wanted;
	assert.deepEqual(wantedOpenStep(wanted, stopping, []), { kind: 'drop' });
	assert.deepEqual(wantedOpenStep(wanted, cancelled, []), { kind: 'drop' });
});

// ==== The footer message =====================================================

test('the footer reads the wait message only while the wanted run is live', () => {
	const wanted = wantOpen(playgroundButton(), undefined);
	assert.equal(wantedOpenMessage(wanted, true), 'The Playground opens when it is ready');
	// Before the run starts the footer shows the node as it is
	assert.equal(wantedOpenMessage(wanted, false), null);
	// Nothing wanted: the run's own status line
	assert.equal(wantedOpenMessage(null, true), null);
});
