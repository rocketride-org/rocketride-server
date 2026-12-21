// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the deployment drawer's Stop: it acts on the run the
 * drawer loaded with, by that run's control id, and never on a run that
 * started on the same source while the confirmation was open (a schedule
 * firing, a Run now). Which run that is, is the server's lookup for the row's
 * teamId: your own run on that place first, then the scheduled one, never
 * another member's call. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import { ConnectionManager } from 'shell';

import { STOP_OTHERS_RUN, STOP_REFUSED, deploymentActions, fetchDeployment, stopTargetOf } from './deployOps';
import { liveRunsOf } from './deployMapping';

/** The stub's connection, restored after each test. */
const stubbed = ConnectionManager as unknown as { getInstance: () => unknown };
const original = stubbed.getInstance;
afterEach(() => {
	stubbed.getInstance = original;
});

/** A refusal as the client raises it: the server's sentence and its code. */
function refusal(code: string, message: string): Error {
	return Object.assign(new Error(message), { code });
}

/**
 * Installs a connected client.
 *
 * @param client - The client's methods the code under test calls.
 */
function connect(client: Record<string, unknown>): void {
	const bus = { getClient: () => client, isConnected: () => true, getAccountInfo: () => undefined, getCachedServices: () => null };
	stubbed.getInstance = () => bus;
}

/** The organization row of pipe 'docs', its source 'web' live; the version and history calls answer empty. */
const ORG = '=org/o1';
const PROJECT = { project_id: 'docs' };
const deploy = {
	get: async () => ({ teamId: ORG, rung: 'org', state: 'enabled', schedules: {} }),
	artifact: async () => ({ components: [{ id: 'web', name: 'Web', config: { mode: 'Source' } }] }),
	history: async () => ({ rows: [] }),
	versions: async () => ({ rows: [] }),
	preview: async () => ({ valid: false }),
};

test('Stop terminates the run that was shown, never the run live at confirmation', async () => {
	// The drawer showed c-shown; it ended and a scheduled run c-successor started before the confirmation
	const terminated: string[] = [];
	const lookups: unknown[] = [];
	connect({
		getTaskToken: async (options: unknown) => (lookups.push(options), 'c-successor'),
		terminate: async (token: string) => void terminated.push(token),
	});
	await deploymentActions.stopSource('c-shown');
	assert.deepEqual(terminated, ['c-shown']);
	assert.deepEqual(lookups, []);
});

test('on the organization row an admin stops the scheduled run, not an older call of another member', async () => {
	// Member X called at 10:00 (c-x, listed first), the schedule fired at 10:05 (c-sched); the server's lookup answers c-sched
	const lookups: unknown[] = [];
	connect({
		deploy,
		call: async () => ({
			tasks: [
				{ source: 'web', audience: ORG, runKind: 'deploy', controlId: 'c-x', token: 'c-x', pipeline: PROJECT },
				{ source: 'web', audience: ORG, runKind: 'deploy', controlId: 'c-sched', token: 'c-sched', pipeline: PROJECT },
			],
		}),
		getTaskToken: async (options: unknown) => (lookups.push(options), 'c-sched'),
	});
	const loaded = await fetchDeployment('docs', ORG, 'web');
	assert.deepEqual(loaded.runningControls, { web: 'c-sched' });
	assert.equal(loaded.stopNote, undefined);
	assert.deepEqual(lookups, [{ projectId: 'docs', source: 'web', teamId: ORG }]);
});

test("a source whose only live run is another member's call offers no Stop and says whose it is", async () => {
	connect({
		deploy,
		call: async () => ({ tasks: [{ source: 'web', audience: ORG, runKind: 'deploy', controlId: 'c-x', token: 'c-x', pipeline: PROJECT }] }),
		getTaskToken: async () => {
			throw refusal('TASK_NOT_REGISTERED', "Your pipeline is not running ('docs.web'; tried org)");
		},
	});
	const loaded = await fetchDeployment('docs', ORG, 'web');
	assert.deepEqual(loaded.runningSources, { web: true });
	assert.deepEqual(loaded.runningControls, {});
	assert.equal(loaded.stopNote, STOP_OTHERS_RUN);
	assert.match(STOP_OTHERS_RUN, /another member's call/);
});

test('the lookup failing for another reason offers no Stop and names the reason', async () => {
	const target = await stopTargetOf(
		{
			getTaskToken: async () => {
				throw new Error('Not connected to server');
			},
		} as never,
		'docs',
		ORG,
		'web'
	);
	assert.deepEqual(target, { note: 'Stop is not offered: Not connected to server' });
});

test('a refused Stop says in plain words that nothing was stopped', async () => {
	connect({
		terminate: async () => {
			throw refusal('TASK_PERMISSION_DENIED', 'Access denied: not your control, or it no longer exists');
		},
	});
	await assert.rejects(deploymentActions.stopSource('c-shown'), { message: STOP_REFUSED });
	assert.match(STOP_REFUSED, /nothing was stopped/);
	// Any other failure keeps its own message
	connect({
		terminate: async () => {
			throw new Error('connection lost');
		},
	});
	await assert.rejects(deploymentActions.stopSource('c-shown'), { message: 'connection lost' });
});

test('a source counts as live only for a deploy run of this deployment', () => {
	const tasks = [
		{ source: 'web', audience: ORG, runKind: 'deploy', pipeline: PROJECT },
		{ source: 'logs', audience: ORG, runKind: 'dev', pipeline: PROJECT },
		{ source: 'mail', audience: '=team/t1', runKind: 'deploy', pipeline: PROJECT },
		{ source: 'mail', audience: ORG, runKind: 'deploy', pipeline: { project_id: 'other' } },
		{ source: 'hidden', audience: ORG, runKind: 'deploy', pipeline: null },
	];
	assert.deepEqual(liveRunsOf(tasks, 'docs', ORG), { web: true });
});
