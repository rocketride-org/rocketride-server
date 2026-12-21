// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The start screen's prompt while no model can answer: sent at once when one can, else kept and sent
// by itself, once, the moment a model is connected; edits after it was kept change what goes out; it is
// held per conversation, so a start screen drawn again still has it.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { KeptPrompt } from './keptPrompt';

test('with a model ready, a prompt goes out at once', () => {
	const sent: string[] = [];
	const kept = new KeptPrompt('s1', (text) => void sent.push(text));
	assert.equal(kept.submit('Build a todo app', true), 'sent');
	assert.deepEqual(sent, ['Build a todo app']);
	assert.equal(kept.text, null);
	assert.equal(kept.ready(), null, 'nothing waits, so nothing more goes out');
	assert.deepEqual(sent, ['Build a todo app']);
});

test('with no model, the prompt is kept and goes out by itself, once, when one is connected', () => {
	const sent: string[] = [];
	const kept = new KeptPrompt('s2', (text) => void sent.push(text));
	assert.equal(kept.submit('Build a todo app', false), 'kept');
	assert.deepEqual(sent, [], 'nothing is sent before a model can answer');
	assert.equal(kept.text, 'Build a todo app');
	assert.equal(kept.ready(), 'Build a todo app');
	assert.equal(kept.ready(), null);
	assert.deepEqual(sent, ['Build a todo app']);
});

test('an edit after the prompt was kept changes what goes out, and clearing the box sends nothing', () => {
	const sent: string[] = [];
	const kept = new KeptPrompt('s3', (text) => void sent.push(text));
	kept.edited('ignored: nothing kept');
	assert.equal(kept.text, null);
	kept.submit('Build a todo app', false);
	kept.edited('Build a todo app with due dates');
	kept.ready();
	assert.deepEqual(sent, ['Build a todo app with due dates']);
	kept.submit('Another', false);
	kept.edited('');
	assert.equal(kept.ready(), null);
	assert.deepEqual(sent, ['Build a todo app with due dates']);
});

test('an empty box sends nothing, and pressing again while waiting keeps the newest text', () => {
	const sent: string[] = [];
	const kept = new KeptPrompt('s4', (text) => void sent.push(text));
	assert.equal(kept.submit('', false), 'empty');
	assert.equal(kept.submit('', true), 'empty');
	kept.submit('First', false);
	kept.submit('Second', false);
	kept.ready();
	assert.deepEqual(sent, ['Second']);
});

test('a kept prompt belongs to its conversation: a start screen drawn again (a mode switch, a layout change) still has it, and another conversation does not', () => {
	const sent: string[] = [];
	const first = new KeptPrompt('kept-across', (text) => void sent.push(`first: ${text}`));
	assert.equal(first.submit('Build a todo app', false), 'kept');
	// step: the screen went away and a new one is drawn for the same conversation, with its own send
	const again = new KeptPrompt('kept-across', (text) => void sent.push(`again: ${text}`));
	assert.equal(again.text, 'Build a todo app');
	assert.equal(new KeptPrompt('another-conversation', () => undefined).text, null);
	assert.equal(again.ready(), 'Build a todo app');
	assert.deepEqual(sent, ['again: Build a todo app'], 'it goes out once, through the screen that is drawn now');
	assert.equal(first.text, null);
});

test('a dropped prompt is not sent on connect, and later edits do not bring it back', () => {
	const sent: string[] = [];
	const kept = new KeptPrompt('s-drop', (text) => void sent.push(text));
	kept.submit('Build a todo app', false);
	kept.drop();
	assert.equal(kept.text, null);
	kept.edited('Build an app that ');
	assert.equal(kept.ready(), null);
	assert.deepEqual(sent, []);
});

test('drop with nothing kept does nothing', () => {
	const kept = new KeptPrompt('s-drop-none', () => assert.fail('nothing is sent'));
	kept.drop();
	assert.equal(kept.text, null);
	assert.equal(kept.ready(), null);
});
