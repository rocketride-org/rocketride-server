// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// Unit tests: the counts and cells of the engine map model.
//
// Pins what one engine counts of a draining task's pipes, when an IGlobal
// set's pipe count is caller-wide rather than its own, how many distinct
// tasks a filtered Engines page matches, which cells a capped list draws
// while a filter is on, and when a list's filter box stays shown.
//
// Run by `./builder monitor-ui:test` from the repo root, which compiles the
// client SDK first. By hand, after `./builder client-typescript:build` (the
// shell loads the SDK's built entry, absent on a fresh checkout), from
// apps/shared (where tsx is installed):
//   node --require ./scripts/stub-css.cjs --import tsx --test ../monitor-ui/src/monitor/engineMap/model.test.ts
// The preload stubs the shell's stylesheets for the files whose module
// imports the shell barrel; this one's does not, and one command serves all.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { buildEngineMapView, cellsToDraw, countMatchingTasks, inFlightOf, pipesOnEngine, setSharesPipes, showsListFilter } from './model';
import type { EngineMapControl, EngineMapEngine, EngineMapGlobalSet, EngineMapOpenPipe, EngineMapState, ITaskView } from './model';

// =============================================================================
// FIXTURES
// =============================================================================

/** A running task with no pipes, on no engine, with the fields a test names replaced. */
function control(fields: Partial<EngineMapControl> & { controlId: string }): EngineMapControl {
	return {
		name: fields.controlId,
		address: 'dev.pipe.chat',
		projectId: null,
		source: null,
		runKind: 'dev',
		rung: 'me',
		trigger: '',
		userId: null,
		userName: null,
		callerId: null,
		callerName: null,
		teamId: null,
		orgId: null,
		orgName: null,
		ownerKind: 'user',
		ownerId: null,
		envTeam: null,
		state: 'running',
		status: null,
		failing: false,
		failingReason: null,
		startTime: 0,
		lastActivity: 0,
		ttl: 0,
		requestsInFlight: 0,
		engineId: null,
		globalKey: '',
		draining: [],
		stats: { total: 0, completed: 0, failed: 0, completedSize: 0, failedSize: 0, failedStreak: 0 },
		openPipes: [],
		...fields,
	};
}

/** A pipe on an engine, opened by a caller. */
function pipe(engineId: string, slot: number, openerId: string | null): EngineMapOpenPipe {
	return { engineId, slot, traceId: `t${slot}`, bytes: 0, openerId, openerName: null };
}

/** A running engine. */
function engine(id: string): EngineMapEngine {
	return { id, kind: 'shared', shape: ['rocketride.chat'], state: 'running', startTime: 0 };
}

/** A ready, current IGlobal set. */
function set(fields: Partial<EngineMapGlobalSet> & { id: string; engineId: string; controlId: string }): EngineMapGlobalSet {
	return { callerId: null, callerName: null, orgId: null, orgName: null, globalKey: 'k', state: 'ready', releasingSince: null, current: true, nodes: [], builtAt: 0, ...fields };
}

/** A map holding these rows. */
function state(controls: EngineMapControl[], engines: EngineMapEngine[], globalSets: EngineMapGlobalSet[] = []): EngineMapState {
	return {
		ready: true,
		seq: 0,
		controls: Object.fromEntries(controls.map((row) => [row.controlId, row])),
		engines: Object.fromEntries(engines.map((row) => [row.id, row])),
		globalSets: Object.fromEntries(globalSets.map((row) => [row.id, row])),
	};
}

/** A task as the view gives it. */
function taskView(row: EngineMapControl, sets: EngineMapGlobalSet[] = []): ITaskView {
	return { control: row, sets, cell: 'idle', attention: null };
}

/** A draining task: it points to engine `new`, and still has a pipe on engine `old`. */
const drainingTask = control({
	controlId: 'c1',
	engineId: 'new',
	draining: [{ engineId: 'old', globalKey: 'k0', since: 0 }],
	openPipes: [pipe('old', 1, 'u1'), pipe('new', 2, 'u1')],
});

// =============================================================================
// ONE ENGINE'S PIPES (5067570675)
// =============================================================================

test('pipesOnEngine: a draining task counts only the pipes on the engine asked about', () => {
	assert.equal(pipesOnEngine(drainingTask, 'new'), 1);
	assert.equal(pipesOnEngine(drainingTask, 'old'), 1);
	assert.equal(pipesOnEngine(drainingTask, 'elsewhere'), 0);
	// The same figure the engine's own "Open pipes" section shows
	const view = buildEngineMapView(state([drainingTask], [engine('old'), engine('new')]), 0);
	assert.equal(view.engineById.new.pipes.length, pipesOnEngine(drainingTask, 'new'));
});

// =============================================================================
// A SET'S PIPES (5067570671)
// =============================================================================

