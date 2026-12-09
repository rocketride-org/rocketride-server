// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the restart offer a Play refused with
 * `TASK_ENV_CHANGED` shows: the code decides (never the text), the offer
 * names the pipeline and lists the variables the server names (its words
 * when an older server names none), and the restart goes on the live
 * control only. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { CHANGED_VARIABLES, changedNamesOf, isEnvChangedRefusal, playedSource, restartOfferOf, restartOfferText, restartSource, RESTART_TO_APPLY, TASK_ENV_CHANGED } from './envChanged';
import type { IRestartClient } from './envChanged';

// =============================================================================
// Fixtures
// =============================================================================

/** A refusal as the SDK throws it: an Error carrying the server's code and the names it lists (none from an older server). */
function refusal(code: string, message: string, names: string[] = []): Error & { code: string; names: string[] } {
	return Object.assign(new Error(message), { code, names });
}

/** A client that records its calls; `token` is what getTaskToken answers. */
function fakeClient(token: string | undefined): IRestartClient & { restarts: unknown[] } {
	const restarts: unknown[] = [];
	return {
		restarts,
		getTaskToken: async () => token,
		restart: async (options) => {
			restarts.push(options);
		},
	};
}

// =============================================================================
// Tests
// =============================================================================

describe('isEnvChangedRefusal', () => {
	it('is true for the code, whatever the message says', () => {
		assert.equal(isEnvChangedRefusal(refusal(TASK_ENV_CHANGED, 'reworded')), true);
	});

	it('is false for another code even when the text mentions the environment', () => {
		assert.equal(isEnvChangedRefusal(refusal('TASK_STOPPED', 'already running with other values of ROCKETRIDE_X')), false);
	});

	it('is false for values that carry no code', () => {
		assert.equal(isEnvChangedRefusal(new Error('TASK_ENV_CHANGED')), false);
		assert.equal(isEnvChangedRefusal('TASK_ENV_CHANGED'), false);
		assert.equal(isEnvChangedRefusal(null), false);
	});
});

describe('restartOfferOf', () => {
	it('offers Restart to apply, names the pipeline and lists the variables the server names', () => {
		const err = refusal(TASK_ENV_CHANGED, 'Task "x" is already running with other values of ROCKETRIDE_KEY, ROCKETRIDE_TONE: restart the task', ['ROCKETRIDE_KEY', 'ROCKETRIDE_TONE']);
		const offer = restartOfferOf(err, 'Doc Brain');
		assert.ok(offer);
		assert.equal(offer.confirmLabel, RESTART_TO_APPLY);
		assert.equal(offer.cancelLabel, 'Cancel');
		assert.match(offer.message, /^Doc Brain is already running with other environment values/);
		assert.match(offer.message, /starts again on its next request\.$/);
		assert.deepEqual(offer.names, ['ROCKETRIDE_KEY', 'ROCKETRIDE_TONE']);
		// With the list, the server's sentence would name them twice: it is not quoted
		assert.equal(offer.detail, '');
	});

	it('quotes the server words when it lists no names (a server that predates the list)', () => {
		const offer = restartOfferOf(refusal(TASK_ENV_CHANGED, ' Task "x" is already running with other values of ROCKETRIDE_KEY: restart the task '), 'Doc Brain');
		assert.ok(offer);
		assert.deepEqual(offer.names, []);
		assert.equal(offer.detail, 'Task "x" is already running with other values of ROCKETRIDE_KEY: restart the task');
	});

	it('says "This pipeline" when the name is unknown', () => {
		const offer = restartOfferOf(refusal(TASK_ENV_CHANGED, ''), '  ');
		assert.ok(offer);
		assert.match(offer.message, /^This pipeline is already running/);
		assert.equal(offer.detail, '');
	});

	it('reads the message and the names of a plain object that carries the code (an error that crossed the shell bus)', () => {
		const offer = restartOfferOf({ code: TASK_ENV_CHANGED, message: 'values of ROCKETRIDE_A differ' }, 'p');
		assert.equal(offer?.detail, 'values of ROCKETRIDE_A differ');
		const listed = restartOfferOf({ code: TASK_ENV_CHANGED, message: 'values of ROCKETRIDE_A differ', names: ['ROCKETRIDE_A'] }, 'p');
		assert.deepEqual(listed?.names, ['ROCKETRIDE_A']);
	});

	it('is null for any other refusal', () => {
		assert.equal(restartOfferOf(refusal('NODE_NOT_ENTITLED', 'no'), 'p'), null);
		assert.equal(restartOfferOf(new Error('boom'), 'p'), null);
	});
});

