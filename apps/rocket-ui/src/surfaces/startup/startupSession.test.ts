// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Documents } from 'shell';

import { ROCKET_MODE_KEY } from '../mode/rocketMode';
import { openSessionInGroup, openStartupSession } from './startupSession';
import type { StartupPrefs } from './startupSession';

/** A real Documents with `uris` restored into one group and the first focused. */
function restored(uris: string[]): Documents {
	const docs = new Documents();
	for (const uri of uris) docs.openStaticDocument(uri, uri);
	if (uris.length) docs.setActiveEditor(docs.getState().activeGroupId, 0);
	return docs;
}
let minted = 0;
const newSession = () => ({ sessionId: `s${++minted}`, title: 'New session' });
const agentTabs = (docs: Documents) => Object.values(docs.getState().editors).filter((e) => e?.documentUri.startsWith('tool:agent/')).length;
function focused(docs: Documents): string | undefined {
	const { editors, groups, activeGroupId } = docs.getState();
	const group = groups[activeGroupId]!;
	return editors[group.editorIds[group.activeEditorIndex]!]?.documentUri;
}
/** Runs the startup rule with the stored mode (undefined: never chose) and a prefs load that may fail. */
function startup(docs: Documents, mode: 'coder' | 'builder' | undefined, loads = true, cancelled = false): Promise<boolean> {
	const ready = loads ? Promise.resolve() : Promise.reject(new Error('prefs failed'));
	const prefs: StartupPrefs = { ready, get: (key) => (key === ROCKET_MODE_KEY ? mode : undefined) };
	return openStartupSession(docs, prefs, newSession, () => cancelled);
}

test('a session opens when nothing was restored, and in Builder (the default) beside restored tabs with none', async () => {
	const cases: Array<[string[], 'coder' | 'builder' | undefined, boolean, number]> = [
		// restored, mode, prefs load, sessions after
		[[], 'coder', true, 1],
		[['tool:apps/notes'], 'coder', true, 0],
		[['tool:apps/notes'], 'builder', true, 1],
		[['tool:apps/notes'], undefined, true, 1],
		[['tool:apps/notes', 'tool:agent/old'], 'builder', true, 1],
		[['tool:apps/notes'], 'builder', false, 0],
		[[], 'builder', false, 1],
	];
	for (const [uris, mode, loads, sessions] of cases) {
		const docs = restored(uris);
		assert.equal(await startup(docs, mode, loads), true);
		assert.equal(agentTabs(docs), sessions, `${uris.join(',') || 'nothing'} / ${mode} / ${loads ? 'loaded' : 'failed'}`);
	}
});

test('a new session is focused when it is alone; beside restored tabs, the one left focused keeps the focus', async () => {
	const empty = restored([]);
	await startup(empty, 'builder');
	assert.match(focused(empty) ?? '', /^tool:agent\//);
	const docs = restored(['file:/a.ts', 'tool:apps/notes']);
	await startup(docs, 'builder');
	assert.equal(focused(docs), 'file:/a.ts');
});

test('a bootstrap cancelled while it waits for the prefs opens nothing and is not ready (StrictMode double effect)', async () => {
	const docs = restored([]);
	assert.equal(await startup(docs, 'builder', true, true), false);
	assert.equal(agentTabs(docs), 0);
});

test("the empty pane's New session opens in that pane's group, not the active one, and only once", () => {
	const docs = new Documents();
	const a = docs.getState().activeGroupId;
	docs.openStaticDocument('tool:apps/notes', 'Notes');
	const b = docs.splitGroup(a, 'horizontal');
	docs.setActiveGroup(a);
	assert.equal(openSessionInGroup(docs, b, newSession), true);
	assert.equal(openSessionInGroup(docs, b, newSession), false);
	const { groups } = docs.getState();
	assert.deepEqual([groups[a]!.editorIds.length, groups[b]!.editorIds.length, agentTabs(docs)], [1, 1, 1]);
});
