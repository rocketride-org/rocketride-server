// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

// =============================================================================
// Unit tests: the shared apaevt_task folds (dev sidebar + deploy run state).
//
// These are the ONE dev/deploy classification both hosts (rocket-ui and the
// VS Code webviews) delegate to — a regression here breaks both UIs at once.
// Pinned: deploy filtering on every foldTaskEvent path (top-level event AND
// each bulk-snapshot row), errors/warnings surviving the bulk rebuild, the
// end a restart sends for a control it moved, the begin a control that joined
// a running engine gets while already listed, and the team/project scoping of
// the two deploy-run folds.
//
// Run via `shared:test` (node --import tsx --test), matching the package
// convention.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { claimKnownTasks, foldTaskEvent, foldTaskStatus, foldDeployRunState, foldProjectDeployRuns, runMatchesEntry, seedTaskState, taskKeyOf } from './taskFold';
import type { TaskLifecycleEvent, TaskStatusEvent } from './taskFold';
import { TASK_STATE } from '../types';
import type { ActiveTaskState, UnknownTask } from './types';

// --- Fixtures ---------------------------------------------------------------

/** An active-task map with one tracked entry carrying indicators. */
function tracked(): Map<string, ActiveTaskState> {
	return new Map([['proj-1.src-1', { running: true, errors: ['boom'], warnings: ['careful'] }]]);
}

const NO_UNKNOWN: UnknownTask[] = [];

/** Host predicate: only proj-1.src-1 has a local pipeline file. */
const isKnown = (projectId: string, sourceId: string): boolean => projectId === 'proj-1' && sourceId === 'src-1';

// --- foldTaskEvent: dev-view classification ---------------------------------

test('foldTaskEvent: a deploy run never enters the dev lists', () => {
	const event: TaskLifecycleEvent = { action: 'begin', projectId: 'proj-1', source: 'src-1', runKind: 'deploy', teamId: 'team-1' };
	assert.equal(foldTaskEvent(event, new Map(), NO_UNKNOWN, isKnown), null);
});

test('foldTaskEvent: begin tracks the task and lists unknown pipelines', () => {
	const event: TaskLifecycleEvent = { action: 'begin', projectId: 'proj-2', source: 'src-9', name: 'Mystery' };
	const result = foldTaskEvent(event, new Map(), NO_UNKNOWN, isKnown);
	assert.ok(result);
	assert.deepEqual(result.activeTasks.get('proj-2.src-9'), { running: true, errors: [], warnings: [] });
	assert.equal(result.unknownTasks.length, 1);
	assert.equal(result.unknownTasks[0].displayName, 'Mystery');
});

test('foldTaskEvent: restart starts a NEW run — previous diagnostics reset', () => {
	// Pinned: a begin/restart resets stale diagnostics so a lingering chip
	// always describes the run the user is looking at (dots = liveness,
	// chips = the LAST run's diagnostics).
	const event: TaskLifecycleEvent = { action: 'restart', projectId: 'proj-1', source: 'src-1' };
	const result = foldTaskEvent(event, tracked(), NO_UNKNOWN, isKnown);
	assert.ok(result);
	assert.deepEqual(result.activeTasks.get('proj-1.src-1'), { running: true, errors: [], warnings: [] });
});

test('foldTaskEvent: the bulk running snapshot preserves indicators of still-running tasks', () => {
	const event: TaskLifecycleEvent = {
		action: 'running',
		tasks: [
			{ projectId: 'proj-1', source: 'src-1' },
			{ projectId: 'proj-2', source: 'src-2', runKind: 'deploy', teamId: 'team-1' },
		],
	};
	const result = foldTaskEvent(event, tracked(), NO_UNKNOWN, isKnown);
	assert.ok(result);
	// The snapshot confirms src-1 still runs — its indicators survive.
	assert.deepEqual(result.activeTasks.get('proj-1.src-1'), { running: true, errors: ['boom'], warnings: ['careful'] });
	// The per-ROW filter keeps the deploy run out of the rebuild.
	assert.equal(result.activeTasks.size, 1);
});

test('foldTaskEvent: the bulk running snapshot drops tasks the server no longer reports', () => {
	const event: TaskLifecycleEvent = { action: 'running', tasks: [] };
	const result = foldTaskEvent(event, tracked(), NO_UNKNOWN, isKnown);
	assert.ok(result);
	assert.equal(result.activeTasks.size, 0);
});

