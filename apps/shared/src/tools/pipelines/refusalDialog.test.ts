// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// REFUSAL DIALOG — unit tests for which dialog a refused run gets
// =============================================================================
//
// A `TASK_AUTH_REQUIRED` refusal may name connection problems (no name, not
// found, disabled, not allowed) and uses that need their owner's consent.
// Connection problems are fixed first in "Connections required"; the consent
// dialog is asked only when consent reasons alone remain. Every host asks
// `refusalDialogOf`, so they cannot disagree.
// =============================================================================

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import { test } from 'node:test';
import type { ConsentQuestion } from 'rocketride';
import { authRequiredText, consentQuestionOf, isConsentReason, missingNodesOf, refusalDialogOf } from './authRequired';

const NOT_FOUND = { node: 'read_orders', type: 'mysql', label: 'MySQL', name: 'orders-test', reason: 'name_not_found', text: 'no MySQL connection called "orders-test" is available to you' };
const CONSENT_MINE = { node: 'llm_1', type: 'anthropic', label: 'Anthropic', name: 'Claude', reason: 'consent_needed', level: 'user', text: 'Claude (yours) has not been allowed for this agent' };
const CONSENT_ORG = { node: 'db_1', type: 'mysql', label: 'MySQL', name: 'Sales DB', reason: 'admin_consent_needed', level: 'org', text: "Sales DB (the organization's) needs an admin's approval for this agent" };

/** The question the server sends beside the consent entries. */
const QUESTION = {
	subject: { kind: 'pipeline', publisherOrgId: 'org-acme', publisher: 'acme', name: 'acme.steak', version: 4 },
	uses: [
		{ node: 'llm_1', title: 'Answer', provider: 'llm_anthropic', type: 'anthropic', label: 'Anthropic', name: 'Claude', level: 'user', connectionId: 'c-1', settings: { model: 'claude-sonnet-4-6' }, platformNode: true, answerable: true, granted: false },
		{ node: 'db_1', title: 'Read', provider: 'db_mysql', type: 'mysql', label: 'MySQL', name: 'Sales DB', level: 'org', connectionId: 'c-9', settings: { database: 'sales' }, platformNode: true, answerable: false, granted: false },
	],
};

/**
 * A refusal as the SDK throws it.
 *
 * @param missing - Its entries.
 * @param extra - Other fields (the question).
 * @returns The error.
 */
function refused(missing: unknown[], extra: Record<string, unknown> = {}): Error {
	return Object.assign(new Error('refused'), { code: 'TASK_AUTH_REQUIRED', missing, ...extra });
}

test('a refusal with connection problems only gets "Connections required"', () => {
	assert.equal(refusalDialogOf(refused([NOT_FOUND])), 'connections');
});

test('a refusal with consent reasons only, and the question, gets the consent dialog', () => {
	assert.equal(refusalDialogOf(refused([CONSENT_MINE, CONSENT_ORG], { consent: QUESTION })), 'consent');
});

test('a refusal with both gets "Connections required" first: consent is asked when only consent reasons remain', () => {
	assert.equal(refusalDialogOf(refused([NOT_FOUND, CONSENT_MINE], { consent: QUESTION })), 'connections');
});

test('a refusal with neither, or any other failure, gets the one it always got', () => {
	// An auth refusal naming nothing (the publisher left) is still "Connections required", which shows its words
	assert.equal(refusalDialogOf(refused([])), 'connections');
	assert.equal(refusalDialogOf(new Error('boom')), null);
	assert.equal(refusalDialogOf(null), null);
});

test('consent entries without the question (a restart of another person\'s run) are not the consent dialog: nothing there can be answered', () => {
	assert.equal(refusalDialogOf(refused([CONSENT_MINE])), 'connections');
});

test('the two consent reasons are told apart from connection problems', () => {
	assert.deepEqual(
		['consent_needed', 'admin_consent_needed', 'name_not_found', 'not_allowed'].map(isConsentReason),
		[true, true, false, false],
	);
});

test('the question is read from the refusal, or from the plain data a bridge carried, and dropped when malformed', () => {
	assert.deepEqual(consentQuestionOf(refused([CONSENT_MINE], { consent: QUESTION })), QUESTION);
	assert.deepEqual(consentQuestionOf({ code: 'TASK_AUTH_REQUIRED', message: 'm', missing: [CONSENT_MINE], consent: QUESTION }), QUESTION);
	assert.equal(consentQuestionOf(refused([CONSENT_MINE], { consent: { subject: QUESTION.subject } })), null);
	assert.equal(consentQuestionOf(refused([CONSENT_MINE], { consent: { subject: { kind: 'pipeline' }, uses: [] } })), null);
	// A use without its connection id cannot be answered: it is left out
	const broken = { ...QUESTION, uses: [QUESTION.uses[0], { ...QUESTION.uses[1], connectionId: undefined }] };
	assert.deepEqual(consentQuestionOf(refused([CONSENT_MINE], { consent: broken }))?.uses, [QUESTION.uses[0]]);
});

