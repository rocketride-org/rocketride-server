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
import type { IOpenToolNote } from './openTool';
import { afterPress, isRunEnded, isRunLive, pressOnce, startToolButton, wantOpen, wantedOpenStep } from './openWhenReady';
import type { IPressGate, IRunStatus, IStartToolButton, IStartToolInput } from './openWhenReady';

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

test('only a stopped request source on a host that can start it gets the button', () => {
	const stoppedRequestSource: IStartToolInput = { isSource: true, sourceKind: 'request', live: false, canStart: true };
	const cases: Array<[string, Partial<IStartToolInput>]> = [
		// Scan and listener sources, and a source that declares no kind
		...['scan', 'listener', undefined, null, '', 'remote'].map((sourceKind): [string, Partial<IStartToolInput>] => [`sourceKind ${String(sourceKind)}`, { sourceKind }]),
		// A node that is not a source, even when its service says request (the Pipeline Tool)
		['not a source', { isSource: false }],
		// A source entered by tool calls (the Tools endpoint)
		['hosts tools', { hostsTools: true }],
		// A live node: its button comes from its own note
		['live', { live: true }],
		// A host that cannot start and open
		['cannot start', { canStart: false }],
	];
	for (const [name, change] of cases) {
		assert.equal(startToolButton({ ...stoppedRequestSource, ...change }), null, name);
	}
});

// ==== The press ==============================================================

/** A host's run request that answers when the test says. */
function heldRun() {
	// step: each press counts as one request sent and keeps its answer for the test to give
	let answer: (started: boolean) => void = () => undefined;
	let sent = 0;
	const press = () => {
		sent += 1;
		return new Promise<boolean>((resolve) => (answer = resolve));
	};
	return { press, answer: (started: boolean) => answer(started), sent: () => sent };
}

test('a second press before the first run request answers sends nothing; the button is busy until it answers', async () => {
	const gate: IPressGate = { out: false };
	const busy: boolean[] = [];
	const run = heldRun();
	const first = pressOnce(gate, run.press, (b) => busy.push(b));
	assert.ok(first);
	// Pressed again (twice) while the first request is out: refused, nothing sent
	assert.equal(pressOnce(gate, run.press, (b) => busy.push(b)), null);
	assert.equal(pressOnce(gate, run.press, (b) => busy.push(b)), null);
	assert.equal(run.sent(), 1);
	assert.deepEqual(busy, [true]);
	// The host answers: the answer comes through, the button is free, and the next press goes out
	run.answer(true);
	assert.equal(await first, true);
	assert.deepEqual(busy, [true, false]);
	const second = pressOnce(gate, run.press, (b) => busy.push(b));
	assert.ok(second);
	assert.equal(run.sent(), 2);
	run.answer(false);
	assert.equal(await second, false);
});

test('a request that fails, throws, or answers at once still frees the button', async () => {
	const gate: IPressGate = { out: false };
	const busy: boolean[] = [];
	// A refused request (the host rejects): the gate opens, the failure is passed on
	const failed = pressOnce(gate, () => Promise.reject(new Error('refused')), (b) => busy.push(b));
	await assert.rejects(failed!, /refused/);
	assert.equal(gate.out, false);
	// A press that throws before it sends: the same
	const thrown = pressOnce(
		gate,
		() => {
			throw new Error('no project');
		},
		(b) => busy.push(b)
	);
	await assert.rejects(thrown!, /no project/);
	assert.equal(gate.out, false);
	// A host whose run answers nothing (void): free again once that settles
	const quiet = pressOnce(gate, () => undefined, (b) => busy.push(b));
	assert.equal(await quiet, undefined);
	assert.equal(gate.out, false);
	assert.deepEqual(busy, [true, false, true, false, true, false]);
});

// ==== The wanted open ========================================================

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

test('a note left on a status that is not live never opens: the open waits for the run', () => {
	const wanted = wantOpen(playgroundButton(), completed);
	assert.equal(wantedOpenStep(wanted, completed, [PLAYGROUND_NOTE]).kind, 'wait');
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