test('foldTaskEvent: end removes an UNKNOWN task and its unknown entry', () => {
	const unknown: UnknownTask[] = [{ projectId: 'proj-2', sourceId: 'src-9', displayName: 'Mystery', projectLabel: 'proj-2' }];
	const active = new Map([['proj-2.src-9', { running: true, errors: [], warnings: [] }]]);
	const event: TaskLifecycleEvent = { action: 'end', projectId: 'proj-2', source: 'src-9' };
	const result = foldTaskEvent(event, active, unknown, isKnown);
	assert.ok(result);
	assert.equal(result.activeTasks.size, 0);
	assert.equal(result.unknownTasks.length, 0);
});

test('foldTaskEvent: the bulk running snapshot retains completed entries it does not mention', () => {
	// Pinned: the snapshot enumerates what is RUNNING — it says nothing about
	// history, so a completed entry's last-run chips survive it.
	const active = new Map([['proj-1.src-1', { running: false, errors: ['boom'], warnings: [] }]]);
	const event: TaskLifecycleEvent = { action: 'running', tasks: [] };
	const result = foldTaskEvent(event, active, NO_UNKNOWN, isKnown);
	assert.ok(result);
	assert.deepEqual(result.activeTasks.get('proj-1.src-1'), { running: false, errors: ['boom'], warnings: [] });
});

test('foldTaskEvent: the bulk running snapshot resets a completed entry it reports running again', () => {
	// Pinned: completed -> running via snapshot is a NEW run — diagnostics
	// reset, same rule as begin/restart.
	const active = new Map([['proj-1.src-1', { running: false, errors: ['boom'], warnings: ['careful'] }]]);
	const event: TaskLifecycleEvent = { action: 'running', tasks: [{ projectId: 'proj-1', source: 'src-1' }] };
	const result = foldTaskEvent(event, active, NO_UNKNOWN, isKnown);
	assert.ok(result);
	assert.deepEqual(result.activeTasks.get('proj-1.src-1'), { running: true, errors: [], warnings: [] });
});

test('foldTaskEvent: end keeps a KNOWN task\'s last-run diagnostics until the next begin', () => {
	// Pinned: chips = the LAST run's diagnostics (dots = liveness). end flips
	// running off but retains errors/warnings; the next begin resets them.
	const active = new Map([['proj-1.src-1', { running: true, errors: ['boom'], warnings: ['careful'] }]]);
	const end: TaskLifecycleEvent = { action: 'end', projectId: 'proj-1', source: 'src-1' };
	const afterEnd = foldTaskEvent(end, active, NO_UNKNOWN, isKnown);
	assert.ok(afterEnd);
	assert.deepEqual(afterEnd.activeTasks.get('proj-1.src-1'), { running: false, errors: ['boom'], warnings: ['careful'] });

	const begin: TaskLifecycleEvent = { action: 'begin', projectId: 'proj-1', source: 'src-1' };
	const afterBegin = foldTaskEvent(begin, afterEnd.activeTasks, afterEnd.unknownTasks, isKnown);
	assert.ok(afterBegin);
	assert.deepEqual(afterBegin.activeTasks.get('proj-1.src-1'), { running: true, errors: [], warnings: [] });
});

test('foldTaskEvent: unrelated actions change nothing', () => {
	assert.equal(foldTaskEvent({ action: 'status_update' }, new Map(), NO_UNKNOWN, isKnown), null);
});

// --- foldTaskEvent: the end a restart sends for a control it moved ----------

/** The task-channel end the server sends when a restart moves a control off its engine. */
const MOVED_END: TaskLifecycleEvent = { action: 'end', name: 'Doc Brain', projectId: 'proj-1', source: 'src-1', reason: 'restart', runKind: 'dev' };

test('foldTaskEvent: a restart end takes a KNOWN pipeline off the running list, keeping its last-run chips', () => {
	// Pinned: no editor monitors the run, so this end is the only word the list gets
	const result = foldTaskEvent(MOVED_END, tracked(), NO_UNKNOWN, isKnown);
	assert.ok(result);
	assert.deepEqual(result.activeTasks.get('proj-1.src-1'), { running: false, errors: ['boom'], warnings: ['careful'] });
});

