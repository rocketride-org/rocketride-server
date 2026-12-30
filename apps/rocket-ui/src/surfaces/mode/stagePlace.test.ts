// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** node:test suite for what Builder's stage shows, and which document a conversation keeps beside it. */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { Documents, type DocumentsState } from 'shell';
import { createDocs, destroyDocs } from '../../docs';
import { StageTabs } from './builderStage';
import { closeBeside, closeDeletedChat, keepBeside, sessionBeside, setStage, stageOf, stageViews } from './stagePlace';

const CHAT = 'tool:agent/one';
const OTHER = 'tool:agent/two';
const APP = 'tool:apps/acme.invoices/invoices';
const PIPE = 'orders.pipe';

/** State over groups of document uris (an editor's id is its uri), each showing its `active` one; the first group is active. */
function state(groups: Array<{ uris: string[]; active?: number }>, beside: Record<string, string | null> = {}): DocumentsState {
	const uris = groups.flatMap((g) => g.uris);
	return {
		activeGroupId: 'g0',
		documents: {},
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
		closeEditor: () => undefined,
		saveDocument: async () => undefined,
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
	assert.deepEqual(s.editors[CHAT].viewState?.views, [APP], 'and is no longer a tab');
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

test('closing closes every editor of the view: the app open by its id too, and a copy in another pane, but no other document', async () => {
	const BY_ID = 'tool:apps/acme.invoices';
	let s = state([{ uris: [CHAT] }, { uris: [BY_ID, APP, PIPE], active: 1 }, { uris: ['copy', 'tool:apps/acme.invoices2'] }], { [CHAT]: APP });
	s.editors.copy = { ...s.editors.copy, documentUri: APP };
	const closed: string[] = [];
	setStage(true, CHAT);
	await closeBeside({
		getState: () => s,
		updateEditorViewState: (id, viewState) => void (s = { ...s, editors: { ...s.editors, [id]: { ...s.editors[id], viewState } } }),
		setActiveEditor: () => undefined,
		requestCloseEditor: async (id) => !!closed.push(id),
		closeEditor: () => undefined,
		saveDocument: async () => undefined,
	});
	setStage(false, undefined);
	assert.deepEqual(closed, [BY_ID, 'copy', APP], 'the one on the stage last');
});

/** A real Documents: two chats in one group, `PIPE` with unsaved edits in two groups, and an app. */
function builderDocs(): { docs: Documents; open(): string[] } {
	const docs = new Documents();
	for (const uri of [CHAT, OTHER, APP, 'shared.pipe', PIPE]) docs.openStaticDocument(uri, uri);
	const { activeGroupId } = docs.getState();
	docs.splitGroupWithDocument(activeGroupId, 'horizontal');
	const pipe = docs.getState().documents[PIPE];
	Object.assign(pipe, { static: false, dirty: true });
	const keep = (chat: string, views: string[]): void => {
		const id = Object.values(docs.getState().editors).find((e) => e.documentUri === chat)!.id;
		for (const view of views) keepBeside(docs, id, view);
	};
	keep(CHAT, ['shared.pipe', APP, PIPE]);
	keep(OTHER, ['shared.pipe']);
	return { docs, open: () => Object.values(docs.getState().editors).map((e) => e.documentUri).sort() };
}

test('a cancelled question about unsaved edits leaves every copy open; answered, all of them close', async () => {
	const { docs, open } = builderDocs();
	const before = open();
	const pipe = Object.values(docs.getState().editors).find((e) => e.documentUri === PIPE)!.id;
	await closeBeside(docs, pipe, async () => false);
	assert.deepEqual(open(), before);
	await closeBeside(docs, pipe, async () => true);
	assert.deepEqual(open(), before.filter((uri) => uri !== PIPE));
});

test('deleting a chat in Builder closes the documents only it kept, and one with unsaved edits stays when the person cancels; in Coder only the chat closes', async () => {
	const coder = builderDocs();
	await closeDeletedChat(coder.docs, CHAT, async () => true);
	assert.deepEqual(coder.open(), [PIPE, PIPE, 'shared.pipe', OTHER, APP].sort());
	setStage(true, undefined);
	for (const answer of [false, true]) {
		const { docs, open } = builderDocs();
		await closeDeletedChat(docs, CHAT, async () => answer);
		assert.deepEqual(open(), [...(answer ? [] : [PIPE, PIPE]), 'shared.pipe', OTHER].sort());
	}
	setStage(false, undefined);
});

test('with two apps in the tabs, what the shown one is doing is said in its own tab, once', () => {
	const docs = createDocs(null as never);
	for (const uri of [CHAT, 'tool:apps/first', 'tool:apps/second']) docs.openStaticDocument(uri, uri);
	const at = (uri: string): number => docs.getState().groups[docs.getState().activeGroupId].editorIds.findIndex((id) => docs.getState().editors[id].documentUri === uri);
	const { activeGroupId, groups } = docs.getState();
	const chat = groups[activeGroupId].editorIds[at(CHAT)];
	docs.updateEditorViewState(chat, { beside: 'tool:apps/first', views: ['tool:apps/first', 'tool:apps/second'] });
	docs.setActiveEditor(activeGroupId, at('tool:apps/first'));
	setStage(true, chat);
	const html = renderToStaticMarkup(createElement(StageTabs, { title: 'First', titleStyle: {}, status: 'Building…' }));
	setStage(false, undefined);
	destroyDocs();
	const said = html.indexOf('>Building…<');
	assert.ok(said > html.indexOf('>tool:apps/first<') && said < html.indexOf('>tool:apps/second<'), html);
	assert.equal(html.split('>Building…<').length, 2);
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
