// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the deployment drawer's Stop: it acts on the run the
 * drawer showed, by that run's control id, and never on a run that started on
 * the same source while the confirmation was open (a schedule firing, a Run
 * now). Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import { ConnectionManager } from 'shell';

import { deploymentActions } from './deployOps';
import { liveRunsOf } from './deployMapping';

/** The stub's connection, restored after each test. */
const stubbed = ConnectionManager as unknown as { getInstance: () => unknown };
const original = stubbed.getInstance;
afterEach(() => {
	stubbed.getInstance = original;
});

/**
 * Installs a connected client whose live run on the source is a successor.
 *
 * @param live - The control id a lookup at this moment answers with.
 * @returns What the client was asked: the ids terminated and the lookups made.
 */
function connectedWith(live: string): { terminated: string[]; lookups: unknown[] } {
	const seen = { terminated: [] as string[], lookups: [] as unknown[] };
	const client = {
		getTaskToken: async (options: unknown) => {
			seen.lookups.push(options);
			return live;
		},
		terminate: async (token: string) => {
			seen.terminated.push(token);
		},
	};
	stubbed.getInstance = () => ({ getClient: () => client, isConnected: () => true });
	return seen;
}

test('Stop terminates the run that was shown, never the run live at confirmation', async () => {
	// The drawer showed c-shown; it ended and a scheduled run c-successor started before the confirmation
	const seen = connectedWith('c-successor');
	await deploymentActions.stopSource('c-shown');
	assert.deepEqual(seen.terminated, ['c-shown']);
	assert.deepEqual(seen.lookups, []);
});

test('the drawer keeps the control id of the first live deploy run of this deployment for each source', () => {
	const project = { project_id: 'docs' };
	const tasks = [
		{ source: 'web', audience: '=org/o1', runKind: 'deploy', controlId: 'c-1', token: 'c-1', pipeline: project },
		{ source: 'web', audience: '=org/o1', runKind: 'deploy', controlId: 'c-4', token: 'c-4', pipeline: project },
		{ source: 'web', audience: '=org/o1', runKind: 'dev', controlId: 'c-2', pipeline: project },
		{ source: 'logs', audience: '=org/o1', runKind: 'dev', controlId: 'c-8', pipeline: project },
		{ source: 'mail', audience: '=team/t1', runKind: 'deploy', controlId: 'c-3', pipeline: project },
		{ source: 'mail', audience: '=org/o1', runKind: 'deploy', controlId: 'c-5', pipeline: { project_id: 'other' } },
		{ source: 'feed', audience: '=org/o1', runKind: 'deploy', token: 'c-6', pipeline: project },
		{ source: 'hidden', audience: '=org/o1', runKind: 'deploy', controlId: 'c-7', pipeline: null },
	];
	assert.deepEqual(liveRunsOf(tasks, 'docs', '=org/o1'), {
		runningSources: { web: true, feed: true },
		runningControls: { web: 'c-1', feed: 'c-6' },
	});
});