test('foldTaskEvent: a restart end drops an UNKNOWN pipeline and its row', () => {
	const active = new Map([['proj-9.src-9', { running: true, errors: [], warnings: [] }]]);
	const unknown: UnknownTask[] = [{ projectId: 'proj-9', sourceId: 'src-9', displayName: 'Other', projectLabel: 'proj-9' }];
	const result = foldTaskEvent({ ...MOVED_END, projectId: 'proj-9', source: 'src-9' }, active, unknown, isKnown);
	assert.ok(result);
	assert.equal(result.activeTasks.has('proj-9.src-9'), false);
	assert.deepEqual(result.unknownTasks, []);
});

test('foldTaskEvent: the begin of the moved control\'s next request lists it again as a new run', () => {
	const ended = foldTaskEvent(MOVED_END, tracked(), NO_UNKNOWN, isKnown);
	assert.ok(ended);
	const begun = foldTaskEvent({ action: 'begin', projectId: 'proj-1', source: 'src-1' }, ended.activeTasks, ended.unknownTasks, isKnown);
	assert.deepEqual(begun?.activeTasks.get('proj-1.src-1'), { running: true, errors: [], warnings: [] });
});

test('foldTaskEvent: the begin of a control that joined a running engine, already listed, keeps one entry and one row', () => {
	// Pinned: the server sends a control whose request joins a running engine
	// its own begin, and its live status may have listed it first: the begin
	// lands on the same entry (a new run, so its chips reset) and adds no row
	const known = foldTaskStatus({ project_id: 'proj-1', source: 'src-1', completed: false, state: TASK_STATE.RUNNING }, new Map(), NO_UNKNOWN, isKnown);
	assert.ok(known);
	const knownBegun = foldTaskEvent({ action: 'begin', projectId: 'proj-1', source: 'src-1' }, known.activeTasks, known.unknownTasks, isKnown);
	assert.ok(knownBegun);
	assert.equal(knownBegun.activeTasks.size, 1);
	assert.deepEqual(knownBegun.activeTasks.get('proj-1.src-1'), { running: true, errors: [], warnings: [] });
	assert.deepEqual(knownBegun.unknownTasks, []);

	// The same for a pipeline with no local file: one entry, and the row it already had
	const unknown = foldTaskStatus({ project_id: 'proj-9', source: 'src-9', name: 'Other', completed: false, state: TASK_STATE.RUNNING }, new Map(), NO_UNKNOWN, isKnown);
	assert.ok(unknown);
	const unknownBegun = foldTaskEvent({ action: 'begin', projectId: 'proj-9', source: 'src-9', name: 'Other' }, unknown.activeTasks, unknown.unknownTasks, isKnown);
	assert.ok(unknownBegun);
	assert.equal(unknownBegun.activeTasks.size, 1);
	assert.equal(unknownBegun.activeTasks.get('proj-9.src-9')?.running, true);
	assert.deepEqual(unknownBegun.unknownTasks, [{ projectId: 'proj-9', sourceId: 'src-9', displayName: 'Other', projectLabel: 'proj-9' }]);
});

test('foldTaskEvent: the moved status and the restart end fold to the same entry, in either order', () => {
	// A current server sends both when an editor monitors the run: the status, then the end
	const moved: TaskStatusEvent = { project_id: 'proj-1', source: 'src-1', completed: true, state: TASK_STATE.CANCELLED, errors: [], warnings: [] };
	const statusFirst = foldTaskStatus(moved, tracked(), NO_UNKNOWN, isKnown);
	assert.ok(statusFirst);
	const thenEnd = foldTaskEvent(MOVED_END, statusFirst.activeTasks, statusFirst.unknownTasks, isKnown);
	const endFirst = foldTaskEvent(MOVED_END, tracked(), NO_UNKNOWN, isKnown);
	assert.ok(endFirst);
	const thenStatus = foldTaskStatus(moved, endFirst.activeTasks, endFirst.unknownTasks, isKnown);
	assert.deepEqual(thenEnd?.activeTasks.get('proj-1.src-1'), { running: false, errors: [], warnings: [] });
	assert.deepEqual(thenStatus?.activeTasks.get('proj-1.src-1'), { running: false, errors: [], warnings: [] });
});

