// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What a failed request says in its bubble (core/refusal.ts): the sentence,
 * and for a request refused for its connections, one line per node with the
 * action that opens the connection screen; for a request whose uses wait for
 * their owner's answer, the one button that opens the consent dialog and the
 * request sent again once it allowed them.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { ChatMessage } from 'shell';
import { BODY_ANSWER, BODY_UPLOAD } from '../src/core/model';
import type { AnswerBodyData } from '../src/core/model';
import { consentActionOf, failureSentence, refusalLines, resendAfterConsent } from '../src/core/refusal';
import * as refusalModule from '../src/core/refusal';
import { askOnOpen, failureOf } from '../src/core/send';
import * as sendModule from '../src/core/send';

/** A refusal as the SDK throws it: the server's code and the nodes it names. */
function refusal(missing: unknown[]): Error {
	return Object.assign(new Error('"llm_1" (anthropic: has no connection yet: pick one in its settings, or add one)'), { code: 'TASK_AUTH_REQUIRED', missing });
}

const NOT_FOUND = { node: 'read_orders', type: 'mysql', label: 'MySQL', name: 'Sales DB', reason: 'name_not_found', text: 'no MySQL connection called "Sales DB" is available to you' };
const DISABLED_MINE = { node: 'summarize', type: 'openai', label: 'OpenAI', name: 'GPT', reason: 'connection_disabled', level: 'user', credentialId: 'c-1', text: 'GPT (yours) is disabled' };
const NOT_ALLOWED_TEAM = { node: 'answer', type: 'anthropic', label: 'Anthropic', name: 'Claude', reason: 'not_allowed', level: 'team', credentialId: 'c-2', text: 'Claude (your team\'s) does not allow model "claude-opus-4-6"' };
const SIGN_IN_UNSEEN = { node: 'mail', type: 'google', label: 'Google', name: 'Google', reason: 'sign_in_needed', level: 'org', text: 'Google (the organization\'s) needs signing in again' };
const NO_NAME = { node: 'embed', type: 'openai', label: 'OpenAI', reason: 'no_connection_name', text: 'has no connection yet: pick one in its settings, or add one' };

test('a refusal keeps the nodes it names, each as the server sent it', () => {
	assert.deepEqual(failureOf(refusal([NOT_FOUND, DISABLED_MINE, { node: 'broken' }])).missing, [NOT_FOUND, DISABLED_MINE]);
	assert.equal('missing' in failureOf(new Error('boom')), false);
	// A field the bubble does not read yet rides along: an app's pipeline file
	const inApp = { ...NOT_FOUND, pipe: 'orders.pipe' };
	assert.deepEqual(failureOf(refusal([inApp])).missing, [inApp]);
});

test('a node is named by the title the server gives, by its id only when there is none', () => {
	const titled = { ...NOT_FOUND, title: 'Read orders' };
	assert.deepEqual(failureOf(refusal([titled])).missing, [titled]);
	const lines = refusalLines({ code: 'TASK_AUTH_REQUIRED', missing: failureOf(refusal([titled, DISABLED_MINE])).missing }, new Set(['c-1']));
	assert.deepEqual(
		lines.map((line) => (line as { title?: string }).title),
		['Read orders', 'summarize'],
	);
});

test("a node whose title is its connection type's label is named once, then 'connection'", () => {
	const mistral = { node: 'llm_1', title: 'Mistral AI', type: 'mistral', label: 'Mistral AI', name: 'Mistral AI', reason: 'name_not_found', text: 'no Mistral AI connection called "Mistral AI" is available to you' };
	const [line] = refusalLines({ code: 'TASK_AUTH_REQUIRED', missing: [mistral] }, new Set());
	assert.equal((line as { after?: unknown }).after, ' connection');
});

test('a refused request says the agent could not answer, without the message the lines repeat', () => {
	assert.equal(failureSentence({ code: 'TASK_AUTH_REQUIRED', error: 'x', missing: [NOT_FOUND] }, 'Order summary'), 'Order summary could not answer:');
	assert.equal(failureSentence({ code: 'OTHER', error: 'boom' }, 'Order summary'), "Order summary couldn't answer: boom");
});

