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
// CONSENT ROUTE — the canvas's refused Play handed to the shell's consent dialog
// =============================================================================
//
// "Connections required" is what every canvas host mounts for a refused
// Play. A refusal that only waits for consent draws the shell's consent
// dialog in its place, with the host's Run and Cancel; consent entries
// are never drawn as connection lines.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { AuthRequiredDialog } from './components/AuthRequiredDialog';
import { installConnectionStandIns, store } from './connectionStandIns.testkit';
import { requiredLinesOf } from './requiredLines';

installConnectionStandIns();

/** The runner's CommonJS loader (the suites run as CommonJS under tsx). */
declare const require: (id: string) => Record<string, unknown>;

/** The props the last consent dialog drew with. */
let consentDrawn: Record<string, unknown> | null = null;
require('shell').ConsentDialog = (props: Record<string, unknown>) => {
	consentDrawn = props;
	return <div data-consent="open" />;
};

const NOT_FOUND = { node: 'read_orders', type: 'mysql', label: 'MySQL', name: 'orders-test', reason: 'name_not_found', text: 'no MySQL connection called "orders-test" is available to you' };
const CONSENT = { node: 'llm_1', type: 'anthropic', label: 'Anthropic', name: 'Claude', reason: 'consent_needed', level: 'user', text: 'Claude (yours) has not been allowed for this agent' };
const QUESTION = {
	subject: { kind: 'pipeline', publisherOrgId: 'org-acme', publisher: 'acme', name: 'acme.steak', version: 4 },
	uses: [{ node: 'llm_1', type: 'anthropic', label: 'Anthropic', name: 'Claude', level: 'user', connectionId: 'c-2', settings: {}, platformNode: true, answerable: true, granted: false }],
};

/**
 * A refusal as the SDK throws it.
 *
 * @param missing - Its entries.
 * @returns The error.
 */
function refused(missing: unknown[]): Error {
	return Object.assign(new Error('refused'), { code: 'TASK_AUTH_REQUIRED', missing, consent: QUESTION });
}

test("a Play that only waits for consent draws the consent dialog with the host's Run and Cancel; it opens its own pane", () => {
	store.status = 'ready';
	store.connections = [];
	consentDrawn = null;
	const calls: string[] = [];
	const onRun = (): void => void calls.push('run');
	const onClose = (): void => void calls.push('close');
	const html = renderToStaticMarkup(<AuthRequiredDialog refusal={refused([CONSENT])} pipelineName="Steak" onOpenPane={() => undefined} onChoose={() => undefined} onRun={onRun} onClear={() => undefined} onClose={onClose} />);
	assert.ok(consentDrawn, 'the consent dialog is drawn');
	const drawn = consentDrawn as Record<string, unknown>;
	assert.deepEqual(drawn.question, QUESTION);
	assert.equal(drawn.agentName, 'Steak');
	assert.equal(drawn.onRun, onRun);
	assert.equal(drawn.onClose, onClose);
	assert.equal('onOpenPane' in drawn, false, 'the consent dialog opens its own pane');
	assert.deepEqual(calls, []);
	assert.doesNotMatch(html, /cannot start/, '"Connections required" is not drawn beside it');
});

test('a refusal with connection problems draws "Connections required" with the problems only', () => {
	store.status = 'ready';
	store.connections = [];
	consentDrawn = null;
	const html = renderToStaticMarkup(<AuthRequiredDialog refusal={refused([NOT_FOUND, CONSENT])} pipelineName="Steak" onOpenPane={() => undefined} onChoose={() => undefined} onRun={() => undefined} onClear={() => undefined} onClose={() => undefined} />);
	assert.equal(consentDrawn, null);
	assert.match(html, /cannot start/);
	assert.doesNotMatch(html, /has not been allowed/, 'a consent entry is not a connection line');
});

test('consent entries are never connection lines, before or after the connections are known', () => {
	assert.deepEqual(requiredLinesOf([CONSENT] as never, null, {}).map((line) => line.node), []);
	assert.deepEqual(requiredLinesOf([CONSENT] as never, [], {}).map((line) => line.node), []);
});
