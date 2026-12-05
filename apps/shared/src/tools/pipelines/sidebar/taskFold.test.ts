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

import { controlIdOfRun, foldTaskEvent, foldTaskStatus, foldDeployRunState, foldProjectDeployRuns, liveRunOf, reconcileTasks, runCanBeNamed, runMatchesEntry, seedTaskState, taskKeyOf } from './taskFold';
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

// ==== One key per address: runs of the same project and source never share state ==

/** The local file of an org whose developer id is acme: myPipe, with one source. */
const LOCAL = { projectId: 'myPipe', sources: [{ id: 'dropper_1' }] };
/** That host's test, by the full address when the run carries one. */
const localOnly = (projectId: string, sourceId: string, address?: string): boolean => runMatchesEntry(LOCAL, projectId, sourceId, address, 'acme');
/** The host's test once the file is gone from the workspace (deleted, moved, a branch switched). */
const noFiles = (): boolean => false;

/** The local run, and two other developers' runs of the same project and source. */
const MINE = { projectId: 'myPipe', source: 'dropper_1', address: 'acme.myPipe.dropper_1' };
const THEIRS = { projectId: 'myPipe', source: 'dropper_1', address: 'store.myPipe.dropper_1' };
const OTHERS = { projectId: 'myPipe', source: 'dropper_1', address: 'other.myPipe.dropper_1' };

/** What a row shows of an entry: its liveness and its chips (the runs it holds are asserted apart). */
const shown = (entry: ActiveTaskState | undefined): { running: boolean; errors: string[]; warnings: string[] } | undefined =>
	entry && { running: entry.running, errors: entry.errors, warnings: entry.warnings };
/** The control ids of the live runs an entry holds. */
const controls = (entry: ActiveTaskState | undefined): Array<string | undefined> => (entry?.runs ?? []).map((run) => run.controlId);

/** Fold lifecycle events in order, from an empty state. */
function foldAll(events: TaskLifecycleEvent[], known: (projectId: string, sourceId: string, address?: string) => boolean = localOnly): { active: Map<string, ActiveTaskState>; unknown: UnknownTask[] } {
	let active = new Map<string, ActiveTaskState>();
	let unknown: UnknownTask[] = [];
	for (const event of events) {
		const folded = foldTaskEvent(event, active, unknown, known);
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
	assert.deepEqual(shown(active.get('myPipe.dropper_1')), { running: true, errors: [], warnings: [] });
	assert.equal(active.size, 1);
	assert.equal(unknown.length, 0);
});

