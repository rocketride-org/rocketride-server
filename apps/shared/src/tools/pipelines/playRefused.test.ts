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
// PLAY REFUSED — unit tests for the canvas's "Connections required" flow and the sidebar's offer
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { refusedPlayStep, sidebarRefusalOf } from './playRefused';
import type { IRefusedPlay } from './playRefused';

const NOT_FOUND = { node: 'read_orders', type: 'mysql', label: 'MySQL', name: 'orders-test', reason: 'name_not_found', text: 'no MySQL connection called "orders-test" is available to you' };
const NO_NAME = { node: 'summarize', type: 'openai', label: 'OpenAI', reason: 'no_connection_name', text: 'has no connection yet: pick one in its settings, or add one' };

/** A refusal as the SDK throws it. */
function refused(): Error {
	return Object.assign(new Error('refused'), { code: 'TASK_AUTH_REQUIRED', missing: [NOT_FOUND, NO_NAME] });
}

test('the cloud flow: refusal, dialog, pane over the canvas, the dialog back with the same refusal, Run starts the pipeline', () => {
	const refusal = refused();

	// Step 1: a refused Play shows the dialog
	let step = refusedPlayStep(null, { kind: 'refused', refusal, source: 'chat_1' });
	assert.equal(step.state?.pane, null, 'the refusal shows the dialog');

	// Step 2: a line's button closes the dialog and opens the pane for that node
	step = refusedPlayStep(step.state, { kind: 'openPane', request: { mode: 'add', type: 'openai' }, nodeId: 'summarize' });
	assert.notEqual(step.state?.pane, null, 'the dialog gives way while the pane is open');
	assert.deepEqual((step.state as IRefusedPlay | null)?.pane, { request: { mode: 'add', type: 'openai' }, nodeId: 'summarize' }, 'the pane opens on the line\'s request');

	// Step 3: the pane added a connection: its name goes into the node, and the dialog is back
	step = refusedPlayStep(step.state, { kind: 'paneSaved', connection: { name: 'GPT' } });
	assert.deepEqual((step as { write?: unknown }).write, { nodeId: 'summarize', name: 'GPT' }, 'the added connection\'s name is written into the node');
	assert.equal(step.state?.pane, null, 'the dialog comes back');
	assert.equal(step.state?.refusal, refusal, 'with the same refusal, so its lines are re-checked, not re-read');

	// Step 4: Run closes the dialog and starts the run from the source that was refused (a Play
	// saves what the fix wrote and runs: it asks nothing)
	step = refusedPlayStep(step.state, { kind: 'run' });
	assert.equal(step.state, null, 'the dialog closes');
	assert.deepEqual((step as { run?: unknown }).run, { source: 'chat_1' }, 'the run starts from the refused source');
});

test('a connection saved from a line, then no line left: the run starts again by itself', () => {
	let step = refusedPlayStep(null, { kind: 'refused', refusal: refused(), source: 'chat_1' });
	step = refusedPlayStep(step.state, { kind: 'openPane', request: { mode: 'add', type: 'openai' }, nodeId: 'summarize' });
	step = refusedPlayStep(step.state, { kind: 'paneSaved', connection: { name: 'GPT' } });

	// The dialog is back; once its check finds no line left, it says so, and the run starts
	step = refusedPlayStep(step.state, { kind: 'clear' } as never);
	assert.equal(step.state, null, 'the dialog closes');
	assert.deepEqual((step as { run?: unknown }).run, { source: 'chat_1' }, 'the refused source starts again, with no second Play');
});

test('no line left with nothing saved from a pane (a pick, a pane closed, a dialog drawn clear): Run stays the person’s press', () => {
	const held = refusedPlayStep(null, { kind: 'refused', refusal: refused(), source: 'chat_1' });
	let step = refusedPlayStep(held.state, { kind: 'clear' } as never);
	assert.equal(step.state, held.state, 'the dialog stays as it was');
	assert.equal((step as { run?: unknown }).run, undefined);

	step = refusedPlayStep(held.state, { kind: 'choose', nodeId: 'read_orders', name: 'Sales DB' });
	step = refusedPlayStep(step.state, { kind: 'openPane', request: { mode: 'add', type: 'openai' }, nodeId: 'summarize' });
	step = refusedPlayStep(step.state, { kind: 'paneClosed' });
	step = refusedPlayStep(step.state, { kind: 'clear' } as never);
	assert.notEqual(step.state, null, 'the dialog stays');
	assert.equal((step as { run?: unknown }).run, undefined);
});

test("a pick from Choose another names that connection in the node; the dialog stays, its line cleared by the check", () => {
	let step = refusedPlayStep(null, { kind: 'refused', refusal: refused(), source: 'chat_1' });
	step = refusedPlayStep(step.state, { kind: 'choose', nodeId: 'read_orders', name: 'Sales DB' } as never);
	assert.deepEqual((step as { write?: unknown }).write, { nodeId: 'read_orders', name: 'Sales DB' }, 'the name is written into the node');
	assert.equal(step.state?.pane, null, 'the dialog stays');
	assert.deepEqual((step as { run?: unknown }).run, undefined);
});

test('a pane closed without saving brings the dialog back and writes nothing; an edit writes nothing either', () => {
	const refusal = refused();
	let step = refusedPlayStep(null, { kind: 'refused', refusal, source: 'chat_1' });
	step = refusedPlayStep(step.state, { kind: 'openPane', request: { mode: 'add', type: 'mysql', name: 'orders-test' }, nodeId: 'read_orders' });
	step = refusedPlayStep(step.state, { kind: 'paneClosed' });
	assert.equal(step.state?.pane, null, 'the dialog comes back after a cancel');
	assert.equal((step as { write?: unknown }).write, undefined);

	step = refusedPlayStep(step.state, { kind: 'openPane', request: { mode: 'edit', connectionId: 'c-1' }, nodeId: 'read_orders' });
	step = refusedPlayStep(step.state, { kind: 'paneSaved', connection: { name: 'Sales DB' } });
	assert.equal((step as { write?: unknown }).write, undefined, 'an edit leaves the node\'s name as it is');
	assert.equal(step.state?.pane, null);
});

test('Cancel closes the dialog and starts nothing', () => {
	let step = refusedPlayStep(null, { kind: 'refused', refusal: refused(), source: 'chat_1' });
	step = refusedPlayStep(step.state, { kind: 'close' });
	assert.equal(step.state, null);
	assert.equal((step as { run?: unknown }).run, undefined);
});

test('the sidebar\'s Run, with no canvas under it, offers the sentence and "Open pipeline"', () => {
	assert.deepEqual(sidebarRefusalOf(refused(), 'Order summary'), {
		title: 'Connections required',
		message: '"Order summary" cannot start: 2 nodes have no connection they may use.',
		action: 'Open pipeline',
	});
	assert.equal(sidebarRefusalOf(new Error('boom'), 'Order summary'), null, 'any other failure is the error dialog');
});
