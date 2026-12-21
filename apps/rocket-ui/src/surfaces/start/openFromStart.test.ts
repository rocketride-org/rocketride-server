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
// OPEN FROM START — the Builder start tab's click rules, over a real Documents
// =============================================================================
//
// BuilderStart's cards call openFromStart(docs, sessionId, uri, label, newTab) with
// newTab = opensBehind(e, sent, draft). These cases drive openFromStart against a
// real Documents (no vfs), so the tab moves are Documents' own verbs, and check
// the pure rules: wantsNewTab, opensBehind, showsTarget and sendsOnEnter.

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type React from 'react';
import { Documents, type LayoutNode } from 'shell';
import { STARTERS, afterTheClick, isBareStarter, openFromStart, opensBehind, sendsOnEnter, showsTarget, wantsNewTab } from './BuilderStart';

const START = 'tool:agent/s1';
const APP = 'tool:apps/daybook';
/** The app as show_view opens it: by its folder. */
const APP_BY_FOLDER = 'tool:apps/daybook/daybook-ui';
const WIZARD = 'tool:apps/newapp';

/** The groups left to right: each one's tabs by document, the one it shows, and whether it is the active group. */
function layout(docs: Documents): Array<{ tabs: string[]; shows: string; active: boolean }> {
	const state = docs.getState();
	const leaves = (node: LayoutNode): string[] => (node.type === 'leaf' ? [node.groupId] : node.children.flatMap(leaves));
	return leaves(state.rootNode).map((id) => {
		const group = state.groups[id]!;
		const tabs = group.editorIds.map((e) => state.editors[e]!.documentUri);
		return { tabs, shows: tabs[group.activeEditorIndex] ?? '', active: state.activeGroupId === id };
	});
}

/** A Documents holding only the start tab (the startup case). */
function startAlone(): { docs: Documents; group: string } {
	const docs = new Documents();
	docs.openStaticDocument(START, 'Session');
	return { docs, group: docs.getState().activeGroupId };
}

/** A click as React hands it to a card: only the fields wantsNewTab reads. */
const click = (init: Partial<Pick<React.MouseEvent, 'metaKey' | 'ctrlKey' | 'button'>> = {}): React.MouseEvent => ({ metaKey: false, ctrlKey: false, button: 0, ...init }) as React.MouseEvent;

test('wantsNewTab: Cmd-click, Ctrl-click and middle-click ask for a new tab; a plain left click does not', () => {
	assert.equal(wantsNewTab(click()), false);
	assert.equal(wantsNewTab(click({ metaKey: true })), true);
	assert.equal(wantsNewTab(click({ ctrlKey: true })), true);
	assert.equal(wantsNewTab(click({ button: 1 })), true);
});

test('plain click on an empty session: the document replaces the start tab, in the same group and slot, and is shown', () => {
	const { docs } = startAlone();
	openFromStart(docs, 's1', WIZARD, 'Untitled', false);
	assert.deepEqual(layout(docs), [{ tabs: [WIZARD], shows: WIZARD, active: true }]);

	// the start tab in the right-hand group, the left group active: the document still lands in the start tab's group
	const split = new Documents();
	split.openStaticDocument('file:README.md', 'README');
	const left = split.getState().activeGroupId;
	const right = split.splitGroup(left, 'horizontal', 'after');
	split.openStaticDocument(START, 'Session', undefined, right);
	split.setActiveEditor(left, 0);
	openFromStart(split, 's1', APP, 'Daybook', false);
	assert.deepEqual(layout(split), [
		{ tabs: ['file:README.md'], shows: 'file:README.md', active: false },
		{ tabs: [APP], shows: APP, active: true },
	]);
});

test('the app already open (by folder or by its own uri): its tab is focused and the start tab closes; no second tab', () => {
	// by folder, in the same group
	const { docs } = startAlone();
	docs.openStaticDocument(APP_BY_FOLDER, 'Daybook');
	docs.setActiveEditor(docs.getState().activeGroupId, 0);
	openFromStart(docs, 's1', APP, 'Daybook', false);
	assert.deepEqual(layout(docs), [{ tabs: [APP_BY_FOLDER], shows: APP_BY_FOLDER, active: true }]);

	// by its own uri, in another group
	const two = startAlone();
	const other = two.docs.splitGroup(two.group, 'horizontal', 'after');
	two.docs.openStaticDocument(APP, 'Daybook', undefined, other);
	two.docs.setActiveEditor(two.group, 0);
	openFromStart(two.docs, 's1', APP, 'Daybook', false);
	const after = layout(two.docs);
	assert.deepEqual(
		after.filter((g) => g.tabs.length > 0),
		[{ tabs: [APP], shows: APP, active: true }]
	);
	assert.equal(two.docs.getState().documents[START], undefined, 'the start tab is closed');
});

