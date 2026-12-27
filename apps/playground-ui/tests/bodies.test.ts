// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Which sentence a failed answer's bubble reads (components/Bodies.tsx,
 * sentenceOf): a refusal for the workspace's account (out of tokens, no
 * subscription) reads from core/friendly.ts by who is reading; every other
 * failure, a refusal for connections or for consent among them, reads from
 * core/refusal.ts. The sentences themselves are friendly.test.ts's and
 * refusal.test.ts's; this pins only which one is read.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as bodiesModule from '../src/components/Bodies';
import { failureSentence as accountSentence } from '../src/core/friendly';
import type { FailureViewer } from '../src/core/friendly';
import type { AnswerBodyData } from '../src/core/model';
import { failureSentence as refusalSentence } from '../src/core/refusal';

// Read loosely, so a missing function fails the assertions rather than the import
const sentenceOf = (bodiesModule as Record<string, unknown>).sentenceOf as ((data: AnswerBodyData, agentName: string, who: FailureViewer | undefined) => string) | undefined;
const refusedForAccount = (bodiesModule as Record<string, unknown>).refusedForAccount as ((data: AnswerBodyData) => boolean) | undefined;

const AGENT = 'Order summary';
const ADMIN: FailureViewer = { admin: true, held: true };
const MEMBER: FailureViewer = { admin: false, held: true };

/** A failed answer as the bubble stores it. */
function failed(fields: Partial<AnswerBodyData>): AnswerBodyData {
	return { state: 'failed', startedAt: 1, thinking: [], error: 'refused', ...fields } as unknown as AnswerBodyData;
}

/** A node refused for a connection it names that is not there. */
const NOT_FOUND = { node: 'read_orders', type: 'mysql', label: 'MySQL', name: 'Sales DB', reason: 'name_not_found', text: 'no MySQL connection called "Sales DB" is available to you' };

/** A use of the person's own connection that waits for their answer, and the question beside it. */
const CONSENT_NEEDED = { node: 'answer', type: 'anthropic', label: 'Anthropic', name: 'Claude', reason: 'consent_needed', level: 'user', text: 'Claude (yours) has not been allowed for this agent' };
const QUESTION = {
	subject: { kind: 'pipeline', publisherOrgId: 'o-acme', publisher: 'acme', name: 'acme.steak', version: 4 },
	uses: [{ node: 'answer', type: 'anthropic', label: 'Anthropic', name: 'Claude', level: 'user', connectionId: 'c-9', settings: { model: 'claude-sonnet-4-6' }, platformNode: true, answerable: true, granted: false }],
};

test('out of tokens reads the account sentence for who is reading: an admin\'s, a member\'s', () => {
	const data = failed({ code: 'OUT_OF_CREDITS' });
	assert.notEqual(accountSentence('OUT_OF_CREDITS', AGENT, data.error, ADMIN), accountSentence('OUT_OF_CREDITS', AGENT, data.error, MEMBER), 'the reader changes the sentence, so passing the reader shows');
	assert.equal(sentenceOf?.(data, AGENT, ADMIN), accountSentence('OUT_OF_CREDITS', AGENT, data.error, ADMIN));
	assert.equal(sentenceOf?.(data, AGENT, MEMBER), accountSentence('OUT_OF_CREDITS', AGENT, data.error, MEMBER));
});

test('no subscription reads the account sentence', () => {
	const data = failed({ code: 'SUBSCRIPTION_REQUIRED' });
	assert.notEqual(accountSentence('SUBSCRIPTION_REQUIRED', AGENT, data.error, MEMBER), refusalSentence(data, AGENT), 'the two sentences differ, so the routing shows');
	assert.equal(sentenceOf?.(data, AGENT, MEMBER), accountSentence('SUBSCRIPTION_REQUIRED', AGENT, data.error, MEMBER));
});

test('a refusal for connections reads the refusal\'s sentence, whoever reads it', () => {
	const data = failed({ code: 'TASK_AUTH_REQUIRED', missing: [NOT_FOUND] } as unknown as Partial<AnswerBodyData>);
	assert.notEqual(refusalSentence(data, AGENT), accountSentence('TASK_AUTH_REQUIRED', AGENT, data.error, ADMIN), 'the two sentences differ, so the routing shows');
	assert.equal(sentenceOf?.(data, AGENT, ADMIN), refusalSentence(data, AGENT));
});

test('a refusal for consent reads the refusal\'s sentence, whoever reads it', () => {
	const data = failed({ code: 'TASK_AUTH_REQUIRED', missing: [CONSENT_NEEDED], consent: QUESTION } as unknown as Partial<AnswerBodyData>);
	assert.notEqual(refusalSentence(data, AGENT), accountSentence('TASK_AUTH_REQUIRED', AGENT, data.error, ADMIN), 'the two sentences differ, so the routing shows');
	assert.equal(sentenceOf?.(data, AGENT, ADMIN), refusalSentence(data, AGENT));
});

test('the account sentence replaces the file rows only when every failed file was refused for the account', () => {
	const credits = { name: 'a.pdf', state: 'failed', error: 'no credit', code: 'OUT_OF_CREDITS' };
	const own = { name: 'b.pdf', state: 'failed', error: 'socket closed' };
	assert.equal(refusedForAccount?.(failed({ code: 'OUT_OF_CREDITS', files: [credits, { ...credits, name: 'c.pdf' }] } as unknown as Partial<AnswerBodyData>)), true);
	assert.equal(refusedForAccount?.(failed({ code: 'OUT_OF_CREDITS', files: [own, credits] } as unknown as Partial<AnswerBodyData>)), false, 'a file that failed for its own reason keeps its row');
});