test('foldTaskEvent: a deploy run\'s restart end stays out of the dev lists and flips its deployment', () => {
	const deployEnd: TaskLifecycleEvent = { ...MOVED_END, runKind: 'deploy', teamId: 'team-1' };
	assert.equal(foldTaskEvent(deployEnd, tracked(), NO_UNKNOWN, isKnown), null);
	assert.deepEqual(foldDeployRunState(deployEnd, { 'src-1': true }, 'team-1', 'proj-1'), {});
});

// --- foldTaskStatus: the list follows the announced status ------------------

/** The status a control a restart moved announces: stopped, completed, nothing run. */
const MOVED: TaskStatusEvent = { project_id: 'proj-1', source: 'src-1', completed: true, state: TASK_STATE.CANCELLED, errors: [], warnings: [] };

test('foldTaskStatus: a moved control\'s stopped status ends a running entry (a server that predates the restart end sends only this)', () => {
	const result = foldTaskStatus(MOVED, tracked(), NO_UNKNOWN, isKnown);
	assert.ok(result);
	assert.deepEqual(result.activeTasks.get('proj-1.src-1'), { running: false, errors: [], warnings: [] });
});

test('foldTaskStatus: a stopped status of an UNKNOWN task drops its entry and its row', () => {
	const active = new Map([['proj-9.src-9', { running: true, errors: [], warnings: [] }]]);
	const unknown: UnknownTask[] = [{ projectId: 'proj-9', sourceId: 'src-9', displayName: 'x', projectLabel: 'proj-9' }];
	const result = foldTaskStatus({ ...MOVED, project_id: 'proj-9', source: 'src-9' }, active, unknown, isKnown);
	assert.ok(result);
	assert.equal(result.activeTasks.has('proj-9.src-9'), false);
	assert.deepEqual(result.unknownTasks, []);
});

test('foldTaskStatus: a completed status with errors keeps them as the last run\'s chips', () => {
	const body: TaskStatusEvent = { project_id: 'proj-1', source: 'src-1', completed: true, state: TASK_STATE.COMPLETED, errors: ['late'], warnings: [] };
	const result = foldTaskStatus(body, tracked(), NO_UNKNOWN, isKnown);
	assert.deepEqual(result?.activeTasks.get('proj-1.src-1'), { running: false, errors: ['late'], warnings: [] });
});

test('foldTaskStatus: a running status starts a stopped entry (all a server that predates the joined begin sends when a request joins a running engine)', () => {
	const active = new Map([['proj-1.src-1', { running: false, errors: ['old'], warnings: [] }]]);
	const body: TaskStatusEvent = { project_id: 'proj-1', source: 'src-1', completed: false, state: TASK_STATE.RUNNING, errors: [], warnings: ['new'] };
	const result = foldTaskStatus(body, active, NO_UNKNOWN, isKnown);
	assert.deepEqual(result?.activeTasks.get('proj-1.src-1'), { running: true, errors: [], warnings: ['new'] });
});

test('foldTaskStatus: a running status of an unknown task lists it, named', () => {
	const body: TaskStatusEvent = { project_id: 'proj-9', source: 'src-9', name: 'Other', completed: false, state: TASK_STATE.RUNNING };
	const result = foldTaskStatus(body, new Map(), NO_UNKNOWN, isKnown);
	assert.equal(result?.activeTasks.get('proj-9.src-9')?.running, true);
	assert.deepEqual(result?.unknownTasks, [{ projectId: 'proj-9', sourceId: 'src-9', displayName: 'Other', projectLabel: 'proj-9' }]);
});

test('foldTaskStatus: a running status on a running entry only refreshes its diagnostics', () => {
	const body: TaskStatusEvent = { project_id: 'proj-1', source: 'src-1', completed: false, state: TASK_STATE.RUNNING, errors: ['e2'], warnings: [] };
	const result = foldTaskStatus(body, tracked(), NO_UNKNOWN, isKnown);
	assert.deepEqual(result?.activeTasks.get('proj-1.src-1'), { running: true, errors: ['e2'], warnings: [] });
});

test('foldTaskStatus: a stopped status of a known task never tracked still records its chips', () => {
	const result = foldTaskStatus({ ...MOVED, errors: ['x'] }, new Map(), NO_UNKNOWN, isKnown);
	assert.deepEqual(result?.activeTasks.get('proj-1.src-1'), { running: false, errors: ['x'], warnings: [] });
});