test('a task sent one-frame requests is busy: its requests in flight count where it holds no pipe', () => {
	// Three requests in flight and no pipe: what send() looks like to the server
	const sending = control({ controlId: 'sending', engineId: 'e1', requestsInFlight: 3 });
	// A pipe held open with nothing in flight, and one with a frame in flight: each is one
	const holding = control({ controlId: 'holding', engineId: 'e1', openPipes: [pipe('e1', 0, null)] });
	const writing = control({ controlId: 'writing', engineId: 'e2', requestsInFlight: 1, openPipes: [pipe('e2', 0, null)] });
	const quiet = control({ controlId: 'quiet', engineId: 'e2' });
	assert.deepEqual([sending, holding, writing, quiet].map(inFlightOf), [3, 1, 1, 0]);

	const state: EngineMapState = {
		ready: true,
		seq: 0,
		controls: { sending, holding, writing, quiet },
		engines: { e1: engine('e1'), e2: engine('e2') },
		globalSets: {},
	};
	const view = buildEngineMapView(state, 0);
	assert.deepEqual(view.tasks.map((task) => [task.control.controlId, task.cell]).sort(), [
		['holding', 'inflight'],
		['quiet', 'idle'],
		['sending', 'inflight'],
		['writing', 'inflight'],
	]);
	// "5 pipes open for 3 tasks on 2 engines"
	assert.deepEqual([view.inFlight, view.busyTasks, view.busyEngines], [5, 3, 2]);
	assert.deepEqual([view.engineById.e1.inFlight, view.engineById.e2.inFlight], [4, 1]);
	// The pipes that are recorded are still listed as they were
	assert.equal(view.pipes.length, 2);
	// The requests that hold no pipe are counted on the engine the task points to
	assert.deepEqual([pipesOnEngine(sending, 'e1'), pipesOnEngine(sending, 'e2')], [3, 0]);
});

test('setSharesPipes: an old releasing set and the new one of one caller on one engine share their pipes', () => {
	const old = set({ id: 's-old', engineId: 'e', controlId: 'c1', callerId: 'u1', state: 'releasing', releasingSince: 1, current: false, globalKey: 'k0' });
	const now = set({ id: 's-new', engineId: 'e', controlId: 'c1', callerId: 'u1' });
	const task = taskView(control({ controlId: 'c1', engineId: 'e', openPipes: [pipe('e', 1, 'u1')] }), [old, now]);
	assert.equal(setSharesPipes(task, old), true);
	assert.equal(setSharesPipes(task, now), true);
});

test('setSharesPipes: one set per caller per engine is exact; a set built for the task itself overlaps every caller', () => {
	const mine = set({ id: 's-u1', engineId: 'e', controlId: 'c1', callerId: 'u1' });
	const theirs = set({ id: 's-u2', engineId: 'e', controlId: 'c1', callerId: 'u2' });
	const elsewhere = set({ id: 's-u1-f', engineId: 'f', controlId: 'c1', callerId: 'u1' });
	const task = taskView(control({ controlId: 'c1' }), [mine, theirs, elsewhere]);
	assert.equal(setSharesPipes(task, mine), false);
	assert.equal(setSharesPipes(task, elsewhere), false);
	const own = set({ id: 's-own', engineId: 'e', controlId: 'c1', callerId: null });
	const withOwn = taskView(control({ controlId: 'c1' }), [mine, own]);
	assert.equal(setSharesPipes(withOwn, mine), true);
	assert.equal(setSharesPipes(withOwn, own), true);
});

// =============================================================================
// THE FILTERED SUMMARY (5067570685)
// =============================================================================

test('countMatchingTasks: a draining task on two engines counts once', () => {
	const view = buildEngineMapView(state([drainingTask], [engine('old'), engine('new')]), 0);
	// The model puts it on both engines: the reason the count must be distinct
	assert.equal(view.engineById.old.tasks.length, 1);
	assert.equal(view.engineById.new.tasks.length, 1);
	const lists = [...view.engines.map((found) => found.tasks), view.loose];
	assert.equal(
		countMatchingTasks(lists, () => true),
		1
	);
	assert.equal(
		countMatchingTasks(lists, () => false),
		0
	);
});

// =============================================================================
// CAPPED CELLS (5067570682)
// =============================================================================

test('cellsToDraw: while filtering, a match past the cap is drawn; each group keeps its order', () => {
	const tasks = Array.from({ length: 181 }, (_, index) => taskView(control({ controlId: `c${index + 1}` })));
	const only181 = (task: ITaskView): boolean => task.control.controlId === 'c181';
	const drawn = cellsToDraw(tasks, only181, true, 180);
	assert.equal(drawn.shown.length, 180);
	assert.equal(drawn.hidden, 1);
	assert.equal(drawn.shown[0].control.controlId, 'c181');
	assert.deepEqual(
		drawn.shown.slice(1, 4).map((task) => task.control.controlId),
		['c1', 'c2', 'c3']
	);
	// No filter: the view's order, cut at the cap
	const plain = cellsToDraw(tasks, only181, false, 180);
	assert.equal(plain.shown[0].control.controlId, 'c1');
	assert.equal(plain.shown[179].control.controlId, 'c180');
	assert.equal(plain.hidden, 1);
	// Under the cap nothing is hidden
	assert.equal(cellsToDraw(tasks.slice(0, 3), only181, true, 180).hidden, 0);
});

// =============================================================================
// A LIST'S FILTER BOX (5067570679)
// =============================================================================

test('showsListFilter: past the threshold, or while the box holds text', () => {
	assert.equal(showsListFilter(9, 8, ''), true);
	assert.equal(showsListFilter(8, 8, ''), false);
	// The group shrank to eight while a filter was applied: the box stays, so it can be cleared
	assert.equal(showsListFilter(8, 8, 'ann'), true);
	assert.equal(showsListFilter(0, 8, 'ann'), true);
});
