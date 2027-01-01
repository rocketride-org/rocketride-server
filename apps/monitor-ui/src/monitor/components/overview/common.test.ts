// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// OVERVIEW COMMON TESTS — the filters the Overview's links hand the Engines
// page, and the unit the CPU figure is shown in
// =============================================================================
//
// Run by `./builder monitor-ui:test` from the repo root, which compiles the
// client SDK first. By hand, after `./builder client-typescript:build` (the
// shell loads the SDK's built entry, absent on a fresh checkout), from
// apps/shared (where tsx is installed):
//   node --require ./scripts/stub-css.cjs --import tsx --test ../monitor-ui/src/monitor/components/overview/common.test.ts
// The module under test imports the shell barrel, which pulls the shell's
// stylesheets; the preload stubs those, and the shell itself is the real one.
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { buildEngineMapView } from '../../engineMap/model';
import type { EngineMapControl, EngineMapGlobalSet, EngineMapState } from '../../engineMap/model';
import { OPEN_PIPES_FILTER, attentionGroupFilter, hostCpuText } from './common';

// =============================================================================
// FIXTURES
// =============================================================================

/** Now, Unix seconds. */
const NOW = 1_800_000_000;

/**
 * A running task on engine `e1` with nothing open, nothing draining and
 * nothing failing; `over` replaces fields.
 */
function control(id: string, over: Partial<EngineMapControl> = {}): EngineMapControl {
	return {
		controlId: id,
		name: `agent ${id}`,
		address: `dev.${id}.chat`,
		projectId: null,
		source: null,
		runKind: 'deploy',
		rung: 'user',
		trigger: 'request',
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
		startTime: NOW - 3600,
		lastActivity: NOW - 10,
		ttl: 600,
		requestsInFlight: 0,
		engineId: 'e1',
		globalKey: 'g1',
		draining: [],
		stats: { total: 0, completed: 0, failed: 0, completedSize: 0, failedSize: 0, failedStreak: 0 },
		openPipes: [],
		...over,
	};
}

/** An IGlobal set of a task on engine `e1`; `over` replaces fields. */
function globalSet(id: string, controlId: string, over: Partial<EngineMapGlobalSet> = {}): EngineMapGlobalSet {
	return { id, engineId: 'e1', controlId, callerId: null, callerName: null, orgId: null, orgName: null, globalKey: 'g0', state: 'ready', releasingSince: null, current: false, nodes: [], builtAt: NOW - 7200, ...over };
}

/** A map holding the given tasks and sets on two private engines. */
function mapOf(controls: EngineMapControl[], sets: EngineMapGlobalSet[] = []): EngineMapState {
	const engine = (id: string) => ({ id, kind: 'private' as const, shape: ['rocketride.chat'], state: 'running' as const, startTime: NOW - 3600 });
	return {
		ready: true,
		seq: 1,
		controls: Object.fromEntries(controls.map((row) => [row.controlId, row])),
		engines: { e1: engine('e1'), e2: engine('e2') },
		globalSets: Object.fromEntries(sets.map((row) => [row.id, row])),
	};
}

// =============================================================================
// 5067570689 — a group's link carries the group's reason
// =============================================================================

test('attentionGroupFilter: each group link names its own reason, so a releasing task in its drain is not in the draining link', () => {
	// "slow" has drained for 10 minutes: draining too long. "stuck" has held an
	// old set for 20 minutes and began a drain a minute ago: its cell is
	// 'draining' (the drain is the more pressing word), its reason 'releasing'.
	const slow = control('slow', { engineId: 'e2', draining: [{ engineId: 'e1', globalKey: 'g0', since: NOW - 600 }] });
	const stuck = control('stuck', { engineId: 'e2', draining: [{ engineId: 'e1', globalKey: 'g0', since: NOW - 60 }] });
	const view = buildEngineMapView(mapOf([slow, stuck], [globalSet('s1', 'stuck', { state: 'releasing', releasingSince: NOW - 1200 })]), NOW);
	const byId = view.taskById;
	assert.equal(byId.stuck.cell, 'draining');
	assert.equal(byId.stuck.attention, 'releasing');
	assert.equal(byId.slow.cell, 'draining');
	assert.equal(byId.slow.attention, 'draining');

	// The draining group is "slow" alone; its link must not also take "stuck"
	const draining = view.attention.filter((task) => task.attention === 'draining');
	const releasing = view.attention.filter((task) => task.attention === 'releasing');
	assert.deepEqual(attentionGroupFilter('draining', draining), { attentionOnly: true, attention: 'draining', state: 'draining' });

	// The releasing group's tasks do not all show 'releasing', so only the reason narrows it
	assert.deepEqual(attentionGroupFilter('releasing', releasing), { attentionOnly: true, attention: 'releasing' });
});

// =============================================================================
// 5067570701 — the "Pipes open" link selects every task with a pipe open
// =============================================================================

test('OPEN_PIPES_FILTER: the Pipes open link selects by an open pipe, not by the inflight state a draining task does not have', () => {
	// A task restarted a minute ago, still finishing one request on its old engine
	const pipe = { engineId: 'e1', slot: 0, traceId: 't1', bytes: 0, openerId: null, openerName: null };
	const draining = control('draining', { engineId: 'e2', draining: [{ engineId: 'e1', globalKey: 'g0', since: NOW - 60 }], openPipes: [pipe] });
	const view = buildEngineMapView(mapOf([draining]), NOW);

	// The card counts the pipe; the task's one word is 'draining', never 'inflight'
	assert.equal(view.pipes.length, 1);
	assert.equal(view.taskById.draining.cell, 'draining');
	assert.deepEqual(OPEN_PIPES_FILTER, { openPipesOnly: true });
});

// =============================================================================
// 5067570698 — the CPU figure is a share of the host, not a count of cores
// =============================================================================

test('hostCpuText: the summed engine CPU is shown as the share of the host it already is', () => {
	// The server divides each engine's CPU by the host's logical CPU count
	// (task_metrics.py, _apply_process_tree): on an eight-CPU host, two engines
	// keeping four CPUs busy between them send 30 and 20
	assert.equal(hostCpuText(30 + 20), '50%');
	assert.equal(hostCpuText(0), '0%');
	assert.equal(hostCpuText(12.6), '13%');
});
