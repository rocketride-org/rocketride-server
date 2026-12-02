// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the lifecycle channel a host keeps beside the stamped
 * live feed (R222): every `apaevt_task` lifecycle event of the project,
 * stamped or not, decides whether a source's dev run is running, and the
 * `running` snapshot seeds it. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { foldRunningControls, isSourceRunning } from './runningControls';
import type { RunningBySource } from './runningControls';

// =============================================================================
// Fixtures
// =============================================================================

const PROJECT = 'docBrain';

/** A lifecycle body as the server sends it: the server's own carry no logSeq, and project_id beside projectId. */
function lifecycle(action: string, controlId: string, extra: Record<string, unknown> = {}): Record<string, unknown> {
	return { action, name: 'Doc brain', projectId: PROJECT, project_id: PROJECT, source: 'chat', controlId, runKind: 'dev', ...extra };
}

/** Fold a sequence of bodies from an empty state. */
function foldAll(...bodies: unknown[]): RunningBySource {
	let running: RunningBySource = {};
	for (const body of bodies) running = foldRunningControls(running, body, PROJECT) ?? running;
	return running;
}

// =============================================================================
// Tests
// =============================================================================

describe('foldRunningControls', () => {
	it('reads a source as running from a begin, stamped or the server\'s own', () => {
		assert.equal(isSourceRunning(foldAll(lifecycle('begin', 'c1')), 'chat'), true);
	});

	it('reads it stopped after the end of its only control, a restart\'s move or a removal alike', () => {
		assert.equal(isSourceRunning(foldAll(lifecycle('begin', 'c1'), lifecycle('end', 'c1', { reason: 'restart' })), 'chat'), false);
	});

	it('reads it running again when the moved control\'s next request joins a running engine', () => {
		const running = foldAll(lifecycle('begin', 'c1'), lifecycle('end', 'c1', { reason: 'restart' }), lifecycle('begin', 'c1', { engineKey: 'k2' }));
		assert.equal(isSourceRunning(running, 'chat'), true);
	});

	it('keeps a source running while another control of it runs', () => {
		const running = foldAll(lifecycle('begin', 'c1'), lifecycle('begin', 'c2'), lifecycle('end', 'c1'));
		assert.deepEqual(running.chat, ['c2']);
		assert.equal(isSourceRunning(running, 'chat'), true);
	});

	it('takes a restart in place as a run that goes on', () => {
		assert.equal(isSourceRunning(foldAll(lifecycle('restart', 'c1')), 'chat'), true);
	});

	it('seeds from the running snapshot, the project\'s dev rows only', () => {
		const snapshot = {
			action: 'running',
			tasks: [
				{ id: 'a', projectId: PROJECT, source: 'chat', controlId: 'c1', runKind: 'dev' },
				{ id: 'b', projectId: PROJECT, source: 'webhook', controlId: 'c2', runKind: 'deploy' },
				{ id: 'c', projectId: 'other', source: 'chat', controlId: 'c3', runKind: 'dev' },
			],
		};
		const running = foldAll(lifecycle('begin', 'old'), snapshot);
		assert.deepEqual(running, { chat: ['c1'] });
		assert.equal(isSourceRunning(running, 'webhook'), undefined);
	});

	it('leaves a source it was told nothing of to the panel', () => {
		assert.equal(isSourceRunning(foldAll(lifecycle('begin', 'c1')), 'webhook'), undefined);
	});

	it('ignores deploy runs, other projects and bodies without a control', () => {
		const running: RunningBySource = {};
		assert.equal(foldRunningControls(running, lifecycle('begin', 'c1', { runKind: 'deploy' }), PROJECT), null);
		assert.equal(foldRunningControls(running, lifecycle('begin', 'c1', { projectId: 'other', project_id: 'other' }), PROJECT), null);
		assert.equal(foldRunningControls(running, lifecycle('begin', undefined as unknown as string), PROJECT), null);
		assert.equal(foldRunningControls(running, { action: 'output' }, PROJECT), null);
	});

	it('changes nothing for a begin of a control already running', () => {
		const running = foldAll(lifecycle('begin', 'c1'));
		assert.equal(foldRunningControls(running, lifecycle('begin', 'c1'), PROJECT), null);
	});
});
