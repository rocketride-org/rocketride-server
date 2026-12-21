// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The start screen's prompt while no model can answer: sent at once when one can, else kept and sent
// by itself, once, when one is connected; edits after keeping change what goes out; it is held per
// conversation, so a start screen drawn again still has it.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { KeptPrompt } from './keptPrompt';

/** A kept prompt for conversation `id`, and what it sent. */
function keptFor(id: string): { kept: KeptPrompt; sent: string[] } {
	const sent: string[] = [];
	return { kept: new KeptPrompt(id, (text) => void sent.push(text)), sent };
}

test('with no model a prompt is kept and goes out once on connect; with one it goes out at once, and an empty one never', () => {
	const { kept, sent } = keptFor('s1');
	assert.equal(kept.submit('', true), 'empty');
	assert.equal(kept.submit('First', false), 'kept');
	assert.equal(kept.submit('Second', false), 'kept');
	assert.equal(kept.ready(), 'Second');
	assert.equal(kept.ready(), null);
	kept.submit('Waiting', false);
	assert.equal(kept.submit('Now', true), 'sent');
	assert.equal(kept.ready(), null, 'what was waiting went out with it');
	assert.deepEqual(sent, ['Second', 'Now']);
});

test('an edit after keeping changes what goes out; clearing the box, or dropping it, sends nothing', () => {
	const { kept, sent } = keptFor('s2');
	kept.edited('ignored: nothing kept');
	assert.equal(kept.text, null);
	kept.submit('Build a todo app', false);
	kept.edited('Build a todo app with due dates');
	kept.ready();
	kept.submit('Another', false);
	kept.edited('');
	assert.equal(kept.ready(), null);
	kept.submit('Dropped', false);
	kept.drop();
	kept.edited('Build an app that ');
	assert.equal(kept.ready(), null);
	assert.deepEqual(sent, ['Build a todo app with due dates']);
});

test('a kept prompt belongs to its conversation: a start screen drawn again still has it, another conversation does not', () => {
	const first = keptFor('s3');
	first.kept.submit('Build a todo app', false);
	const again = keptFor('s3');
	assert.equal(keptFor('s4').kept.text, null);
	assert.equal(again.kept.ready(), 'Build a todo app');
	assert.deepEqual([first.sent, again.sent], [[], ['Build a todo app']], 'once, through the screen drawn now');
});