test('a new-tab click (Cmd/Ctrl/middle): the document opens behind and the start tab stays, shown', () => {
	const { docs } = startAlone();
	openFromStart(docs, 's1', APP, 'Daybook', wantsNewTab(click({ metaKey: true })));
	assert.deepEqual(layout(docs), [{ tabs: [START, APP], shows: START, active: true }]);

	const middle = startAlone();
	openFromStart(middle.docs, 's1', WIZARD, 'Untitled', wantsNewTab(click({ button: 1 })));
	assert.deepEqual(layout(middle.docs), [{ tabs: [START, WIZARD], shows: START, active: true }]);
});

test('a new-tab click on an app already open: nothing changes, the start tab stays shown', () => {
	const { docs } = startAlone();
	docs.openStaticDocument(APP_BY_FOLDER, 'Daybook');
	docs.setActiveEditor(docs.getState().activeGroupId, 0);
	const before = docs.getState();
	openFromStart(docs, 's1', APP, 'Daybook', true);
	assert.equal(docs.getState(), before, 'no state change at all');
	assert.deepEqual(layout(docs), [{ tabs: [START, APP_BY_FOLDER], shows: START, active: true }]);
});

test('the app open in two groups: the copy in the active group is the one focused', () => {
	const docs = new Documents();
	docs.openStaticDocument('file:README.md', 'README');
	const left = docs.getState().activeGroupId;
	docs.openStaticDocument(APP, 'Daybook', undefined, left);
	const right = docs.splitGroup(left, 'horizontal', 'after');
	docs.openStaticDocument(START, 'Session', undefined, right);
	docs.openStaticDocument(APP_BY_FOLDER, 'Daybook', undefined, right);
	docs.setActiveEditor(left, 0); // the left group shows README, not its copy of the app
	docs.setActiveEditor(right, 0);
	openFromStart(docs, 's1', APP, 'Daybook', false);
	assert.deepEqual(layout(docs), [
		{ tabs: ['file:README.md', APP], shows: 'file:README.md', active: false },
		{ tabs: [APP_BY_FOLDER], shows: APP_BY_FOLDER, active: true },
	]);
});

test('Blank app never matches the by-folder tab of an app whose id is newapp', () => {
	const { docs } = startAlone();
	docs.openStaticDocument('tool:apps/newapp/newapp-ui', 'Newapp');
	docs.setActiveEditor(docs.getState().activeGroupId, 0);
	openFromStart(docs, 's1', WIZARD, 'Untitled', false);
	assert.deepEqual(layout(docs), [{ tabs: ['tool:apps/newapp/newapp-ui', WIZARD], shows: WIZARD, active: true }]);
});

test('a draft in the composer (BuilderStart passes newTab = true): a plain click opens behind and keeps the start tab', () => {
	const { docs } = startAlone();
	const draft = 'make me a todo app';
	openFromStart(docs, 's1', APP, 'Daybook', opensBehind(click(), false, draft));
	assert.deepEqual(layout(docs), [{ tabs: [START, APP], shows: START, active: true }]);
});

/** a.md, the start tab, b.md in one group, the start tab shown. */
function startInMiddle(): Documents {
	const docs = new Documents();
	docs.openStaticDocument('file:a.md', 'a');
	docs.openStaticDocument(START, 'Session');
	docs.openStaticDocument('file:b.md', 'b');
	docs.setActiveEditor(docs.getState().activeGroupId, 1);
	return docs;
}

test('the start tab not last in its group: the document is appended at the end, so the slot is not exact (a known limit)', () => {
	const docs = startInMiddle();
	openFromStart(docs, 's1', APP, 'Daybook', false);
	assert.deepEqual(layout(docs)[0]!.tabs, ['file:a.md', 'file:b.md', APP]);
	assert.equal(docs.getState().documents[START], undefined, 'the start tab is closed');
});

// Documents.closeEditor clamps the active index to the shorter list and THEN decrements it when it was
// past the closed tab, so closing a tab before the active LAST tab would show the tab before it.
// openFromStart focuses the target's editor again after closing the start tab, so it stays shown.
test('the start tab not last in its group: the opened document is the one shown', () => {
	const docs = startInMiddle();
	openFromStart(docs, 's1', APP, 'Daybook', false);
	assert.equal(layout(docs)[0]!.shows, APP);
});