test("foldTaskEvent: another developer's begin neither starts the local row nor resets its chips", () => {
	const active = new Map<string, ActiveTaskState>([['myPipe.dropper_1', { running: false, errors: ['boom'], warnings: [] }]]);
	const folded = foldTaskEvent({ action: 'begin', ...THEIRS }, active, NO_UNKNOWN, localOnly);
	assert.deepEqual(folded?.activeTasks.get('myPipe.dropper_1'), { running: false, errors: ['boom'], warnings: [] });
	assert.deepEqual(shown(folded?.activeTasks.get('store.myPipe.dropper_1')), { running: true, errors: [], warnings: [] });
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
	assert.deepEqual(shown(folded?.activeTasks.get('myPipe.dropper_1')), { running: true, errors: ['boom'], warnings: [] });
	assert.deepEqual(shown(folded?.activeTasks.get('store.myPipe.dropper_1')), { running: true, errors: [], warnings: [] });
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

test('foldTaskEvent: a run with neither address nor control id keeps the plain entry it always had', () => {
	const { active } = foldAll([{ action: 'begin', projectId: 'myPipe', source: 'dropper_1' }]);
	assert.deepEqual(active.get('myPipe.dropper_1'), { running: true, errors: [], warnings: [] });
});

// ==== Two controls at ONE address: the entry ends with the last of them ==========

/** The Builder's Play and an app's run of the same pipeline: one address, two controls. */
const BUILDER = { ...MINE, controlId: 'c-builder' };
const APP = { ...MINE, controlId: 'c-app' };

test('foldTaskEvent: one of two controls at one address ending leaves the row running', () => {
	const both = foldAll([{ action: 'begin', ...BUILDER }, { action: 'begin', ...APP }]);
	assert.deepEqual(controls(both.active.get('myPipe.dropper_1')), ['c-builder', 'c-app']);

	const one = foldTaskEvent({ action: 'end', ...BUILDER }, both.active, both.unknown, localOnly);
	assert.equal(one?.activeTasks.get('myPipe.dropper_1')?.running, true);
	assert.deepEqual(controls(one?.activeTasks.get('myPipe.dropper_1')), ['c-app']);

	// The last one's end ends the row, and its chips stay as the last run's
	const none = foldTaskEvent({ action: 'end', ...APP }, one!.activeTasks, one!.unknownTasks, localOnly);
	assert.deepEqual(none?.activeTasks.get('myPipe.dropper_1'), { running: false, errors: [], warnings: [] });
});

test('foldTaskEvent: the same control beginning again (a restart in place) is still one run', () => {
	const { active } = foldAll([{ action: 'begin', ...BUILDER }, { action: 'restart', ...BUILDER }]);
	assert.deepEqual(controls(active.get('myPipe.dropper_1')), ['c-builder']);
});

test('foldTaskEvent: the running snapshot lists two controls at one address as one entry, and one row when it has no file', () => {
	const local = foldTaskEvent({ action: 'running', tasks: [BUILDER, APP] }, new Map(), NO_UNKNOWN, localOnly);
	assert.deepEqual([...(local?.activeTasks.keys() ?? [])], ['myPipe.dropper_1']);
	assert.deepEqual(controls(local?.activeTasks.get('myPipe.dropper_1')), ['c-builder', 'c-app']);

	const foreign = foldTaskEvent({ action: 'running', tasks: [BUILDER, APP] }, new Map(), NO_UNKNOWN, noFiles);
	assert.deepEqual([...(foreign?.activeTasks.keys() ?? [])], ['acme.myPipe.dropper_1']);
	assert.equal(foreign?.unknownTasks.length, 1);
});

test("foldTaskStatus: one control's completed status leaves the row running while the other control is live", () => {
	const both = foldAll([{ action: 'begin', ...BUILDER }, { action: 'begin', ...APP }]);
	const body: TaskStatusEvent = { project_id: 'myPipe', source: 'dropper_1', address: MINE.address, controlId: 'c-builder', completed: true, state: TASK_STATE.COMPLETED };
	const folded = foldTaskStatus(body, both.active, both.unknown, localOnly);
	assert.equal(folded?.activeTasks.get('myPipe.dropper_1')?.running, true);
	assert.deepEqual(controls(folded?.activeTasks.get('myPipe.dropper_1')), ['c-app']);
});

test('foldTaskEvent: a run seeded without its control id is ended by its own end all the same', () => {
	// The dashboard's rows carry no control id; the end event does
	const seeded = seedTaskState([{ name: 'My Pipe', ...MINE, completed: false }], new Map(), NO_UNKNOWN, localOnly);
	const ended = foldTaskEvent({ action: 'end', ...BUILDER }, seeded.activeTasks, seeded.unknownTasks, localOnly);
	assert.deepEqual(ended?.activeTasks.get('myPipe.dropper_1'), { running: false, errors: [], warnings: [] });
});

// ==== An ad-hoc row names a LIVE run of its own: its Stop and its Open act on that =

test('foldTaskEvent: an unknown row carries the control id of its run', () => {
	const { unknown } = foldAll([{ action: 'begin', ...THEIRS, controlId: 'c-store', name: 'Store Pipe' }]);
	assert.deepEqual(unknown, [{ projectId: 'myPipe', sourceId: 'dropper_1', displayName: 'Store Pipe', projectLabel: 'store.myPipe.dropper_1', address: 'store.myPipe.dropper_1', controlId: 'c-store' }]);
});

test('foldTaskEvent: when the run a row named ends and another run of that address goes on, the row names that one', () => {
	const both = foldAll([
		{ action: 'begin', ...THEIRS, controlId: 'c-1' },
		{ action: 'begin', ...THEIRS, controlId: 'c-2' },
	]);
	assert.equal(both.unknown.length, 1);
	assert.equal(both.unknown[0].controlId, 'c-1');

	const one = foldTaskEvent({ action: 'end', ...THEIRS, controlId: 'c-1' }, both.active, both.unknown, localOnly);
	assert.deepEqual(one?.unknownTasks.map((ut) => ut.controlId), ['c-2']);
	const none = foldTaskEvent({ action: 'end', ...THEIRS, controlId: 'c-2' }, one!.activeTasks, one!.unknownTasks, localOnly);
	assert.deepEqual(none?.unknownTasks, []);
	assert.equal(none?.activeTasks.size, 0);
});

test('runCanBeNamed: a row offers Stop only where it can end its own run', () => {
	// Its control id names it
	assert.equal(runCanBeNamed({ controlId: 'c-store', address: 'store.myPipe.dropper_1' }), true);
	// With no address the row is the caller's run of its project and source, as it always was
	assert.equal(runCanBeNamed({}), true);
	// An address without a control id: project and source would select the caller's OWN run
	assert.equal(runCanBeNamed({ address: 'store.myPipe.dropper_1' }), false);
});

test("controlIdOfRun: the row's own control id, never the caller's run of the same project and source", async () => {
	const asked: string[] = [];
	const lookup = async (projectId: string, sourceId: string): Promise<string | undefined> => {
		asked.push(`${projectId}.${sourceId}`);
		return 'c-mine';
	};
	// The row names its run: no lookup at all
	assert.equal(await controlIdOfRun(lookup, 'myPipe', 'dropper_1', { controlId: 'c-store', address: 'store.myPipe.dropper_1' }), 'c-store');
	// A row of another address with no control id resolves to nothing, not to the caller's own run
	assert.equal(await controlIdOfRun(lookup, 'myPipe', 'dropper_1', { address: 'store.myPipe.dropper_1' }), undefined);
	assert.deepEqual(asked, []);
	// A local pipeline's source, or a run with no address: the caller's control, looked up as before
	assert.equal(await controlIdOfRun(lookup, 'myPipe', 'dropper_1'), 'c-mine');
	assert.equal(await controlIdOfRun(lookup, 'myPipe', 'dropper_1', {}), 'c-mine');
	assert.deepEqual(asked, ['myPipe.dropper_1', 'myPipe.dropper_1']);
});

test("liveRunOf: a file's row names a control its entry really holds", () => {
	const both = foldAll([{ action: 'begin', ...BUILDER }, { action: 'begin', ...APP }]);
	assert.deepEqual(liveRunOf(both.active, 'myPipe', 'dropper_1'), { controlId: 'c-builder', address: 'acme.myPipe.dropper_1' });
	// Nothing live, or a run the server gave no control id: the host looks the caller's control up
	assert.equal(liveRunOf(new Map(), 'myPipe', 'dropper_1'), undefined);
	const plain = foldAll([{ action: 'begin', ...MINE }]);
	assert.equal(liveRunOf(plain.active, 'myPipe', 'dropper_1'), undefined);
});

// ==== The files change while runs are live: every run follows where it belongs ====

test('reconcileTasks: a listed run whose file is discovered moves to its row', () => {
	// The run began before the workspace scan found its file: listed, under its address
	const listed = foldAll([{ action: 'begin', ...BUILDER, name: 'My Pipe' }], noFiles);
	assert.deepEqual([...listed.active.keys()], ['acme.myPipe.dropper_1']);
	assert.equal(listed.unknown.length, 1);

	const claimed = reconcileTasks(listed.active, listed.unknown, localOnly);
	assert.deepEqual(claimed?.unknownTasks, []);
	assert.deepEqual([...(claimed?.activeTasks.keys() ?? [])], ['myPipe.dropper_1']);
	assert.deepEqual(shown(claimed?.activeTasks.get('myPipe.dropper_1')), { running: true, errors: [], warnings: [] });
	// Its end then finds it where the row is
	const ended = foldTaskEvent({ action: 'end', ...BUILDER }, claimed!.activeTasks, claimed!.unknownTasks, localOnly);
	assert.deepEqual(ended?.activeTasks.get('myPipe.dropper_1'), { running: false, errors: [], warnings: [] });
});

test("reconcileTasks: a local run whose file is gone moves to the ad-hoc list, where its end finds it", () => {
	const running = foldAll([{ action: 'begin', ...BUILDER, name: 'My Pipe' }]);
	assert.deepEqual([...running.active.keys()], ['myPipe.dropper_1']);

	// The file is deleted (or a branch switched) under the running pipeline
	const moved = reconcileTasks(running.active, running.unknown, noFiles);
	assert.deepEqual([...(moved?.activeTasks.keys() ?? [])], ['acme.myPipe.dropper_1']);
	assert.deepEqual(moved?.unknownTasks, [{ projectId: 'myPipe', sourceId: 'dropper_1', displayName: 'My Pipe', projectLabel: 'acme.myPipe.dropper_1', address: 'acme.myPipe.dropper_1', controlId: 'c-builder' }]);

	// The end arrives, keyed by what is true now: nothing is left running, no row is left
	const ended = foldTaskEvent({ action: 'end', ...BUILDER }, moved!.activeTasks, moved!.unknownTasks, noFiles);
	assert.equal(ended?.activeTasks.size, 0);
	assert.deepEqual(ended?.unknownTasks, []);
});

test('reconcileTasks: without it, the end of a run whose file is gone would leave its row running for ever', () => {
	// What the fold alone does when the files changed and nothing reconciled: this is why the hosts reconcile
	const running = foldAll([{ action: 'begin', ...BUILDER }]);
	const ended = foldTaskEvent({ action: 'end', ...BUILDER }, running.active, running.unknown, noFiles);
	assert.equal(ended?.activeTasks.get('myPipe.dropper_1')?.running, true);
});

test('reconcileTasks: a file that comes back takes its run back', () => {
	const running = foldAll([{ action: 'begin', ...BUILDER }]);
	const away = reconcileTasks(running.active, running.unknown, noFiles);
	const back = reconcileTasks(away!.activeTasks, away!.unknownTasks, localOnly);
	assert.deepEqual([...(back?.activeTasks.keys() ?? [])], ['myPipe.dropper_1']);
	assert.deepEqual(back?.unknownTasks, []);
	assert.deepEqual(controls(back?.activeTasks.get('myPipe.dropper_1')), ['c-builder']);
});

test("reconcileTasks: an ended run's chips stay on its row's key: they show again if the file returns", () => {
	const ended = foldAll([{ action: 'begin', ...BUILDER }, { action: 'end', ...BUILDER }]);
	assert.equal(reconcileTasks(ended.active, ended.unknown, noFiles), null);
	assert.deepEqual(ended.active.get('myPipe.dropper_1'), { running: false, errors: [], warnings: [] });
});

test('reconcileTasks: every run already where it belongs changes nothing', () => {
	const mixed = foldAll([{ action: 'begin', ...BUILDER }, { action: 'begin', ...THEIRS, controlId: 'c-store' }]);
	assert.equal(reconcileTasks(mixed.active, mixed.unknown, localOnly), null);
	assert.equal(reconcileTasks(new Map(), NO_UNKNOWN, localOnly), null);
});

test('reconcileTasks: runs of different addresses that shared a local entry part, each to its own row, and each end finds its own', () => {
	// An org with no developer id matches a run to its file by project and source alone
	const byIds = (projectId: string, sourceId: string): boolean => projectId === 'myPipe' && sourceId === 'dropper_1';
	const shared = foldAll([{ action: 'begin', ...BUILDER, name: 'My Pipe' }, { action: 'begin', ...THEIRS, controlId: 'c-store', name: 'Their Pipe' }], byIds);
	assert.deepEqual(controls(shared.active.get('myPipe.dropper_1')), ['c-builder', 'c-store']);

	// The file goes: each run moves to ITS OWN address, and each is listed
	const parted = reconcileTasks(shared.active, shared.unknown, noFiles);
	assert.deepEqual(controls(parted?.activeTasks.get('acme.myPipe.dropper_1')), ['c-builder']);
	assert.deepEqual(controls(parted?.activeTasks.get('store.myPipe.dropper_1')), ['c-store']);
	assert.equal(parted?.activeTasks.has('myPipe.dropper_1'), false);
	assert.deepEqual(parted?.unknownTasks.map((row) => [row.address, row.controlId]), [['acme.myPipe.dropper_1', 'c-builder'], ['store.myPipe.dropper_1', 'c-store']]);

	// The second run's end, keyed by its own address now, ends it and leaves the first running
	const ended = foldTaskEvent({ action: 'end', ...THEIRS, controlId: 'c-store' }, parted!.activeTasks, parted!.unknownTasks, noFiles);
	assert.notEqual(ended?.activeTasks.get('store.myPipe.dropper_1')?.running, true);
	assert.deepEqual(ended?.unknownTasks.map((row) => row.address), ['acme.myPipe.dropper_1']);
	assert.equal(ended?.activeTasks.get('acme.myPipe.dropper_1')?.running, true);
});

test('reconcileTasks: a run moved under a key is not thrown out when the entry that was there leaves it', () => {
	// The store developer's run is listed (its own address), then acme's local run begins: in that order
	const before = foldAll([{ action: 'begin', ...THEIRS, controlId: 'c-store' }, { action: 'begin', ...BUILDER }]);
	assert.deepEqual([...before.active.keys()], ['store.myPipe.dropper_1', 'myPipe.dropper_1']);

	// The signed-in org changes to the store developer: THEIR run is the local file's now, and acme's is not
	const storeOnly = (projectId: string, sourceId: string, address?: string): boolean => runMatchesEntry(LOCAL, projectId, sourceId, address, 'store');
	const swapped = reconcileTasks(before.active, before.unknown, storeOnly);
	assert.deepEqual(controls(swapped?.activeTasks.get('myPipe.dropper_1')), ['c-store']);
	assert.deepEqual(controls(swapped?.activeTasks.get('acme.myPipe.dropper_1')), ['c-builder']);
	assert.equal(swapped?.activeTasks.has('store.myPipe.dropper_1'), false);
	assert.deepEqual(swapped?.unknownTasks.map((row) => row.address), ['acme.myPipe.dropper_1']);
});

// ==== The dashboard seed =========================================================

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
		NO_UNKNOWN,
		localOnly,
	);
	// The local run keeps its chips under its row key; the foreign run of the same project and source is its own entry and row
	assert.deepEqual(
		[...seeded.activeTasks.entries()].map(([key, entry]) => [key, shown(entry)]),
		[
			['myPipe.dropper_1', { running: true, errors: ['boom'], warnings: [] }],
			['store.myPipe.dropper_1', { running: true, errors: [], warnings: [] }],
			['legacy-0001.webhook_1', { running: true, errors: [], warnings: [] }],
		],
	);
	assert.deepEqual(
		seeded.unknownTasks.map((ut) => [ut.address, ut.displayName, ut.projectLabel]),
		[
			['store.myPipe.dropper_1', 'Store Pipe', 'store.myPipe.dropper_1'],
			[undefined, 'webhook_1', 'legacy-0'],
		],
	);
});

