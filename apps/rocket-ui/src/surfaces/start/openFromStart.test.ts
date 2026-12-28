// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type React from 'react';
import { Documents, type LayoutNode } from 'shell';
import { isBareStarter, openFromStart, opensBehind, sendsOnEnter, STARTERS } from './BuilderStart';
import { showsTarget } from '../mode/stagePlace';

const START = 'tool:agent/s1';
const APP = 'tool:apps/daybook';
/** The app as show_view opens it: by its folder. */
const APP_BY_FOLDER = 'tool:apps/daybook/daybook-ui';

/** The groups left to right: each one's tabs, the tab it shows, and whether it is the active group. */
function layout(docs: Documents): Array<{ tabs: string[]; shows: string; active: boolean }> {
	const state = docs.getState();
	const leaves = (node: LayoutNode): string[] => (node.type === 'leaf' ? [node.groupId] : node.children.flatMap(leaves));
	return leaves(state.rootNode).map((id) => {
		const group = state.groups[id]!;
		const tabs = group.editorIds.map((e) => state.editors[e]!.documentUri);
		return { tabs, shows: tabs[group.activeEditorIndex] ?? '', active: state.activeGroupId === id };
	});
}

/** A Documents holding `uris` in one group, the tab at `shown` focused. */
function oneGroup(uris: string[], shown: number): Documents {
	const docs = new Documents();
	for (const uri of uris) docs.openStaticDocument(uri, uri);
	docs.setActiveEditor(docs.getState().activeGroupId, shown);
	return docs;
}

const click = (init: Partial<Pick<React.MouseEvent, 'metaKey' | 'ctrlKey' | 'button'>> = {}): React.MouseEvent => ({ metaKey: false, ctrlKey: false, button: 0, ...init }) as React.MouseEvent;

test("plain click: the document replaces the start tab in the start tab's group, though another group is active", () => {
	const docs = new Documents();
	docs.openStaticDocument('file:README.md', 'README');
	const left = docs.getState().activeGroupId;
	docs.openStaticDocument(START, 'Session', undefined, docs.splitGroup(left, 'horizontal', 'after'));
	docs.setActiveEditor(left, 0);
	openFromStart(docs, 's1', APP, 'Daybook', false);
	assert.deepEqual(layout(docs), [
		{ tabs: ['file:README.md'], shows: 'file:README.md', active: false },
		{ tabs: [APP], shows: APP, active: true },
	]);
});

// Documents.closeEditor can move the group's active index, so the opened tab is focused again after the start tab closes
test('plain click: once the start tab closes, the opened document is shown, and an app already open by folder gets no second tab', () => {
	const fresh = oneGroup(['file:a.md', START, 'file:b.md'], 1);
	openFromStart(fresh, 's1', APP, 'Daybook', false);
	assert.deepEqual(layout(fresh), [{ tabs: ['file:a.md', 'file:b.md', APP], shows: APP, active: true }]);
	const already = oneGroup([START, 'file:x.md', APP_BY_FOLDER], 0);
	openFromStart(already, 's1', APP, 'Daybook', false);
	assert.deepEqual(layout(already), [{ tabs: ['file:x.md', APP_BY_FOLDER], shows: APP_BY_FOLDER, active: true }]);
});

test('new tab: the document opens behind the start tab; already open, nothing changes at all', () => {
	const docs = oneGroup([START], 0);
	openFromStart(docs, 's1', APP, 'Daybook', true);
	assert.deepEqual(layout(docs), [{ tabs: [START, APP], shows: START, active: true }]);
	const before = docs.getState();
	openFromStart(docs, 's1', APP, 'Daybook', true);
	assert.equal(docs.getState(), before);
});

test('opensBehind: on Cmd/Ctrl/middle click, with a draft, or once the first message is sent', () => {
	assert.equal(opensBehind(click(), false, '  '), false);
	for (const init of [{ metaKey: true }, { ctrlKey: true }, { button: 1 }]) assert.equal(opensBehind(click(init), false, ''), true);
	assert.equal(opensBehind(click(), false, 'a todo app'), true);
	assert.equal(opensBehind(click(), true, ''), true);
});

test('showsTarget: an app matches its own uri and its by-folder tabs; the wizard matches only itself', () => {
	assert.equal(showsTarget(APP, APP_BY_FOLDER), true);
	assert.equal(showsTarget(APP, 'tool:apps/daybook2/ui'), false);
	assert.equal(showsTarget('tool:apps/newapp', 'tool:apps/newapp/newapp-ui'), false);
	assert.equal(showsTarget('file:a.md', 'file:a.md/b'), false);
});

test('sendsOnEnter: Enter sends; Shift+Enter and the Enter that commits an IME candidate do not', () => {
	const key = (shiftKey = false, keyCode = 13, isComposing = false) => ({ key: 'Enter', shiftKey, keyCode, nativeEvent: { isComposing } });
	assert.equal(sendsOnEnter(key()), true);
	assert.equal(sendsOnEnter(key(true)), false);
	assert.equal(sendsOnEnter(key(false, 13, true)), false);
	assert.equal(sendsOnEnter(key(false, 229)), false, "Safari's committing Enter");
});

test("a starting point's own words cannot be sent", () => {
	for (const s of STARTERS) assert.equal(isBareStarter(s.fill), true);
	assert.equal(isBareStarter('Build an app that'), true, 'the trailing space deleted');
	assert.equal(isBareStarter('Build an app that tracks invoices'), false);
});