test('the start tab before an app already open in its group: the app is the one shown after the start tab closes', () => {
	const docs = new Documents();
	docs.openStaticDocument(START, 'Session');
	docs.openStaticDocument('file:x.md', 'x');
	docs.openStaticDocument(APP_BY_FOLDER, 'Daybook');
	docs.setActiveEditor(docs.getState().activeGroupId, 0);
	openFromStart(docs, 's1', APP, 'Daybook', false);
	assert.deepEqual(layout(docs), [{ tabs: ['file:x.md', APP_BY_FOLDER], shows: APP_BY_FOLDER, active: true }]);
});

test('no start tab for this session (already closed): the document opens and nothing else is closed', () => {
	const docs = new Documents();
	docs.openStaticDocument('tool:agent/other', 'Other');
	openFromStart(docs, 's1', APP, 'Daybook', false);
	assert.deepEqual(layout(docs), [{ tabs: ['tool:agent/other', APP], shows: APP, active: true }]);
});

test('opensBehind: on request, with a draft, or once the first message is sent', () => {
	assert.equal(opensBehind(click(), false, ''), false);
	assert.equal(opensBehind(click(), false, '   '), false, 'whitespace is not a draft');
	assert.equal(opensBehind(click(), false, 'a todo app'), true);
	assert.equal(opensBehind(click(), true, ''), true, 'the first message is in flight: the session is not empty');
	assert.equal(opensBehind(click({ ctrlKey: true }), false, ''), true);
});

test('showsTarget: an app matches its own uri and its by-folder tabs; the wizard matches only itself', () => {
	assert.equal(showsTarget(APP, APP), true);
	assert.equal(showsTarget(APP, APP_BY_FOLDER), true);
	assert.equal(showsTarget(APP, 'tool:apps/daybook2'), false);
	assert.equal(showsTarget(APP, 'tool:apps/daybook2/ui'), false);
	assert.equal(showsTarget(WIZARD, WIZARD), true);
	assert.equal(showsTarget(WIZARD, 'tool:apps/newapp/newapp-ui'), false);
	assert.equal(showsTarget('file:a.md', 'file:a.md/b'), false, 'only app uris match by folder');
});

test('sendsOnEnter: Enter sends; Shift+Enter, IME composition and the Enter that commits a candidate do not', () => {
	const key = (init: { key?: string; shiftKey?: boolean; keyCode?: number; isComposing?: boolean } = {}) => ({ key: init.key ?? 'Enter', shiftKey: init.shiftKey ?? false, keyCode: init.keyCode ?? 13, nativeEvent: { isComposing: init.isComposing ?? false } });
	assert.equal(sendsOnEnter(key()), true);
	assert.equal(sendsOnEnter(key({ shiftKey: true })), false);
	assert.equal(sendsOnEnter(key({ isComposing: true })), false);
	assert.equal(sendsOnEnter(key({ keyCode: 229 })), false, "Safari's committing Enter");
	assert.equal(sendsOnEnter(key({ key: 'a', keyCode: 65 })), false);
});

test('a start tab split into two panes: a card click opens in the pane clicked, since the pane takes the click first and the card acts after it', async () => {
	const docs = new Documents();
	docs.openStaticDocument(START, 'Session');
	const left = docs.getState().activeGroupId;
	// step: the split copies the start tab into a second pane, which becomes the active one
	const right = docs.splitGroupWithDocument(left, 'horizontal');
	assert.equal(docs.getState().activeGroupId, right);
	// step: a click on the left pane's card: the card's handler runs, then the pane's (React bubbles it), then the press
	const order: string[] = [];
	afterTheClick(() => {
		order.push('press');
		openFromStart(docs, 's1', WIZARD, 'Untitled', false);
	})(click());
	order.push('pane');
	docs.setActiveGroup(left);
	await Promise.resolve();
	assert.deepEqual(order, ['pane', 'press']);
	assert.deepEqual(layout(docs), [
		{ tabs: [WIZARD], shows: WIZARD, active: true },
		{ tabs: [START], shows: START, active: false },
	]);
});

test('each starting point fills the box with its own words and "that", and those words alone cannot be sent', () => {
	assert.deepEqual(
		STARTERS.map((s) => s.label),
		['Build an app', 'Build a dashboard', 'Build a chatbot']
	);
	for (const s of STARTERS) {
		assert.equal(s.fill, `${s.label} that `);
		assert.equal(isBareStarter(s.fill), true);
	}
	assert.equal(isBareStarter('Build an app that'), true);
	assert.equal(isBareStarter('Build an app that tracks invoices'), false);
	assert.equal(isBareStarter('Build an app'), false, 'a sentence of its own is sent');
});
