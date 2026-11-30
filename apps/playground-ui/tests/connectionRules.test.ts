// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * When a connection's row is written and where a connection moves once its
 * agent is read (core/connectionRules.ts).
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { movedKey, rowWanted } from '../src/core/connectionRules';
import { describeSources, pickSource } from '../src/core/sources';

/** One agent with a chat source, as the contract read describes it. */
const sources = describeSources({ 'acme.desk.chat_1': { nodeId: 'chat_1', name: 'chat_1', title: 'Chat', kind: 'request', entry: 'data', lanes: ['questions'] } });

/** The source a pipe's address picks: its only one. */
const chat = pickSource(sources, 'acme.desk');

test('rowWanted: an open writes the row even when nothing about the agent changed', () => {
	const group = { title: 'Desk', icon: 'https://x/i.svg', subtitle: undefined };
	assert.equal(rowWanted(group, { name: 'Desk', icon: 'https://x/i.svg' }, true), true);
	assert.equal(rowWanted(group, { name: 'Desk', icon: 'https://x/i.svg' }, false), false);
});

test('rowWanted: a read that is not an open repairs a missing row or a changed name, icon or way', () => {
	const group = { title: 'Desk', icon: 'https://x/i.svg', subtitle: 'chat_1' };
	assert.equal(rowWanted(undefined, { name: 'Desk' }, false), true);
	assert.equal(rowWanted(group, { name: 'Help Desk', icon: 'https://x/i.svg', way: 'chat_1' }, false), true);
	assert.equal(rowWanted(group, { name: 'Desk', way: 'chat_1' }, false), true);
	assert.equal(rowWanted(group, { name: 'Desk', icon: 'https://x/i.svg', way: 'webhook_1' }, false), true);
	assert.equal(rowWanted(group, { name: 'Desk', icon: 'https://x/i.svg', way: 'chat_1' }, false), false);
});

test('movedKey: a pipe open on a New conversation moves to its source on its first read', () => {
	assert.equal(movedKey(chat, 'acme.desk', null, true), 'acme.desk.chat_1');
});

test('movedKey: a re-read, an older conversation, a source already keyed and an agent with no source stay', () => {
	assert.equal(movedKey(chat, 'acme.desk', null, false), null);
	assert.equal(movedKey(chat, 'acme.desk', 'session-1', true), null);
	assert.equal(movedKey(chat, 'acme.desk.chat_1', null, true), null);
	assert.equal(movedKey(null, 'acme.desk', null, true), null);
});
