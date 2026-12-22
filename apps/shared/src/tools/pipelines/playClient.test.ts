// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

// =============================================================================
// Unit tests: a developer's own Play.
//
// The Builder's Play names the run under the developer's own id by going
// through the shell's shared client (no app id). An organization with no
// developer id cannot Play: it fails with the one sentence that says where
// the id is registered, and nothing starts. Play asks for an isolated run:
// `withIsolation` adds `--isolated` to the args it sends, once.
//
// Run via `shared:test` (node --import tsx --test), matching the package convention.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { DEVELOPER_REQUIRED_MESSAGE } from './developerRequired';
import { ISOLATED_ARG, play, playClientOf, withIsolation } from './playClient';

const APP = { name: 'the app client (stamped rocketride.pipeBuilder)' };
const SHARED = { name: 'the shared client (no app id)' };

/** A Play request whose start records the client it was given. */
function request(developerId: string | null | undefined) {
	const started: Array<typeof APP> = [];
	return {
		started,
		request: {
			appClient: APP,
			sharedClient: SHARED,
			developerId,
			start: async (client: typeof APP) => {
				started.push(client);
				return 'running';
			},
		},
	};
}

test('playClientOf: the shared client, whatever the account; the app client only where the shell has no shared one', () => {
	assert.equal(playClientOf(APP, SHARED), SHARED);
	assert.equal(playClientOf(APP, null), APP);
	assert.equal(playClientOf(APP, undefined), APP);
});

test("play: an account with a developer id runs under it, through the shared client", async () => {
	const { request: req, started } = request('acme');
	assert.equal(await play(req), 'running');
	assert.deepEqual(started, [SHARED]);
});

test('play: an account with NO developer id fails with the sentence that says where it is registered, and nothing starts', async () => {
	const { request: req, started } = request('');
	await assert.rejects(play(req), (err) => err instanceof Error && err.message === DEVELOPER_REQUIRED_MESSAGE);
	assert.deepEqual(started, []);
});

test('play: when the host cannot tell, the server decides, and its refusal is the same sentence', async () => {
	const refusal = Object.assign(new Error('Running a pipeline requires a registered developer id'), { code: 'TASK_INVALID_ARGUMENT', field: 'developerId', dapResult: { requires: 'developerId' } });
	for (const unknown of [undefined, null]) {
		await assert.rejects(play({ ...request(unknown).request, start: async () => Promise.reject(refusal) }), (err) => err instanceof Error && err.message === DEVELOPER_REQUIRED_MESSAGE);
	}
});

test('play: any other failure is thrown as it came, for the host to show', async () => {
	const boom = new Error('the engine did not start');
	await assert.rejects(play({ ...request('acme').request, start: async () => Promise.reject(boom) }), (err) => err === boom);
});

test('withIsolation: the flag is the engine argument --isolated', () => {
	assert.equal(ISOLATED_ARG, '--isolated');
});

test('withIsolation: no args, or none at all, is the flag alone', () => {
	assert.deepEqual(withIsolation(), ['--isolated']);
	assert.deepEqual(withIsolation(undefined), ['--isolated']);
	assert.deepEqual(withIsolation([]), ['--isolated']);
});

test('withIsolation: the existing args are kept in their order, the flag after them', () => {
	assert.deepEqual(withIsolation(['--path=C:\\Program Files\\x', '--trace=debugOut']), ['--path=C:\\Program Files\\x', '--trace=debugOut', '--isolated']);
});

test('withIsolation: the flag is added once, never twice, wherever it already stands', () => {
	assert.deepEqual(withIsolation(['--isolated']), ['--isolated']);
	assert.deepEqual(withIsolation(['--isolated', '--trace=debugOut']), ['--isolated', '--trace=debugOut']);
	assert.deepEqual(withIsolation(withIsolation(['--trace=debugOut'])), ['--trace=debugOut', '--isolated']);
});

test('withIsolation: the input is not changed, and the answer is a new array', () => {
	const sent = ['--trace=debugOut'];
	const out = withIsolation(sent);
	assert.deepEqual(sent, ['--trace=debugOut']);
	assert.notEqual(out, sent);
	const already = ['--isolated'];
	assert.notEqual(withIsolation(already), already);
});