test('each node gets its sentence and one button by the reason: Add for a name not found, Edit for one the person may edit, View for another', () => {
	const lines = refusalLines({ code: 'TASK_AUTH_REQUIRED', missing: [NOT_FOUND, DISABLED_MINE, NOT_ALLOWED_TEAM] }, new Set(['c-1']));
	assert.deepEqual(lines, [
		{ node: 'read_orders', title: 'read_orders', label: 'MySQL', after: ' · MySQL', sentence: 'No MySQL connection called "Sales DB" is available to you.', action: { label: 'Add connection…', request: { mode: 'add', type: 'mysql', name: 'Sales DB' } } },
		{ node: 'summarize', title: 'summarize', label: 'OpenAI', after: ' · OpenAI', sentence: 'GPT (yours) is disabled.', action: { label: 'Edit connection', request: { mode: 'edit', connectionId: 'c-1' } } },
		{ node: 'answer', title: 'answer', label: 'Anthropic', after: ' · Anthropic', sentence: 'Claude (your team\'s) does not allow model "claude-opus-4-6".', action: { label: 'View connection', request: { mode: 'view', connectionId: 'c-2' } } },
	]);
});

test('a connection the person cannot see is overridden with their own: Add connection with its name', () => {
	const lines = refusalLines({ code: 'TASK_AUTH_REQUIRED', missing: [SIGN_IN_UNSEEN] }, new Set());
	assert.deepEqual(lines, [{ node: 'mail', title: 'mail', label: 'Google', after: ' · Google', sentence: 'Google (the organization\'s) needs signing in again.', action: { label: 'Add connection…', request: { mode: 'add', type: 'google', name: 'Google' } } }]);
});

test('a node that names no connection has its sentence and no button: its fix is in the pipeline', () => {
	const lines = refusalLines({ code: 'TASK_AUTH_REQUIRED', missing: [NO_NAME] }, new Set());
	assert.deepEqual(lines, [{ node: 'embed', title: 'embed', label: 'OpenAI', after: ' · OpenAI', sentence: 'Has no connection yet: pick one in its settings, or add one.', action: null }]);
});

test('any other failure shows no lines', () => {
	assert.deepEqual(refusalLines({ code: 'OUT_OF_CREDITS', missing: [NOT_FOUND] }, new Set()), []);
	assert.deepEqual(refusalLines({ code: 'TASK_AUTH_REQUIRED' }, new Set()), []);
});

// =============================================================================
// CONSENT
// =============================================================================

/** A use of the person's own connection that waits for their answer. */
const CONSENT_NEEDED = { node: 'answer', type: 'anthropic', label: 'Anthropic', name: 'Claude', reason: 'consent_needed', level: 'user', text: 'Claude (yours) has not been allowed for this agent' };

/** The question the refusal carries beside its consent entry. */
const QUESTION = {
	subject: { kind: 'pipeline', publisherOrgId: 'o-acme', publisher: 'acme', name: 'acme.steak', version: 4 },
	uses: [{ node: 'answer', type: 'anthropic', label: 'Anthropic', name: 'Claude', level: 'user', connectionId: 'c-9', settings: { model: 'claude-sonnet-4-6' }, platformNode: true, answerable: true, granted: false }],
} as const;

/** A request whose refusal names only uses that wait for an answer, as the answer stores it. */
const CONSENT_ONLY = { code: 'TASK_AUTH_REQUIRED', error: 'x', missing: [CONSENT_NEEDED], consent: QUESTION } as unknown as AnswerBodyData;

test('a failure keeps the question a consent refusal carries, as plain data', () => {
	const failure = failureOf(Object.assign(new Error('refused'), { code: 'TASK_AUTH_REQUIRED', missing: [CONSENT_NEEDED], consent: QUESTION }));
	assert.deepEqual(failure, { message: 'refused', code: 'TASK_AUTH_REQUIRED', missing: [CONSENT_NEEDED], consent: QUESTION });
	assert.equal('consent' in failureOf(refusal([NOT_FOUND])), false, 'a refusal with no question keeps none');
});

test('a failure keeps what each use of the question says beyond the answer: the settings granted before and a request that waits', () => {
	const widened = { ...QUESTION.uses[0], grantedSettings: { model: 'claude-haiku-4-5' } };
	const asked = { ...QUESTION.uses[0], node: 'read', level: 'team', answerable: false, requested: { at: '2026-12-21T07:18:22Z', of: 'team' } };
	const question = { subject: QUESTION.subject, uses: [widened, asked] };
	const failure = failureOf(Object.assign(new Error('refused'), { code: 'TASK_AUTH_REQUIRED', missing: [CONSENT_NEEDED], consent: question }));
	assert.deepEqual(failure.consent, question);
});