test('seedTaskState: a foreign run alone never lights the local row', () => {
	const seeded = seedTaskState([{ name: 'Store Pipe', ...THEIRS, completed: false }], new Map(), NO_UNKNOWN, localOnly);
	assert.equal(seeded.activeTasks.has('myPipe.dropper_1'), false);
	assert.equal(seeded.unknownTasks.length, 1);
});

test("seedTaskState: a seed that arrives after the task channel's snapshot keeps what the snapshot knew", () => {
	// The snapshot came first: two controls, by id, and an ad-hoc row that names its run
	const snapshot = foldTaskEvent({ action: 'running', tasks: [BUILDER, APP, { ...THEIRS, controlId: 'c-store', name: 'Store Pipe' }] }, new Map(), NO_UNKNOWN, localOnly);
	// The dashboard's rows carry no control id
	const seeded = seedTaskState(
		[
			{ name: 'My Pipe', ...MINE, completed: false },
			{ name: 'Store Pipe', ...THEIRS, completed: false },
		],
		snapshot!.activeTasks,
		snapshot!.unknownTasks,
		localOnly,
	);
	assert.deepEqual(controls(seeded.activeTasks.get('myPipe.dropper_1')), ['c-builder', 'c-app']);
	assert.deepEqual(seeded.unknownTasks.map((ut) => ut.controlId), ['c-store']);
});
