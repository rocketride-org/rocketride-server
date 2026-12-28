// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** node:test suite for what Builder's stage shows, and which document a conversation keeps beside it. */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { DocumentsState } from 'shell';
import { closeBeside, keepBeside, sessionBeside, setStage, stageOf, stageViews } from './stagePlace';

const CHAT = 'tool:agent/one';
const OTHER = 'tool:agent/two';
const APP = 'tool:apps/acme.invoices/invoices';
const PIPE = 'orders.pipe';

/** State over groups of document uris (an editor's id is its uri), each showing its `active` one; the first group is active. */
function state(groups: Array<{ uris: string[]; active?: number }>, beside: Record<string, string | null> = {}): DocumentsState {
	const uris = groups.flatMap((g) => g.uris);
	return {
		activeGroupId: 'g0',
		groups: Object.fromEntries(groups.map((g, i) => [`g${i}`, { id: `g${i}`, editorIds: g.uris, activeEditorIndex: g.active ?? 0 }])),
		editors: Object.fromEntries(uris.map((uri) => [uri, { id: uri, documentUri: uri, ...(uri in beside ? { viewState: { beside: beside[uri] } } : {}) }])),
	} as unknown as DocumentsState;
}

const shown = (s: DocumentsState, last?: string): Array<string | undefined> => {
	const pick = stageOf(s, last);
	return [pick.chat?.uri, pick.beside?.uri];
};

test('a chat with an app beside it in Coder shows both; an app behind it in the same group stays hidden', () => {
	assert.deepEqual(shown(state([{ uris: [CHAT] }, { uris: [APP] }])), [CHAT, APP]);
	assert.deepEqual(shown(state([{ uris: [CHAT, APP] }])), [CHAT, undefined]);
	const split = state([{ uris: ['copy'] }, { uris: [CHAT] }, { uris: [APP] }], { [CHAT]: APP });
	split.editors.copy = { ...split.editors.copy, documentUri: CHAT };
	assert.deepEqual(shown(split), [CHAT, APP], 'a second tab of the same session shows its app too');
});

test('each session shows the document it keeps, and never one another session keeps', () => {
	const groups = [{ uris: [CHAT, OTHER] }, { uris: [PIPE, APP], active: 1 }];
	assert.deepEqual(shown(state(groups, { [CHAT]: PIPE, [OTHER]: APP })), [CHAT, PIPE]);
	assert.deepEqual(shown(state([{ ...groups[0], active: 1 }, groups[1]], { [CHAT]: APP })), [OTHER, undefined]);
});

test('a session started on the stage starts alone, though the app in the other pane belongs to no open session', () => {
	const s = state([{ uris: [CHAT] }, { uris: [APP] }]);
	assert.equal(stageOf(s, undefined, new Set([APP])).beside, undefined);
	assert.equal(stageOf(s, undefined, new Set([CHAT, APP])).beside?.uri, APP, 'one that came from Coder keeps what was next to it');
});

test('whatever is opened shows, beside the session shown last', () => {
	const opened = state([{ uris: [CHAT, OTHER, PIPE], active: 2 }]);
	assert.deepEqual(shown(opened, OTHER), [OTHER, PIPE]);
	assert.deepEqual(shown(opened), [undefined, PIPE], 'no session was shown: it has the stage alone');
	const kept = state([{ uris: [CHAT, OTHER, APP], active: 2 }], { [CHAT]: APP });
	assert.deepEqual(shown(kept, OTHER), [OTHER, APP], 'opening an app another session keeps does not leave this session');
	assert.deepEqual(shown(kept), [CHAT, APP], 'after a reload, the session that keeps it');
});

test('closing closes the document, unless its unsaved edits are kept, and the conversation stays', async () => {
	let s = state([{ uris: [CHAT] }, { uris: [APP] }]);
	const active: Array<[string, number]> = [];
	const closed: string[] = [];
	const docs = {
		getState: () => s,
		updateEditorViewState: (id: string, viewState: Record<string, unknown>) => {
			s = { ...s, editors: { ...s.editors, [id]: { ...s.editors[id], viewState } } };
		},
		setActiveEditor: (groupId: string, index: number) => void active.push([groupId, index]),
		requestCloseEditor: async (id: string) => {
			if (keep) return false;
			closed.push(id);
			return true;
		},
	};
	let keep = true;
	keepBeside(docs, CHAT, APP);
	assert.deepEqual(shown(s), [CHAT, APP]);
	setStage(true, CHAT);
	await closeBeside(docs);
	assert.deepEqual(shown(s), [CHAT, APP], 'the person kept it');
	keep = false;
	await closeBeside(docs);
	setStage(false, undefined);
	assert.deepEqual(shown(s), [CHAT, undefined]);
	assert.deepEqual(active[0], ['g0', 0], 'the conversation is the active editor again');
	assert.deepEqual(closed.splice(0), [APP]);
	s = state([{ uris: [CHAT] }, { uris: [APP, PIPE] }]);
	keepBeside(docs, CHAT, 'tool:apps/acme.invoices');
	keepBeside(docs, CHAT, PIPE);
	keepBeside(docs, CHAT, APP);
	assert.deepEqual(
		stageViews(s, CHAT).map((v) => v.uri),
		[APP, PIPE],
		'an app opened by id and by folder is one view'
	);
	setStage(true, CHAT);
	await closeBeside(docs, PIPE);
	assert.deepEqual(closed.splice(0), [PIPE], 'a tab that is not shown closes on its own');
	assert.deepEqual(s.editors[CHAT].viewState?.views, [APP], 'and is no longer a tab, though a Coder pane may still hold it');
	keepBeside(docs, CHAT, PIPE);
	keepBeside(docs, CHAT, APP);
	active.length = 0;
	await closeBeside(docs);
	assert.deepEqual([active, closed.splice(0)], [[['g1', 1]], [APP]], 'the next one takes its place');
	setStage(false, undefined);
	s = { ...s, editors: { [CHAT]: s.editors[CHAT] } };
	keepBeside(docs, CHAT, PIPE);
	assert.deepEqual(s.editors[CHAT].viewState?.views, [PIPE], 'a document that was closed is forgotten');
	s = state([{ uris: [APP] }]);
	await closeBeside(docs);
	assert.deepEqual(closed, [APP], 'with its conversation deleted, the document itself closes');
});

test('with a document or an app shared, the stage means its own', () => {
	const B = 'tool:agent/b';
	const s = state([{ uris: [CHAT, B] }, { uris: [PIPE] }, { uris: [APP] }]);
	for (const id of [CHAT, B]) s.editors[id].viewState = { beside: APP, views: [PIPE, APP] };
	s.editors.copy = { ...s.editors[PIPE], id: 'copy' };
	s.groups.g2.editorIds.push('copy');
	assert.equal(stageViews(s, CHAT, 'copy')[0].id, 'copy', 'the copy on the stage, not the first one');
	setStage(true, B);
	const active = { ...s, activeGroupId: 'g2' };
	assert.equal(sessionBeside(active, 'acme.invoices'), 'b');
	setStage(true, CHAT);
	assert.notEqual(sessionBeside(active, 'acme.invoices'), 'b');
	setStage(false, undefined);
});