describe('changedNamesOf', () => {
	it('reads the SDK field, in the server order', () => {
		assert.deepEqual(changedNamesOf(refusal(TASK_ENV_CHANGED, 'm', ['ROCKETRIDE_B', 'ROCKETRIDE_A'])), ['ROCKETRIDE_B', 'ROCKETRIDE_A']);
	});

	it('reads the server packet an SDK that predates the field keeps', () => {
		const err = Object.assign(new Error('m'), { code: TASK_ENV_CHANGED, dapResult: { names: ['ROCKETRIDE_A'] } });
		assert.deepEqual(changedNamesOf(err), ['ROCKETRIDE_A']);
	});

	it('takes only names: non-strings and blanks are left out, anything but a list lists none', () => {
		assert.deepEqual(changedNamesOf({ names: ['ROCKETRIDE_A', 7, '', '  ', null] }), ['ROCKETRIDE_A']);
		assert.deepEqual(changedNamesOf({ names: 'ROCKETRIDE_A' }), []);
		assert.deepEqual(changedNamesOf({ names: [] }), []);
		assert.deepEqual(changedNamesOf(null), []);
		assert.deepEqual(changedNamesOf('TASK_ENV_CHANGED'), []);
	});
});

describe('restartOfferText', () => {
	it('names the listed variables after their heading', () => {
		const offer = restartOfferOf(refusal(TASK_ENV_CHANGED, 'sentence', ['ROCKETRIDE_KEY', 'ROCKETRIDE_TONE']), 'Doc Brain');
		assert.ok(offer);
		assert.equal(restartOfferText(offer), `${offer.message} ${CHANGED_VARIABLES}: ROCKETRIDE_KEY, ROCKETRIDE_TONE.`);
	});

	it('quotes the server words when it listed none, and is the message alone without them', () => {
		const quoted = restartOfferOf(refusal(TASK_ENV_CHANGED, 'values of ROCKETRIDE_A differ'), 'p');
		assert.ok(quoted);
		assert.equal(restartOfferText(quoted), `${quoted.message} values of ROCKETRIDE_A differ`);
		const bare = restartOfferOf(refusal(TASK_ENV_CHANGED, ''), 'p');
		assert.ok(bare);
		assert.equal(restartOfferText(bare), bare.message);
	});
});

describe('restartSource', () => {
	it('puts the pipeline on the live control', async () => {
		const client = fakeClient('ctl-1');
		const pipeline = { schema: 2, project_id: 'p', components: [] };
		assert.equal(await restartSource(client, 'p', 'chat_1', pipeline), true);
		assert.deepEqual(client.restarts, [{ token: 'ctl-1', projectId: 'p', source: 'chat_1', pipeline }]);
	});

	it('restarts nothing when no control runs', async () => {
		const client = fakeClient(undefined);
		assert.equal(await restartSource(client, 'p', 'chat_1', {}), false);
		assert.deepEqual(client.restarts, []);
	});

	it('lets a refused restart reach the caller', async () => {
		const client: IRestartClient = { getTaskToken: async () => 'ctl-1', restart: async () => Promise.reject(new Error('refused')) };
		await assert.rejects(() => restartSource(client, 'p', 's', {}), /refused/);
	});
});

describe('playedSource', () => {
	const source = (id: string) => ({ id, config: { mode: 'Source' } });
	const filter = (id: string) => ({ id, config: {} });

	it('is the source the Play named', () => {
		assert.equal(playedSource({ schema: 2, source: 'top', components: [source('chat_1')] }, 'webhook_1'), 'webhook_1');
	});

	it('is the pipeline source when the Play named none', () => {
		assert.equal(playedSource({ schema: 2, source: 'top', components: [source('chat_1')] }), 'top');
	});

	it('is the one component configured as a source when the pipeline names none', () => {
		assert.equal(playedSource({ schema: 2, components: [filter('llm_1'), source('chat_1')] }), 'chat_1');
	});

	it('resolves nothing, rather than an empty source, when no single source exists', () => {
		assert.equal(playedSource({ schema: 2, components: [filter('llm_1')] }), undefined);
		assert.equal(playedSource({ schema: 2, components: [source('a'), source('b')] }), undefined);
		assert.equal(playedSource({}, ''), undefined);
	});
});