test('a consent-only refusal says the agent cannot answer until its connections are allowed, offers one button and draws no connection lines', () => {
	assert.equal(failureSentence(CONSENT_ONLY, 'Steak company info'), 'Steak company info cannot answer until 1 connection is allowed for it.');
	assert.deepEqual(consentActionOf(CONSENT_ONLY), { label: 'Review and allow…', question: QUESTION });
	assert.deepEqual(refusalLines(CONSENT_ONLY, new Set()), []);
});

test('a refusal that also names a connection problem keeps its connection lines and offers no consent button', () => {
	const mixed = { code: 'TASK_AUTH_REQUIRED', error: 'x', missing: [NOT_FOUND, CONSENT_NEEDED], consent: QUESTION } as unknown as AnswerBodyData;
	assert.equal(failureSentence(mixed, 'Order summary'), 'Order summary could not answer:');
	assert.deepEqual(
		refusalLines(mixed, new Set()).map((line) => line.node),
		['read_orders'],
		'the use that waits for an answer is no connection line'
	);
	assert.equal(consentActionOf(mixed), null);
	assert.equal(consentActionOf({ code: 'OUT_OF_CREDITS', missing: [] } as AnswerBodyData), null);
});

test('after the dialog allows, the request the answer is for is sent again; after it is cancelled nothing is', () => {
	const row = (id: number, sender: 'user' | 'bot', text: string, body?: ChatMessage['body']): ChatMessage => ({ id, sender, text, timestamp: '', ...(body ? { body } : {}) });
	const failed = { kind: BODY_ANSWER, data: CONSENT_ONLY };
	const rows = [row(1, 'user', 'Who sells the most steak?'), row(2, 'bot', '', failed), row(3, 'user', 'menu.pdf', { kind: BODY_UPLOAD, data: { files: [] } }), row(4, 'bot', '', failed)];
	assert.deepEqual(resendAfterConsent(true, rows, 2), { kind: 'text', text: 'Who sells the most steak?' });
	assert.deepEqual(resendAfterConsent(true, rows, 4), { kind: 'files', uploadId: 3 });
	assert.equal(resendAfterConsent(false, rows, 2), null, 'Cancel sends nothing');
	assert.equal(resendAfterConsent(true, rows, 9), null, 'an answer no longer shown sends nothing');
});

test('a connection added or fixed from a refused answer’s line sends that answer’s question again, once it is the newest answer', () => {
	const row = (id: number, sender: 'user' | 'bot', text: string, body?: ChatMessage['body']): ChatMessage => ({ id, sender, text, timestamp: '', ...(body ? { body } : {}) });
	const refused = { kind: BODY_ANSWER, data: { code: 'TASK_AUTH_REQUIRED', error: 'x', missing: [NOT_FOUND] } as unknown as AnswerBodyData };
	const rows = [row(1, 'user', 'Hello'), row(2, 'bot', '', refused)];
	// Read loosely, so a missing function fails this assertion rather than the import
	const resend = (refusalModule as Record<string, unknown>).resendAfterPaneSave as ((rows: ChatMessage[], answerId: number | null) => unknown) | undefined;
	assert.deepEqual(resend?.(rows, 2), { kind: 'text', text: 'Hello' });
	assert.equal(resend?.(rows, null), null, 'a screen opened from elsewhere sends nothing');
	assert.equal(resend?.([...rows, row(3, 'user', 'Again'), row(4, 'bot', '', refused)], 2), null, 'the person asked again since: the older question is not sent');
});

test('after the dialog asked on opening allows, a question sent meanwhile and refused for consent is sent again; nothing else is', () => {
	const row = (id: number, sender: 'user' | 'bot', text: string, body?: ChatMessage['body']): ChatMessage => ({ id, sender, text, timestamp: '', ...(body ? { body } : {}) });
	const refused = { kind: BODY_ANSWER, data: CONSENT_ONLY };
	const answered = { kind: BODY_ANSWER, data: { state: 'done', startedAt: 1, thinking: [] } };
	assert.deepEqual(resendAfterConsent(true, [row(1, 'user', 'Who sells the most steak?'), row(2, 'bot', '', refused)], null), { kind: 'text', text: 'Who sells the most steak?' });
	assert.equal(resendAfterConsent(true, [row(1, 'user', 'Hi'), row(2, 'bot', 'Hello', answered)], null), null, 'an answer that went through is not asked again');
	assert.equal(resendAfterConsent(true, [], null), null, 'nothing was sent yet');
	assert.equal(resendAfterConsent(false, [row(1, 'user', 'Who sells the most steak?'), row(2, 'bot', '', refused)], null), null, 'Cancel sends nothing');
});