test('foldTaskStatus: deploy runs and bodies without an identity change nothing', () => {
	assert.equal(foldTaskStatus({ ...MOVED, runKind: 'deploy' }, tracked(), NO_UNKNOWN, isKnown), null);
	assert.equal(foldTaskStatus({ completed: true }, tracked(), NO_UNKNOWN, isKnown), null);
});

test('foldTaskStatus: never mutates its inputs', () => {
	const active = tracked();
	foldTaskStatus(MOVED, active, NO_UNKNOWN, isKnown);
	assert.deepEqual(active.get('proj-1.src-1'), { running: true, errors: ['boom'], warnings: ['careful'] });
});

// --- foldDeployRunState: one team deployment's running map ------------------

test('foldDeployRunState: the snapshot seeds only THIS deployment rows', () => {
	const event: TaskLifecycleEvent = {
		action: 'running',
		tasks: [
			{ projectId: 'proj-1', source: 'src-1', runKind: 'deploy', teamId: 'team-1' },
			{ projectId: 'proj-1', source: 'src-2', runKind: 'deploy', teamId: 'team-2' },
			{ projectId: 'proj-1', source: 'src-3' },
			{ projectId: 'proj-9', source: 'src-4', runKind: 'deploy', teamId: 'team-1' },
		],
	};
	assert.deepEqual(foldDeployRunState(event, {}, 'team-1', 'proj-1'), { 'src-1': true });
});

test('foldDeployRunState: begin/end flip a source; foreign scopes are ignored', () => {
	const begin: TaskLifecycleEvent = { action: 'begin', projectId: 'proj-1', source: 'src-1', runKind: 'deploy', teamId: 'team-1' };
	const running = foldDeployRunState(begin, {}, 'team-1', 'proj-1');
	assert.deepEqual(running, { 'src-1': true });

	const end: TaskLifecycleEvent = { action: 'end', projectId: 'proj-1', source: 'src-1', runKind: 'deploy', teamId: 'team-1' };
	assert.deepEqual(foldDeployRunState(end, running!, 'team-1', 'proj-1'), {});

	// A dev run and a foreign team's run never touch this deployment's map.
	const dev: TaskLifecycleEvent = { action: 'begin', projectId: 'proj-1', source: 'src-1' };
	assert.equal(foldDeployRunState(dev, {}, 'team-1', 'proj-1'), null);
	const foreign: TaskLifecycleEvent = { action: 'begin', projectId: 'proj-1', source: 'src-1', runKind: 'deploy', teamId: 'team-2' };
	assert.equal(foldDeployRunState(foreign, {}, 'team-1', 'proj-1'), null);
});

// --- foldProjectDeployRuns: all team deployments of one project -------------

test('foldProjectDeployRuns: the snapshot groups this project runs by team', () => {
	const event: TaskLifecycleEvent = {
		action: 'running',
		tasks: [
			{ projectId: 'proj-1', source: 'src-1', runKind: 'deploy', teamId: 'team-1' },
			{ projectId: 'proj-1', source: 'src-2', runKind: 'deploy', teamId: 'team-2' },
			{ projectId: 'proj-9', source: 'src-3', runKind: 'deploy', teamId: 'team-1' },
		],
	};
	assert.deepEqual(foldProjectDeployRuns(event, {}, 'proj-1'), { 'team-1': { 'src-1': true }, 'team-2': { 'src-2': true } });
});

test('foldProjectDeployRuns: begin/end flip one team source; other projects are ignored', () => {
	const begin: TaskLifecycleEvent = { action: 'begin', projectId: 'proj-1', source: 'src-1', runKind: 'deploy', teamId: 'team-1' };
	const runs = foldProjectDeployRuns(begin, {}, 'proj-1');
	assert.deepEqual(runs, { 'team-1': { 'src-1': true } });

	const end: TaskLifecycleEvent = { action: 'end', projectId: 'proj-1', source: 'src-1', runKind: 'deploy', teamId: 'team-1' };
	assert.deepEqual(foldProjectDeployRuns(end, runs!, 'proj-1'), { 'team-1': {} });

	const other: TaskLifecycleEvent = { action: 'begin', projectId: 'proj-9', source: 'src-1', runKind: 'deploy', teamId: 'team-1' };
	assert.equal(foldProjectDeployRuns(other, {}, 'proj-1'), null);
});

