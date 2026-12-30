// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type React from 'react';
import { Documents, type LayoutNode } from 'shell';
import { openFromStart, opensBehind, sendsOnEnter } from './BuilderStart';
import { IDEAS, ideaIn, missingMedia } from './StartShelf';
import { coverFacts, poseOf, withRecorded } from './AppCover';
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

test('the box holds an idea while a sentence of its prompt stands, so what is said of it does not go as the person changes it', () => {
	for (const idea of IDEAS) assert.equal(ideaIn(`${idea.prompt.replace('Build', 'Make')} In euros.`), idea);
	for (const text of ['', 'Build a poster']) assert.equal(ideaIn(text), undefined);
});

test('an idea that needs a media model says so until one is on that can run, and never before the models are read', () => {
	const poster = IDEAS.find((idea) => idea.needs === 'image');
	const node = { service: 'n', kind: 'image', title: 'N', models: { kind: 'listed', offers: [{ model: 'm', title: 'M' }], retired: [], default: 'm' }, connection: null, connectionText: '' } as const;
	const on = { image: { service: 'n', model: 'm' } };
	assert.equal(missingMedia(poster, undefined, {}), undefined);
	assert.equal(missingMedia(poster, [node], {}), 'image');
	assert.equal(missingMedia(poster, [node], on), undefined);
	assert.equal(missingMedia(poster, [{ ...node, credentialType: 'openai' }], on), 'image', 'its connection cannot serve');
	assert.equal(missingMedia(IDEAS[0], [node], {}), undefined);
});

test("an app with no picture gets a cover from its own files: what it holds, and its accent but never a grey", () => {
	assert.deepEqual(coverFacts('const H = 145, H2 = 50; <canvas /> requestAnimationFrame(tick); e.key === "ArrowLeft"'), { kind: 'game', accent: 'oklch(0.63 0.14 145)' });
	assert.deepEqual(coverFacts(`<input type="file" /> <Chat /> '--rr-brand': '#777777', '--accent': '#0f766e'`), { kind: 'files', accent: 'hsl(175, 60%, 52%)' });
	assert.deepEqual(coverFacts('<div />'), { kind: 'screen', accent: undefined });
	assert.equal(coverFacts('<canvas /> requestAnimationFrame(draw) <table>').kind, 'figures', 'a canvas that only moves is no game');
});

test('the recorded cover wins over the files, which never read a kind from a name; without a pose the name picks one', () => {
	const files = coverFacts('const H = 145; <table> Shop calendar, map, tasks and search');
	assert.equal(files.kind, 'figures');
	assert.deepEqual(withRecorded(files, 'game:snake'), { kind: 'game', pose: 'snake', accent: files.accent });
	for (const none of [undefined, 'spaceship']) assert.equal(withRecorded(files, none), files);
	assert.equal(coverFacts('Shop calendar, map, tasks and search').kind, 'screen');
	assert.equal(coverFacts('{"provider": "webhook"}', false).kind, 'endpoint');
	const kindOf = (...nodes: string[]) => coverFacts(nodes.map((name) => `{"provider": "${name}"}`).join()).kind;
	assert.deepEqual(['rocketride.image_generate_openai', 'image_generate_openai', 'rocketride.tts_openai', 'rocketride.video_composer', 'rocketride.parse'].map((name) => kindOf(name)), ['image', 'image', 'audio', 'video', 'files']);
	assert.equal(kindOf('rocketride.embedding_openai', 'rocketride.image_vision_openai'), 'pipeline');
	assert.equal(coverFacts('<Chat /> {"provider": "rocketride.parse"}').kind, 'chat');
	assert.equal(poseOf('game', 'snake', 'Any'), 'snake');
	assert.equal(poseOf('game', 'chess', 'Any'), poseOf('game', undefined, 'Any'));
});