test("opening a store agent starts its run with nothing sent: the start's refusal with its consent question comes back, any other outcome asks nothing", async () => {
	const calls: string[] = [];
	const clientOpening = (open: () => Promise<void>) =>
		({
			pipe: async (address: string, _objinfo: unknown, mime: string) => {
				calls.push(`pipe ${address} ${mime}`);
				return { isOpened: false, open: async () => { await open(); calls.push('open'); }, cancel: async () => void calls.push('cancel'), close: async () => void calls.push('close') };
			},
		}) as unknown as Parameters<typeof askOnOpen>[0];
	const store = { pipe: 'connlive_b.steak_info', rung: 'public' as const, version: 1, source: { address: 'connlive_b.steak_info.chat_1', typed: 'questions' as const } };

	// Refused at its start for consent: the question
	const refusedAtStart = clientOpening(async () => { throw Object.assign(new Error('refused'), { code: 'TASK_AUTH_REQUIRED', missing: [CONSENT_NEEDED], consent: QUESTION }); });
	assert.deepEqual((await askOnOpen(refusedAtStart, store))?.consent, QUESTION);
	assert.deepEqual(calls.splice(0), ['pipe connlive_b.steak_info.chat_1 application/rocketride-question']);

	// Started: the empty request is cancelled, then closed; nothing is asked
	assert.equal(await askOnOpen(clientOpening(async () => undefined), store), null);
	assert.deepEqual(calls.splice(0), ['pipe connlive_b.steak_info.chat_1 application/rocketride-question', 'open', 'cancel', 'close']);

	// Any other refusal is the first question's to report
	assert.equal(await askOnOpen(clientOpening(async () => { throw Object.assign(new Error('no credit'), { code: 'OUT_OF_CREDITS' }); }), store), null);
	calls.splice(0);

	// The person's own Play run is not started on opening
	assert.equal(await askOnOpen(clientOpening(async () => undefined), { ...store, rung: 'me', version: null }), null);
	assert.deepEqual(calls, []);
});

test('opening a team agent (published to the person\'s team, as the server answers it) starts its run too: the connection the teammate lacks comes back', async () => {
	// What `interfaces` answers a teammate for "T1 team chat" on the live server
	const team = { pipe: 'connlive_a.t1_team_chat', rung: 'team' as const, version: 5, teamId: '68f28a10-e82c-434c-9b22-4113655b374d', source: { address: 'connlive_a.t1_team_chat.chat_1', typed: 'questions' as const } };
	const opened: string[] = [];
	const missingAtStart = Object.assign(new Error('refused'), { code: 'TASK_AUTH_REQUIRED', missing: [NOT_FOUND] });
	const client = {
		pipe: async (address: string) => {
			opened.push(address);
			return {
				isOpened: false,
				open: async () => {
					throw missingAtStart;
				},
				cancel: async () => undefined,
				close: async () => undefined,
			};
		},
	} as unknown as Parameters<typeof askOnOpen>[0];
	assert.deepEqual(await askOnOpen(client, team), failureOf(missingAtStart));
	assert.deepEqual(opened, ['connlive_a.t1_team_chat.chat_1']);
});

test('a refusal whose request waits for an admin says so under its sentence', () => {
	const waiting = { ...CONSENT_ONLY, waiting: 'Asked on 21 Dec at 00:42: waiting for an admin of Analysts. Nothing runs until one allows it; then it goes ahead by itself.' } as AnswerBodyData;
	assert.equal(failureSentence(waiting, 'Steak company info'), 'Steak company info cannot answer until 1 connection is allowed for it. Asked on 21 Dec at 00:42: waiting for an admin of Analysts. Nothing runs until one allows it; then it goes ahead by itself.');
});

// =============================================================================
// OPENING: what the agent needs, in the server's order
// =============================================================================

