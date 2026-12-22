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

import { STOP_OTHERS_RUN, STOP_OWN_SENT_RUN, STOP_REFUSED, deploymentActions, fetchDeployment, stopTargetOf } from './deployOps';
import { liveControlsOf, liveRunsOf } from './deployMapping';
import { drawerLoader } from './drawerState';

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

test("a run of yours that has just ended offers no Stop while another member's call is live", async () => {
	// Your call c-mine ended a minute ago and stays registered for a few more; member X's call c-x is live.
	// The lookup answers the ended c-mine, as the server's lookup does until it forgets it
	const lookups: unknown[] = [];
	connect({
		deploy,
		call: async () => ({ tasks: [{ source: 'web', audience: ORG, runKind: 'deploy', controlId: 'c-x', token: 'c-x', pipeline: PROJECT }] }),
		getTaskToken: async (options: unknown) => (lookups.push(options), 'c-mine'),
	});
	const loaded = await fetchDeployment('docs', ORG, 'web');
	assert.equal(lookups.length, 1);
	assert.deepEqual(loaded.runningSources, { web: true });
	assert.deepEqual(loaded.runningControls, {});
	assert.equal(loaded.stopNote, STOP_OTHERS_RUN);
	assert.match(STOP_OTHERS_RUN, /or it has just ended/);
});

test('the lookup is taken only when it names one of the live runs the task list showed for that source', async () => {
	// c-mail is live on another source of the same row; c-dev is a dev run on web; c-mine has ended
	const rows = [
		{ source: 'mail', audience: ORG, runKind: 'deploy', controlId: 'c-mail', pipeline: PROJECT },
		{ source: 'web', audience: ORG, runKind: 'dev', controlId: 'c-dev', pipeline: PROJECT },
		{ source: 'web', audience: ORG, runKind: 'deploy', controlId: 'c-sched', pipeline: PROJECT },
	];
	const lookup = (controlId: string) => stopTargetOf({ getTaskToken: async () => controlId } as never, 'docs', ORG, 'web', liveControlsOf(rows, 'docs', ORG, 'web'));
	assert.deepEqual(await lookup('c-sched'), { controlId: 'c-sched' });
	for (const ended of ['c-mine', 'c-mail', 'c-dev']) assert.deepEqual(await lookup(ended), { note: STOP_OTHERS_RUN });
});