test('a host with no dialog says the run waits for its connections to be allowed, not that they are missing', () => {
	assert.equal(authRequiredText(refused([CONSENT_MINE, CONSENT_ORG], { consent: QUESTION }), 'Steak'), '"Steak" cannot start until 2 connections are allowed for it.');
	assert.equal(authRequiredText(refused([CONSENT_MINE], { consent: QUESTION }), 'Steak'), '"Steak" cannot start until 1 connection is allowed for it.');
	// Connection problems are counted alone
	assert.equal(authRequiredText(refused([NOT_FOUND, CONSENT_MINE], { consent: QUESTION }), 'Steak'), '"Steak" cannot start: 1 node has no connection it may use.');
});

test("the question keeps the names the server gives beside the subject's ids: the publisher organization's and the agent's", () => {
	const named = { ...QUESTION, subject: { ...QUESTION.subject, publisherName: 'Acme Analytics', title: 'Steak company info' } };
	assert.deepEqual(consentQuestionOf(refused([CONSENT_MINE], { consent: named }))?.subject, named.subject);
});

test('a refusal entry keeps every field the server sends: an app\'s pipeline file among them', () => {
	const inApp = { ...CONSENT_MINE, title: 'Answer', pipe: 'chat.pipe' };
	assert.deepEqual(missingNodesOf(refused([inApp])), [inApp]);
});

// =============================================================================
// THE QUESTION ON SCREEN
// =============================================================================
//
// Two consent refusals as a browser received them from the server: each
// use's type, connectionId, settings, granted, answerable, grantedSettings
// and requested are as received; its other fields are those
// `task_consent.use_answer` always sends. Each is read through
// consentQuestionOf and drawn by the shell's own words, as the consent
// dialog draws them.
// =============================================================================

/** The shell's dialog words, loaded from its source the way the shell test stub serves the shell's pure modules. */
const words = createRequire(__filename)(join(__dirname, '../../../../../packages/shell/src/modules/connection-consent/words.ts')) as {
	consentViewOf(ask: { question: ConsentQuestion }, reader: unknown): { title: string; byline: string; lines: Array<{ detail: string; was: string | null; requested: string | null }>; buttons: Array<{ label: string }> };
};

/** Mia, a member of Analysts, in workspace A: who reads the dialog. */
const MIA = {
	context: { user: { id: 'u-mia', name: 'Mia Member' }, homeTeam: { id: 't-analysts', name: 'Analysts' }, teamsAdministered: [], workspace: { id: 'org-a', name: 'Conn Live A' }, workspaceAdmin: false },
	connections: [],
};

/** The agent the run asked about: Conn Live B's "Steak company info", version 5. */
const STEAK = { kind: 'pipeline', publisherOrgId: 'org-b', publisher: 'connlive_b', publisherName: 'Conn Live B', name: 'connlive_b.steak_info', title: 'Steak company info', version: 5 };

/** A use as `use_answer` sends it, around the fields the run captured. */
const STEAK_USE = { node: 'llm_1', title: 'OpenAI-compatible server', provider: 'llm_openai_api', type: 'openai_compatible', label: 'OpenAI-compatible server', name: 'OpenAI-compatible server', platformNode: true };

test('a version that asks a wider model than was granted reads "now wants more", with what was allowed before and "Allow the changes"', () => {
	const widened = { ...STEAK_USE, level: 'user', connectionId: '9a3f2eca-c013-4c7a-8cb6-92961fa39152', settings: { model: 'mock-model-3' }, granted: false, grantedSettings: { model: 'mock-model-2' }, answerable: true };
	const question = consentQuestionOf(refused([CONSENT_MINE], { consent: { subject: STEAK, uses: [widened] } }));
	assert.ok(question, 'the question is read');
	const view = words.consentViewOf({ question }, MIA);
	assert.equal(view.title, '"Steak company info" now wants more');
	assert.equal(view.lines[0].detail, 'model mock-model-3');
	assert.equal(view.lines[0].was, 'was: model mock-model-2');
	assert.deepEqual(view.buttons.map((button) => button.label), ['Cancel', 'Allow the changes']);
});

test('after "Ask an admin", asking again says the request waits and since when, and offers "Ask again"', () => {
	const at = '2026-12-21T07:18:22Z';
	const asked = { ...STEAK_USE, level: 'team', connectionId: 'bfd5b338-b7c9-4a42-b314-2518ef401505', settings: { model: 'mock-model-3' }, granted: false, requested: { at, of: 'team' }, answerable: false };
	const question = consentQuestionOf(refused([CONSENT_ORG], { consent: { subject: STEAK, uses: [asked] } }));
	assert.ok(question, 'the question is read');
	const view = words.consentViewOf({ question }, MIA);
	// The day as the reader's clock shows it, as the dialog does: 20 or 21 December, by the time zone
	const day = `${new Date(at).getDate()} Dec`;
	assert.equal(view.lines[0].requested, `Asked on ${day}: waiting for an Analysts admin`);
	assert.deepEqual(view.buttons.map((button) => button.label), ['Cancel', 'Ask again']);
});
