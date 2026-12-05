// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

// =============================================================================
// Unit tests: a developer's own Play.
//
// The Builder's Play names the run under the developer's own id by going
// through the shell's shared client (no app id). An organization with no
// developer id cannot Play: it is offered the registration, and nothing
// starts.
//
// Run via `shared:test` (node --import tsx --test), matching the package convention.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { play, playClientOf } from './playClient';

const APP = { name: 'the app client (stamped rocketride.pipeBuilder)' };
const SHARED = { name: 'the shared client (no app id)' };

/** A Play request whose start records the client it was given. */
function request(developerId: string | null | undefined, canRegister: boolean | undefined = true) {
	const started: Array<typeof APP> = [];
	return {
		started,
		request: {
			appClient: APP,
			sharedClient: SHARED,
			developerId,
			pipelineName: 'My Pipe',
			canRegister,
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
	assert.deepEqual(await play(req), { started: 'running' });
	assert.deepEqual(started, [SHARED]);
});

test('play: an account with NO developer id is offered the registration, and nothing starts', async () => {
	const { request: req, started } = request('');
	const outcome = await play(req);
	assert.equal(outcome.offer?.title, 'Register a developer id');
	assert.match(outcome.offer?.message ?? '', /^My Pipe cannot run yet/);
	assert.deepEqual(started, []);
});

test('play: a member of such an organization is told who registers it, and nothing starts', async () => {
	const { request: req, started } = request('', false);
	const outcome = await play(req);
	assert.equal(outcome.offer?.canRegister, false);
	assert.equal(outcome.offer?.confirmLabel, 'OK');
	assert.deepEqual(started, []);
});

test('play: when the host cannot tell, the server decides, and its refusal is the same offer', async () => {
	const refusal = Object.assign(new Error('Running a pipeline requires a registered developer id'), { code: 'TASK_INVALID_ARGUMENT', field: 'developerId', dapResult: { requires: 'developerId' } });
	for (const unknown of [undefined, null]) {
		const outcome = await play({ ...request(unknown).request, start: async () => Promise.reject(refusal) });
		assert.equal(outcome.offer?.title, 'Register a developer id');
	}
});

test('play: any other failure is thrown as it came, for the host to show', async () => {
	const boom = new Error('the engine did not start');
	await assert.rejects(play({ ...request('acme').request, start: async () => Promise.reject(boom) }), (err) => err === boom);
});