test('on your personal row, your own Builder run beside the scheduled one offers no Stop and says to stop it first', async () => {
	// A pipeline you send runs on @me as your personal deployment's runs do, and answers the lookup first (c-play).
	// The scheduled run c-sched is the row's live run; c-play is a dev run, which the row's live runs leave out
	const ME = '=user/u1';
	const rows = [
		{ source: 'web', audience: '', runKind: 'dev', controlId: 'c-play', pipeline: PROJECT },
		{ source: 'web', audience: ME, runKind: 'deploy', controlId: 'c-sched', pipeline: PROJECT },
	];
	const lookup = (controlId: string) => stopTargetOf({ getTaskToken: async () => controlId } as never, 'docs', ME, 'web', liveControlsOf(rows, 'docs', ME, 'web'));
	assert.deepEqual(await lookup('c-play'), { note: STOP_OWN_SENT_RUN });
	assert.match(STOP_OWN_SENT_RUN, /your own run of this pipeline from the Builder/);
	// With the Builder run stopped the lookup answers the scheduled run, and Stop takes it
	assert.deepEqual(await lookup('c-sched'), { controlId: 'c-sched' });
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
		'web',
		['c-sched']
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

test("on a team's row the lookup asks for that row's run, by the row's teamId", async () => {
	const TEAM = '=team/t1';
	const lookups: unknown[] = [];
	connect({
		deploy: { ...deploy, get: async () => ({ teamId: TEAM, rung: 'team', state: 'enabled', schedules: {} }) },
		call: async () => ({ tasks: [{ source: 'web', audience: TEAM, runKind: 'deploy', controlId: 'c-team', pipeline: PROJECT }] }),
		getTaskToken: async (options: unknown) => (lookups.push(options), 'c-team'),
	});
	const loaded = await fetchDeployment('docs', TEAM, 'web');
	assert.deepEqual(lookups, [{ projectId: 'docs', source: 'web', teamId: TEAM }]);
	assert.deepEqual(loaded.runningControls, { web: 'c-team' });
});

test("a lookup refused for want of a right reads as another member's call too", async () => {
	connect({
		deploy,
		call: async () => ({ tasks: [{ source: 'web', audience: ORG, runKind: 'deploy', pipeline: PROJECT }] }),
		getTaskToken: async () => {
			throw refusal('TASK_PERMISSION_DENIED', 'Access denied');
		},
	});
	const loaded = await fetchDeployment('docs', ORG, 'web');
	assert.deepEqual(loaded.runningControls, {});
	assert.equal(loaded.stopNote, STOP_OTHERS_RUN);
});

test('a source that is not live asks no lookup and offers no Stop', async () => {
	const lookups: unknown[] = [];
	connect({
		deploy,
		// web has only a dev run, and another source is live
		call: async () => ({
			tasks: [
				{ source: 'web', audience: ORG, runKind: 'dev', pipeline: PROJECT },
				{ source: 'mail', audience: ORG, runKind: 'deploy', pipeline: PROJECT },
			],
		}),
		getTaskToken: async (options: unknown) => (lookups.push(options), 'c-any'),
	});
	const loaded = await fetchDeployment('docs', ORG, 'web');
	assert.deepEqual(lookups, []);
	assert.deepEqual(loaded.runningControls, {});
	assert.equal(loaded.stopNote, undefined);
});

/** A promise and the function that settles it. */
function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
	let resolve!: (value: T) => void;
	const promise = new Promise<T>((r) => (resolve = r));
	return { promise, resolve };
}

test('a slow earlier load that lands last does not replace the newer one', async () => {
	const answers = [deferred<string>(), deferred<string>()];
	let calls = 0;
	const applied: string[] = [];
	const load = drawerLoader(
		() => answers[calls++].promise,
		() => true,
		(payload) => applied.push(payload),
		() => {}
	);
	load(ORG, 'web');
	load(ORG, 'web');
	answers[1].resolve('newer: c-sched');
	await new Promise((r) => setImmediate(r));
	answers[0].resolve('older: c-ended');
	await new Promise((r) => setImmediate(r));
	assert.deepEqual(applied, ['newer: c-sched']);
});

test('a load of a record that is no longer open is not applied', async () => {
	const applied: string[] = [];
	const failed: string[] = [];
	const load = drawerLoader(
		async (teamId) => (teamId === 'bad' ? Promise.reject(new Error('gone')) : `record of ${teamId}`),
		(teamId) => teamId !== '=team/closed',
		(payload) => applied.push(payload),
		(message) => failed.push(message)
	);
	load('=team/closed', 'web');
	await new Promise((r) => setImmediate(r));
	load(ORG, 'web');
	await new Promise((r) => setImmediate(r));
	load('bad', 'web');
	await new Promise((r) => setImmediate(r));
	assert.deepEqual(applied, [`record of ${ORG}`]);
	assert.deepEqual(failed, ['gone']);
});

test('a load whose record is closed while it is on its way is not applied', async () => {
	// The drawer was open when the load began and is closed before the answer lands; no other load began
	const answer = deferred<string>();
	let open = true;
	const applied: string[] = [];
	const failed: string[] = [];
	const load = drawerLoader(
		() => answer.promise,
		() => open,
		(payload) => applied.push(payload),
		(message) => failed.push(message)
	);
	load(ORG, 'web');
	open = false;
	answer.resolve('record of the closed drawer');
	await new Promise((r) => setImmediate(r));
	assert.deepEqual(applied, []);
	assert.deepEqual(failed, []);
});

test("a reload of a record closed meanwhile does not hold back the open record's load", async () => {
	// Stop on drawer A was pending when drawer B opened; A's reload after the Stop comes after B's load began
	const answers: Record<string, ReturnType<typeof deferred<string>>> = { '=team/a': deferred<string>(), '=team/b': deferred<string>() };
	const fetched: string[] = [];
	const applied: string[] = [];
	const load = drawerLoader(
		(teamId) => (fetched.push(teamId), answers[teamId].promise),
		(teamId) => teamId === '=team/b',
		(payload) => applied.push(payload),
		() => {}
	);
	load('=team/b', 'web');
	load('=team/a', 'web');
	answers['=team/a'].resolve('record of A');
	answers['=team/b'].resolve('record of B');
	await new Promise((r) => setImmediate(r));
	assert.deepEqual(applied, ['record of B']);
	assert.deepEqual(fetched, ['=team/b']);
});
