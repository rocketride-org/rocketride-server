// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// FLOW LAYOUT TESTS: every agent is drawn by name on "Where the load is"
// =============================================================================
//
// Run by `./builder monitor-ui:test`. The layout is pure: it takes the map
// view and a width and answers nodes and bands, with no element or shell.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { EMPTY_ENGINE_MAP, applyEngineMapEvent, buildEngineMapView } from '../../engineMap/model';
import type { EngineMapControl, EngineMapEngine, IEngineMapView } from '../../engineMap/model';
import { LINE_H, layoutFlow } from './flowLayout';

/** A running task of the pipe at `address`, on the engine `engineId` (none when null). */
function control(controlId: string, address: string, engineId: string | null = null): EngineMapControl {
	return {
		controlId,
		name: address,
		address,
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
		engineId,
		globalKey: '',
		draining: [],
		stats: { total: 0, completed: 0, failed: 0, completedSize: 0, failedSize: 0, failedStreak: 0 },
		openPipes: [],
	};
}

/**
 * The view of a map holding `tasksOf[i]` tasks of pipe number `i`.
 *
 * @param tasksOf - How many tasks each pipe has.
 * @returns The view.
 */
function viewOf(tasksOf: number[]): IEngineMapView {
	const controls: EngineMapControl[] = [];
	tasksOf.forEach((count, pipe) => {
		for (let task = 0; task < count; task++) controls.push(control(`c${pipe}-${task}`, `acme.pipe_${String(pipe).padStart(3, '0')}.webhook_1`));
	});
	const applied = applyEngineMapEvent(EMPTY_ENGINE_MAP, { action: 'engine_map', timestamp: 1_800_000_000, seq: 0, controls, engines: [], globalSets: [] });
	return buildEngineMapView(applied.state, 1_800_000_000);
}

test('layoutFlow: thirty-seven pipes with one task each are thirty-seven named agents, none merged', () => {
	const layout = layoutFlow(viewOf(new Array<number>(37).fill(1)), 1200);
	assert.ok(layout);
	const agents = layout.columns[0];
	assert.equal(agents.length, 37);
	assert.ok(agents.every((item) => item.kind === 'agent' && item.count === 1));
	assert.equal(new Set(agents.map((item) => item.agent?.address)).size, 37, 'one node for each pipe');
});

test('layoutFlow: each agent has a label line of its own, so the chart grows with the agents', () => {
	const layout = layoutFlow(viewOf(new Array<number>(120).fill(1)), 1200);
	assert.ok(layout);
	const centres = layout.columns[0].map((item) => item.labelY);
	for (let i = 1; i < centres.length; i++) {
		assert.ok(centres[i] - centres[i - 1] >= LINE_H, `label ${i} sits ${centres[i] - centres[i - 1]} px under the one before it`);
	}
	// Taller than any page: the chart is as tall as its agents need, and the page scrolls
	assert.ok(layout.height >= 120 * LINE_H);
});

test('layoutFlow: agents are listed with the most tasks first, and a small one is still named', () => {
	const layout = layoutFlow(viewOf([1, 3, 1, 9, ...new Array<number>(20).fill(1)]), 1200);
	assert.ok(layout);
	const agents = layout.columns[0];
	assert.equal(agents.length, 24);
	assert.deepEqual(
		agents.slice(0, 2).map((item) => [item.agent?.address, item.count]),
		[
			['acme.pipe_003.webhook_1', 9],
			['acme.pipe_001.webhook_1', 3],
		]
	);
	assert.equal(
		agents.reduce((sum, item) => sum + item.count, 0),
		34
	);
});

test('layoutFlow: agents with the same number of tasks are listed engine by engine, so their bands do not cross', () => {
	// Six pipes with one task each: four on engine e1, two on e2, interleaved by address
	const engineOfPipe = ['e2', 'e1', 'e1', 'e2', 'e1', 'e1'];
	const controls = engineOfPipe.map((engineId, pipe) => control(`c${pipe}`, `acme.pipe_${pipe}.webhook_1`, engineId));
	const engines: EngineMapEngine[] = ['e1', 'e2'].map((id) => ({ id, kind: 'shared', shape: ['rocketride.webhook'], state: 'running', startTime: 0 }));
	const applied = applyEngineMapEvent(EMPTY_ENGINE_MAP, { action: 'engine_map', timestamp: 1_800_000_000, seq: 0, controls, engines, globalSets: [] });
	const layout = layoutFlow(buildEngineMapView(applied.state, 1_800_000_000), 1200);
	assert.ok(layout);

	// The engine with more tasks is drawn first, and its agents are listed first, each group by address
	assert.deepEqual(
		layout.columns[1].map((item) => item.engines?.[0]?.engine.id),
		['e1', 'e2']
	);
	assert.deepEqual(
		layout.columns[0].map((item) => item.agent?.address),
		[1, 2, 4, 5, 0, 3].map((pipe) => `acme.pipe_${pipe}.webhook_1`)
	);
	// No band from an agent crosses another: down the agent column, the engine ends never go back up
	const ends = layout.columns[0].map((item) => layout.links.find((row) => row.source === item)?.z0 ?? 0);
	assert.deepEqual(
		ends,
		[...ends].sort((a, b) => a - b)
	);
});