// ==== Matching a run to a local pipeline by its full address ====================

const ENTRY = { projectId: 'myPipe', sources: [{ id: 'dropper_1' }, { id: 'chat_1' }] };

test('runMatchesEntry: the full address decides when the run carries one', () => {
	assert.equal(runMatchesEntry(ENTRY, 'myPipe', 'dropper_1', 'acme.myPipe.dropper_1', 'acme'), true);
	// Another developer's run (or an app's, under its publisher) of the same project and source is not this entry's
	assert.equal(runMatchesEntry(ENTRY, 'myPipe', 'dropper_1', 'store.myPipe.dropper_1', 'acme'), false);
	// A source the file does not have
	assert.equal(runMatchesEntry(ENTRY, 'myPipe', 'webhook_1', 'acme.myPipe.webhook_1', 'acme'), false);
});

test('runMatchesEntry: projectId and source decide without an address or a developer id', () => {
	assert.equal(runMatchesEntry(ENTRY, 'myPipe', 'chat_1'), true);
	assert.equal(runMatchesEntry(ENTRY, 'myPipe', 'chat_1', 'acme.myPipe.chat_1', null), true);
	assert.equal(runMatchesEntry({ projectId: 'myPipe' }, 'myPipe', 'chat_1'), false);
});

test('foldTaskEvent: the run address reaches the host test and labels an unknown row', () => {
	const seen: Array<string | undefined> = [];
	const known = (_p: string, _s: string, address?: string): boolean => {
		seen.push(address);
		return address === 'acme.myPipe.dropper_1';
	};
	const mine = foldTaskEvent({ action: 'begin', projectId: 'myPipe', source: 'dropper_1', address: 'acme.myPipe.dropper_1' }, new Map(), NO_UNKNOWN, known);
	assert.equal(mine?.unknownTasks.length, 0);
	const theirs = foldTaskEvent({ action: 'begin', projectId: 'myPipe', source: 'dropper_1', address: 'store.myPipe.dropper_1' }, new Map(), NO_UNKNOWN, known);
	assert.equal(theirs?.unknownTasks.length, 1);
	assert.equal(theirs?.unknownTasks[0].address, 'store.myPipe.dropper_1');
	assert.equal(theirs?.unknownTasks[0].projectLabel, 'store.myPipe.dropper_1');
	assert.deepEqual(seen, ['acme.myPipe.dropper_1', 'store.myPipe.dropper_1']);
});

// ==== One key per run: runs of the same project and source never share state =====

/** The local file of an org whose developer id is acme: myPipe, with one source. */
const LOCAL = { projectId: 'myPipe', sources: [{ id: 'dropper_1' }] };
/** That host's test, by the full address when the run carries one. */
const localOnly = (projectId: string, sourceId: string, address?: string): boolean => runMatchesEntry(LOCAL, projectId, sourceId, address, 'acme');

/** The local run, and two other developers' runs of the same project and source. */
const MINE = { projectId: 'myPipe', source: 'dropper_1', address: 'acme.myPipe.dropper_1' };
const THEIRS = { projectId: 'myPipe', source: 'dropper_1', address: 'store.myPipe.dropper_1' };
const OTHERS = { projectId: 'myPipe', source: 'dropper_1', address: 'other.myPipe.dropper_1' };

/** Fold lifecycle events in order, from an empty state. */
function foldAll(events: TaskLifecycleEvent[]): { active: Map<string, ActiveTaskState>; unknown: UnknownTask[] } {
	let active = new Map<string, ActiveTaskState>();
	let unknown: UnknownTask[] = [];
	for (const event of events) {
		const folded = foldTaskEvent(event, active, unknown, localOnly);
		if (!folded) continue;
		active = folded.activeTasks;
		unknown = folded.unknownTasks;
	}
	return { active, unknown };
}

