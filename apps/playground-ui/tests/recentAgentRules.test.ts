// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * When an agent's row is written, where an agent moves once its
 * agent is read, and when the row it moved from may go
 * (core/recentAgentRules.ts).
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as rulesModule from '../src/core/recentAgentRules';
import { movedKey, placeholderRemovable, rowWanted } from '../src/core/recentAgentRules';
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

test('openedFromRow: clicking the row of the agent that is shown opens it again in a new pane, so its opening asks again', () => {
	// Read loosely, so a missing function fails this assertion rather than the import
	const openedFromRow = (rulesModule as Record<string, unknown>).openedFromRow as ((cur: { agentId: string | null; sessionId: string | null; fresh: number }, agentId: string, sessionId: string | null) => { agentId: string | null; sessionId: string | null; fresh: number }) | undefined;
	// The pane's key, as the app draws it
	const paneKey = (s: { agentId: string | null; sessionId: string | null; fresh: number }) => `${s.agentId}|${s.sessionId ?? 'new'}|${s.fresh}`;
	// "Steak locations" shown on a New conversation after its opening's screen was cancelled; its row has no conversation yet
	const shown = { agentId: 'connlive_b.steak_loc.chat_1', sessionId: null, fresh: 1 };
	const next = openedFromRow?.(shown, 'connlive_b.steak_loc.chat_1', null);
	assert.ok(next && paneKey(next) !== paneKey(shown), 'the shown agent is opened again in a new pane');
	assert.equal(next.agentId, 'connlive_b.steak_loc.chat_1');
	assert.equal(next.sessionId, null);
	// Another agent's row with a conversation opens on that conversation
	assert.deepEqual(openedFromRow?.(shown, 'acme.desk', 's-9'), { agentId: 'acme.desk', sessionId: 's-9', fresh: 2 });
});
