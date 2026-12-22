// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// A RUN REFUSED FOR ITS CONNECTIONS — where the extension host sends it
// =============================================================================
//
// A Play from the pipeline editor hands the refusal to the editor's webview,
// which shows the "Connections required" dialog and the connection pane: the
// host answers the run op with the refusal as plain data (a rejection would
// cross the bridge as its message only). A run with no editor open (the file
// tree's Run) shows the native toast, with "Open pipeline".
// =============================================================================

import test from 'node:test';
import assert from 'node:assert/strict';

import { RUN_ANSWER_TIMEOUT_MS, answerOutlivesWait, fileRunToastOf, playRefusalOf } from '../shared/util/runRefusal';

const NOT_FOUND = { node: 'read_orders', type: 'mysql', label: 'MySQL', name: 'Sales DB', reason: 'name_not_found', text: 'no MySQL connection called "Sales DB" is available to you' };
const NO_NAME = { node: 'summarize', type: 'openai', label: 'OpenAI', reason: 'no_connection_name', text: 'has no connection yet: pick one in its settings, or add one' };

/** A refusal as the SDK throws it: an Error carrying the server's code, its nodes and its packet. */
function refused(): Error {
	return Object.assign(new Error('Order summary cannot start: "read_orders" (mysql: ...)'), {
		code: 'TASK_AUTH_REQUIRED',
		missing: [NOT_FOUND, NO_NAME],
		dapResult: { message: 'raw', missing: [NOT_FOUND, NO_NAME], helper: () => undefined },
	});
}

test('a Play refused for its connections answers the editor with the refusal, as plain data the bridge can carry', () => {
	const answer = playRefusalOf(refused());
	assert.deepEqual(answer, {
		refusal: {
			code: 'TASK_AUTH_REQUIRED',
			message: 'Order summary cannot start: "read_orders" (mysql: ...)',
			missing: [NOT_FOUND, NO_NAME],
		},
	});
	assert.deepEqual(structuredClone(answer), answer, 'nothing in the answer is lost on the way to the webview');
});

test('a Play refused for consent hands the editor the question too, so its dialog can ask it', () => {
	const consent = {
		subject: { kind: 'pipeline', publisherOrgId: 'org-2', publisher: 'Steak company', name: 'Steak company info', version: 3 },
		uses: [{ node: 'llm_1', title: 'Answer', type: 'openai', label: 'OpenAI', name: 'OpenAI', level: 'user', connectionId: 'c-1', settings: { model: ['gpt-5'] }, platformNode: true, answerable: true, granted: false }],
	};
	const asked = { node: 'llm_1', type: 'openai', label: 'OpenAI', name: 'OpenAI', reason: 'consent_needed', text: 'needs your consent' };
	const err = Object.assign(new Error('"Steak company info" needs your consent'), { code: 'TASK_AUTH_REQUIRED', missing: [asked], consent });
	const answer = playRefusalOf(err);
	assert.deepEqual(answer?.refusal.consent, consent);
	assert.deepEqual(structuredClone(answer), answer, 'the question crosses the bridge whole');
});

test('any other refusal is not handed to the editor: the host reports it as before', () => {
	assert.equal(playRefusalOf(new Error('boom')), null);
	assert.equal(playRefusalOf(Object.assign(new Error('no'), { code: 'TASK_NOT_REGISTERED' })), null);
});

test('a run with no editor open shows the toast: the sentence and "Open pipeline"', () => {
	assert.deepEqual(fileRunToastOf(refused(), 'Order summary'), {
		text: '"Order summary" cannot start: 2 nodes have no connection they may use.',
		action: 'Open pipeline',
	});
	assert.equal(fileRunToastOf(new Error('boom'), 'Order summary'), null);
});

test('an answer the editor stopped waiting for is said by the host; one it still waits for is not', () => {
	assert.equal(answerOutlivesWait(1_000, 1_000 + RUN_ANSWER_TIMEOUT_MS - 1), false);
	assert.equal(answerOutlivesWait(1_000, 1_000 + RUN_ANSWER_TIMEOUT_MS), true);
	assert.equal(answerOutlivesWait(1_000, 1_000 + 2 * RUN_ANSWER_TIMEOUT_MS), true);
});