test('taskKeyOf: a local run lives under its row key, any other run under its own address', () => {
	assert.equal(taskKeyOf('myPipe', 'dropper_1', 'acme.myPipe.dropper_1', true), 'myPipe.dropper_1');
	assert.equal(taskKeyOf('myPipe', 'dropper_1', 'store.myPipe.dropper_1', false), 'store.myPipe.dropper_1');
	// A run with no address (a server that predates it) keeps its project and source
	assert.equal(taskKeyOf('myPipe', 'dropper_1', undefined, false), 'myPipe.dropper_1');
	assert.equal(taskKeyOf('myPipe', 'dropper_1', undefined, true), 'myPipe.dropper_1');
});

test("foldTaskEvent: another developer's run of the same project and source ends without touching the local run", () => {
	const { active, unknown } = foldAll([
		{ action: 'begin', ...MINE },
		{ action: 'begin', ...THEIRS },
		{ action: 'end', ...THEIRS },
	]);
	// The local row's state, under the key the Explorer reads it by, is still running
	assert.deepEqual(active.get('myPipe.dropper_1'), { running: true, errors: [], warnings: [] });
	assert.equal(active.size, 1);
	assert.equal(unknown.length, 0);
});

test("foldTaskEvent: another developer's begin neither starts the local row nor resets its chips", () => {
	const active = new Map<string, ActiveTaskState>([['myPipe.dropper_1', { running: false, errors: ['boom'], warnings: [] }]]);
	const folded = foldTaskEvent({ action: 'begin', ...THEIRS }, active, NO_UNKNOWN, localOnly);
	assert.deepEqual(folded?.activeTasks.get('myPipe.dropper_1'), { running: false, errors: ['boom'], warnings: [] });
	assert.deepEqual(folded?.activeTasks.get('store.myPipe.dropper_1'), { running: true, errors: [], warnings: [] });
	assert.deepEqual(folded?.unknownTasks.map((ut) => ut.address), ['store.myPipe.dropper_1']);
});

test('foldTaskEvent: two foreign runs of one project and source are two rows, and each end takes its own', () => {
	const both = foldAll([{ action: 'begin', ...THEIRS }, { action: 'begin', ...OTHERS }]);
	assert.deepEqual(both.unknown.map((ut) => ut.address), ['store.myPipe.dropper_1', 'other.myPipe.dropper_1']);
	assert.deepEqual([...both.active.keys()], ['store.myPipe.dropper_1', 'other.myPipe.dropper_1']);

	const one = foldTaskEvent({ action: 'end', ...THEIRS }, both.active, both.unknown, localOnly);
	assert.deepEqual(one?.unknownTasks.map((ut) => ut.address), ['other.myPipe.dropper_1']);
	assert.deepEqual([...(one?.activeTasks.keys() ?? [])], ['other.myPipe.dropper_1']);
});

test('foldTaskEvent: the running snapshot keeps the local run and a foreign one apart', () => {
	const active = new Map<string, ActiveTaskState>([['myPipe.dropper_1', { running: true, errors: ['boom'], warnings: [] }]]);
	const folded = foldTaskEvent({ action: 'running', tasks: [MINE, THEIRS] }, active, NO_UNKNOWN, localOnly);
	// The local run keeps its indicators; the foreign one is its own entry and its own row
	assert.deepEqual(folded?.activeTasks.get('myPipe.dropper_1'), { running: true, errors: ['boom'], warnings: [] });
	assert.deepEqual(folded?.activeTasks.get('store.myPipe.dropper_1'), { running: true, errors: [], warnings: [] });
	assert.deepEqual(folded?.unknownTasks.map((ut) => ut.address), ['store.myPipe.dropper_1']);

	// A snapshot that lists only the foreign run: the local one is no longer running
	const gone = foldTaskEvent({ action: 'running', tasks: [THEIRS] }, folded!.activeTasks, folded!.unknownTasks, localOnly);
	assert.equal(gone?.activeTasks.has('myPipe.dropper_1'), false);
	assert.equal(gone?.unknownTasks.length, 1);
});

test("foldTaskStatus: another developer's completed status does not end the local run", () => {
	const active = new Map<string, ActiveTaskState>([['myPipe.dropper_1', { running: true, errors: [], warnings: [] }]]);
	const body: TaskStatusEvent = { project_id: 'myPipe', source: 'dropper_1', address: 'store.myPipe.dropper_1', completed: true, state: TASK_STATE.COMPLETED, errors: ['theirs'] };
	const folded = foldTaskStatus(body, active, NO_UNKNOWN, localOnly);
	assert.deepEqual(folded?.activeTasks.get('myPipe.dropper_1'), { running: true, errors: [], warnings: [] });
	assert.equal(folded?.activeTasks.has('store.myPipe.dropper_1'), false);
});