test('opening a store agent the person has no connection for brings back the missing connection, so the opening asks for it before any question', async () => {
	const store = { pipe: 'connlive_b.steak_loc', rung: 'public' as const, version: 1, source: { address: 'connlive_b.steak_loc.chat_1', typed: 'questions' as const } };
	const opening = (open: () => Promise<void>) =>
		({
			pipe: async () => ({ isOpened: false, open, cancel: async () => undefined, close: async () => undefined }),
		}) as unknown as Parameters<typeof askOnOpen>[0];
	const missingAtStart = Object.assign(new Error('refused'), { code: 'TASK_AUTH_REQUIRED', missing: [NOT_FOUND] });
	assert.deepEqual(
		await askOnOpen(
			opening(async () => {
				throw missingAtStart;
			}),
			store
		),
		failureOf(missingAtStart)
	);
});

test('the opening asks first for a connection the agent needs, then for its consent; nothing when neither is asked or nothing can be done here', () => {
	// Read loosely, so a missing function fails this assertion rather than the import
	const needOf = (refusalModule as Record<string, unknown>).openingNeed as ((failure: unknown, editable: ReadonlySet<string>) => unknown) | undefined;
	const missing = failureOf(refusal([NOT_FOUND]));
	assert.deepEqual(needOf?.(missing, new Set()), { kind: 'connection', request: { mode: 'add', type: 'mysql', name: 'Sales DB' } });
	assert.deepEqual(needOf?.(failureOf(Object.assign(new Error('refused'), { code: 'TASK_AUTH_REQUIRED', missing: [NOT_FOUND, CONSENT_NEEDED], consent: QUESTION })), new Set()), { kind: 'connection', request: { mode: 'add', type: 'mysql', name: 'Sales DB' } }, 'a missing connection comes before the consent');
	assert.deepEqual(needOf?.(failureOf(Object.assign(new Error('refused'), { code: 'TASK_AUTH_REQUIRED', missing: [CONSENT_NEEDED], consent: QUESTION })), new Set()), { kind: 'consent', question: QUESTION });
	assert.equal(needOf?.(failureOf(refusal([NO_NAME])), new Set()), null, 'a node that names no connection: nothing to open here');
	assert.equal(needOf?.(null, new Set()), null, 'the run started: nothing is asked');
});

test('once the opening has what it asked for, a question sent meanwhile and refused at the start for its connection is sent again', () => {
	const row = (id: number, sender: 'user' | 'bot', text: string, body?: ChatMessage['body']): ChatMessage => ({ id, sender, text, timestamp: '', ...(body ? { body } : {}) });
	const refused = { kind: BODY_ANSWER, data: { state: 'failed', startedAt: 1, thinking: [], code: 'TASK_AUTH_REQUIRED', error: 'x', missing: [NOT_FOUND] } as unknown as AnswerBodyData };
	const failed = { kind: BODY_ANSWER, data: { state: 'failed', startedAt: 1, thinking: [], code: 'OUT_OF_CREDITS', error: 'x' } as unknown as AnswerBodyData };
	assert.deepEqual(resendAfterConsent(true, [row(1, 'user', 'Where are you?'), row(2, 'bot', '', refused)], null), { kind: 'text', text: 'Where are you?' });
	assert.equal(resendAfterConsent(true, [row(1, 'user', 'Where are you?'), row(2, 'bot', '', failed)], null), null, 'a failure the opening did not answer is not sent again');
});

test('an agent opened from the store list is opened again under its source: the second pane gets the opening the first one started, which asks once', async () => {
	// Read loosely, so a missing function fails this assertion rather than the import
	const openingFor = (sendModule as Record<string, unknown>).openingFor as ((openings: Map<string, unknown>, pipe: string, start: () => Promise<unknown>) => { result: Promise<unknown>; asked: boolean } | null) | undefined;
	const openings = new Map<string, unknown>();
	const missingAtStart = failureOf(refusal([NOT_FOUND]));
	let starts = 0;
	const start = async () => {
		starts += 1;
		return missingAtStart;
	};
	// The pane opened under the listing's address starts the run, then is replaced before the start answers
	const first = openingFor?.(openings, 'connlive_b.steak_loc', start);
	// The pane under the source's address reads the agent: it must get that opening, not skip it
	const second = openingFor?.(openings, 'connlive_b.steak_loc', start);
	assert.ok(second, 'the pane that is shown gets the opening the replaced pane started');
	assert.equal(second, first);
	assert.deepEqual(await second.result, missingAtStart);
	assert.equal(starts, 1, 'one start for both panes');
	// Once a pane asked it, a later opening on this page asks nothing again
	second.asked = true;
	assert.equal(openingFor?.(openings, 'connlive_b.steak_loc', start), null);
	assert.equal(starts, 1);
});
