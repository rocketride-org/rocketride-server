// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * When a connection's row is written, where a connection moves once its
 * agent is read, and when the row it moved from may go
 * (core/connectionRules.ts).
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { movedKey, placeholderConfirmed, placeholderRemovable, rowWanted } from '../src/core/connectionRules';
import type { AgentSessionMeta } from '../src/core/history';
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

/** One conversation kept under the pipe's address. */
const kept: AgentSessionMeta = { sessionId: 'session-1', title: 'Claim 42', date: 1, group: 'acme.desk' };

/** A tree as read: the pipe's row (with the given conversations) and the source's. */
const treeWith = (conversations: AgentSessionMeta[]) => [
	{ group: { id: 'acme.desk', title: 'acme.desk', date: 1 }, conversations },
	{ group: { id: 'acme.desk.chat_1', title: 'Desk', date: 2 }, conversations: [] },
];

test('placeholderRemovable: a tree not read yet never removes, whatever it holds', () => {
	// The tree before the first read settles: empty, so the pipe's row is not in it
	assert.equal(placeholderRemovable([], false, 'acme.desk'), false);
	// Even a row it shows empty is not removed until a read has set the tree
	assert.equal(placeholderRemovable(treeWith([]), false, 'acme.desk'), false);
});

test('placeholderRemovable: a read tree that does not hold the row leaves it alone', () => {
	assert.equal(placeholderRemovable([], true, 'acme.desk'), false);
	assert.equal(placeholderRemovable(treeWith([]), true, 'globex.other'), false);
});

test('placeholderRemovable: a row holding a conversation stays; only a read, empty row goes', () => {
	assert.equal(placeholderRemovable(treeWith([kept]), true, 'acme.desk'), false);
	assert.equal(placeholderRemovable(treeWith([]), true, 'acme.desk'), true);
});

/** A store stand-in that answers as given and records which addresses it was asked about. */
function storeAnswering(answer: () => Promise<boolean>) {
	// step: every question is recorded, so a test can tell the store was never asked
	const asked: string[] = [];
	const holds = (id: string) => {
		asked.push(id);
		return answer();
	};
	return { asked, holds };
}

test('placeholderConfirmed: a row the tree shows empty goes only when the store confirms none is kept under it', async () => {
	// The store reads its whole catalog: nothing under the pipe, so the row goes
	const empty = storeAnswering(() => Promise.resolve(false));
	assert.equal(await placeholderConfirmed(treeWith([]), true, 'acme.desk', empty.holds), true);
	assert.deepEqual(empty.asked, ['acme.desk']);
	// Older conversations the tree did not read are still stored there: the row stays
	const older = storeAnswering(() => Promise.resolve(true));
	assert.equal(await placeholderConfirmed(treeWith([]), true, 'acme.desk', older.holds), false);
});

test('placeholderConfirmed: a store read that fails, or throws, keeps the row', async () => {
	const failed = storeAnswering(() => Promise.reject(new Error('store timed out')));
	assert.equal(await placeholderConfirmed(treeWith([]), true, 'acme.desk', failed.holds), false);
	const thrown = storeAnswering(() => {
		throw new Error('not configured');
	});
	assert.equal(await placeholderConfirmed(treeWith([]), true, 'acme.desk', thrown.holds), false);
});

test('placeholderConfirmed: a tree that says the row is not empty, not read or not there never asks the store', async () => {
	const store = storeAnswering(() => Promise.resolve(false));
	assert.equal(await placeholderConfirmed(treeWith([kept]), true, 'acme.desk', store.holds), false);
	assert.equal(await placeholderConfirmed(treeWith([]), false, 'acme.desk', store.holds), false);
	assert.equal(await placeholderConfirmed([], true, 'acme.desk', store.holds), false);
	assert.deepEqual(store.asked, []);
});