test("foldTaskStatus: the local run's own status still lands on its row", () => {
	const active = new Map<string, ActiveTaskState>([['myPipe.dropper_1', { running: true, errors: [], warnings: [] }]]);
	const body: TaskStatusEvent = { project_id: 'myPipe', source: 'dropper_1', address: 'acme.myPipe.dropper_1', state: TASK_STATE.RUNNING, warnings: ['mine'] };
	const folded = foldTaskStatus(body, active, NO_UNKNOWN, localOnly);
	assert.deepEqual(folded?.activeTasks.get('myPipe.dropper_1'), { running: true, errors: [], warnings: ['mine'] });
	assert.equal(folded?.activeTasks.size, 1);
});

test('claimKnownTasks: a listed run whose file is discovered moves to its row', () => {
	// The run began before the workspace scan found its file: listed, under its address
	const listed = foldTaskEvent({ action: 'begin', ...MINE, name: 'My Pipe' }, new Map(), NO_UNKNOWN, () => false);
	assert.deepEqual([...(listed?.activeTasks.keys() ?? [])], ['acme.myPipe.dropper_1']);
	assert.equal(listed?.unknownTasks.length, 1);

	const claimed = claimKnownTasks(listed!.activeTasks, listed!.unknownTasks, localOnly);
	assert.deepEqual(claimed?.unknownTasks, []);
	assert.deepEqual([...(claimed?.activeTasks.entries() ?? [])], [['myPipe.dropper_1', { running: true, errors: [], warnings: [] }]]);
	// Its end then finds it where the row is
	const ended = foldTaskEvent({ action: 'end', ...MINE }, claimed!.activeTasks, claimed!.unknownTasks, localOnly);
	assert.deepEqual(ended?.activeTasks.get('myPipe.dropper_1'), { running: false, errors: [], warnings: [] });
});

test('claimKnownTasks: nothing to claim changes nothing', () => {
	const listed = foldAll([{ action: 'begin', ...THEIRS }]);
	assert.equal(claimKnownTasks(listed.active, listed.unknown, localOnly), null);
	assert.equal(claimKnownTasks(new Map(), NO_UNKNOWN, localOnly), null);
});

test('seedTaskState: the dashboard seed keys each run as the event paths do', () => {
	const active = new Map<string, ActiveTaskState>([['myPipe.dropper_1', { running: true, errors: ['boom'], warnings: [] }]]);
	const seeded = seedTaskState(
		[
			{ name: 'My Pipe', ...MINE, completed: false },
			{ name: 'Store Pipe', ...THEIRS, completed: false },
			{ name: 'Done', projectId: 'old', source: 'chat_1', address: 'acme.old.chat_1', completed: true },
			{ name: 'Deployed', projectId: 'myPipe', source: 'dropper_1', address: 'acme.myPipe.dropper_1', completed: false, runKind: 'deploy' },
			{ name: '', projectId: 'legacy-0001', source: 'webhook_1', completed: false },
		],
		active,
		localOnly,
	);
	// The local run keeps its chips under its row key; the foreign run of the same project and source is its own entry and row
	assert.deepEqual([...seeded.activeTasks.entries()], [
		['myPipe.dropper_1', { running: true, errors: ['boom'], warnings: [] }],
		['store.myPipe.dropper_1', { running: true, errors: [], warnings: [] }],
		['legacy-0001.webhook_1', { running: true, errors: [], warnings: [] }],
	]);
	assert.deepEqual(
		seeded.unknownTasks.map((ut) => [ut.address, ut.displayName, ut.projectLabel]),
		[
			['store.myPipe.dropper_1', 'Store Pipe', 'store.myPipe.dropper_1'],
			[undefined, 'webhook_1', 'legacy-0'],
		],
	);
});

test('seedTaskState: a foreign run alone never lights the local row', () => {
	const seeded = seedTaskState([{ name: 'Store Pipe', ...THEIRS, completed: false }], new Map(), localOnly);
	assert.equal(seeded.activeTasks.has('myPipe.dropper_1'), false);
	assert.equal(seeded.unknownTasks.length, 1);
});
