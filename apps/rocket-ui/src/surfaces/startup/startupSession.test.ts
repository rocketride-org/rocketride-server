// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The startup session rule ("no session exists" opens a fresh Agent conversation):
//  - Coder: a new session only when NO tab was restored;
//  - Builder: also when tabs were restored but none of them is an Agent conversation (`tool:agent/…`); the
//    new tab opens beside them and the restored active tab keeps the focus;
//  - the rule waits for the prefs however long they take, so a slow load still gets the Builder rule;
//  - a mode that failed to load applies only the Coder rule;
//  - never two sessions: a second bootstrap sees the first one's tab, and a bootstrap cancelled while it
//    waits for the prefs (StrictMode's double effect, a scope change) opens nothing.
// And the empty pane's "New session": it opens in that pane's group, whichever group is active, once.

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Documents } from 'shell';

import { ROCKET_MODE_KEY } from '../mode/rocketMode';
import { openSessionInGroup, openStartupSession } from './startupSession';
import type { StartupPrefs } from './startupSession';

// =============================================================================
// FAKES
// =============================================================================

interface Editor {
	documentUri: string;
}
interface Group {
	editorIds: string[];
	activeEditorIndex: number;
}

/** The Documents surface the rule calls, over an in-memory layout with one group. */
class FakeDocs {
	editors: Record<string, Editor> = {};
	groups: Record<string, Group> = { g1: { editorIds: [], activeEditorIndex: -1 } };
	activeGroupId = 'g1';
	opened: string[] = [];
	private next = 0;

	constructor(uris: string[] = [], activeIndex = uris.length - 1) {
		for (const uri of uris) this.add(uri);
		this.groups.g1.activeEditorIndex = activeIndex;
	}

	private add(uri: string): void {
		const id = `e${this.next++}`;
		this.editors[id] = { documentUri: uri };
		this.groups.g1.editorIds.push(id);
	}

	getState(): { editors: Record<string, Editor>; groups: Record<string, Group>; activeGroupId: string } {
		return { editors: { ...this.editors }, groups: structuredClone(this.groups), activeGroupId: this.activeGroupId };
	}

	/** Opens a tab at the end of the group and focuses it, as the shell's Documents does. */
	openStaticDocument(uri: string, _title: string): void {
		this.opened.push(uri);
		this.add(uri);
		this.groups.g1.activeEditorIndex = this.groups.g1.editorIds.length - 1;
	}

	setActiveEditor(groupId: string, index: number): void {
		this.groups[groupId].activeEditorIndex = index;
	}

	/** The URI of the focused tab. */
	active(): string | undefined {
		const g = this.groups.g1;
		return this.editors[g.editorIds[g.activeEditorIndex]]?.documentUri;
	}
}

/** The app's prefs: the stored mode (undefined: never chose) and whether loading fails. */
function prefsWith(mode: 'coder' | 'builder' | undefined, load: 'ready' | 'fail' = 'ready'): StartupPrefs {
	const ready = load === 'ready' ? Promise.resolve() : Promise.reject(new Error('prefs failed'));
	ready.catch(() => undefined);
	return { ready, get: (key) => (key === ROCKET_MODE_KEY ? mode : undefined) };
}

/** Prefs that load only when the test says so. */
function slowPrefs(mode: 'coder' | 'builder'): { prefs: StartupPrefs; release: () => void } {
	let release!: () => void;
	const ready = new Promise<void>((resolve) => (release = resolve));
	return { prefs: { ready, get: (key) => (key === ROCKET_MODE_KEY ? mode : undefined) }, release };
}

let minted = 0;
const newSession = () => ({ sessionId: `s${++minted}`, title: 'New session' });

/** Runs the rule over `docs` and `prefs`; `ready` is what the bootstrap would mark (false: cancelled). */
async function runStartup(docs: FakeDocs, prefs: StartupPrefs, cancelled: () => boolean = () => false): Promise<{ ready: boolean }> {
	return { ready: await openStartupSession(docs, prefs, newSession, cancelled) };
}

const agentTabs = (docs: FakeDocs): string[] =>
	Object.values(docs.editors)
		.map((e) => e.documentUri)
		.filter((u) => u.startsWith('tool:agent/'));

// =============================================================================
// STARTUP
// =============================================================================

test('Coder: a new session opens when no tab was restored', async () => {
	const docs = new FakeDocs();
	const { ready } = await runStartup(docs, prefsWith('coder'));
	assert.equal(docs.opened.length, 1);
	assert.match(docs.opened[0], /^tool:agent\/s\d+$/);
	assert.equal(docs.active(), docs.opened[0], 'with nothing restored, the new session is the focused tab');
	assert.equal(ready, true);
});

test('Coder: restored tabs with no Agent conversation come back alone (no new session)', async () => {
	const docs = new FakeDocs(['file:/apps/notes/index.ts', 'tool:apps/notes'], 0);
	const { ready } = await runStartup(docs, prefsWith('coder'));
	assert.deepEqual(docs.opened, []);
	assert.equal(docs.active(), 'file:/apps/notes/index.ts');
	assert.equal(ready, true);
});

test('Builder: a new session opens when no tab was restored', async () => {
	const docs = new FakeDocs();
	await runStartup(docs, prefsWith('builder'));
	assert.equal(docs.opened.length, 1);
	assert.equal(docs.active(), docs.opened[0]);
});

test('Builder: restored tabs with no Agent conversation get one beside them, and the tab left focused keeps the focus', async () => {
	const docs = new FakeDocs(['file:/apps/notes/index.ts', 'tool:apps/notes'], 0);
	await runStartup(docs, prefsWith('builder'));
	assert.equal(docs.opened.length, 1, 'one new session');
	assert.equal(Object.keys(docs.editors).length, 3, 'every restored tab is kept');
	assert.equal(docs.active(), 'file:/apps/notes/index.ts', 'the restored active tab keeps the focus');
});

test('Builder: restored tabs that hold an Agent conversation get no new one', async () => {
	const docs = new FakeDocs(['tool:apps/notes', 'tool:agent/old-session'], 0);
	await runStartup(docs, prefsWith('builder'));
	assert.deepEqual(docs.opened, []);
	assert.equal(docs.active(), 'tool:apps/notes');
});

test('a workspace that never chose a mode is in Builder mode, so the Builder rule applies', async () => {
	const docs = new FakeDocs(['tool:apps/notes']);
	await runStartup(docs, prefsWith(undefined));
	assert.equal(docs.opened.length, 1);
});

test('slow prefs: the rule waits for them, then applies the Builder rule', async () => {
	const docs = new FakeDocs(['tool:apps/notes'], 0);
	const { prefs, release } = slowPrefs('builder');
	let settled = false;
	const run = runStartup(docs, prefs).then((r) => {
		settled = true;
		return r;
	});
	await new Promise((resolve) => setTimeout(resolve, 20));
	assert.equal(settled, false, 'still waiting for the prefs');
	assert.deepEqual(docs.opened, [], 'nothing opens before the mode is known');
	release();
	const { ready } = await run;
	assert.equal(ready, true);
	assert.equal(agentTabs(docs).length, 1, 'the late prefs still get the Builder session');
	assert.equal(docs.active(), 'tool:apps/notes', 'the restored active tab keeps the focus');
});

test('a mode that failed to load applies only the Coder rule', async () => {
	const restored = new FakeDocs(['tool:apps/notes']);
	await runStartup(restored, prefsWith('builder', 'fail'));
	assert.deepEqual(restored.opened, [], 'no stray tab beside restored ones');
	const empty = new FakeDocs();
	await runStartup(empty, prefsWith('builder', 'fail'));
	assert.equal(empty.opened.length, 1, 'nothing restored still opens a session');
});

test('no double creation: a second bootstrap over the same tabs opens nothing more (both modes)', async () => {
	for (const mode of ['coder', 'builder'] as const) {
		const docs = new FakeDocs();
		await runStartup(docs, prefsWith(mode));
		await runStartup(docs, prefsWith(mode));
		assert.equal(agentTabs(docs).length, 1, `${mode}: one session after two bootstraps`);
	}
	const beside = new FakeDocs(['tool:apps/notes'], 0);
	await runStartup(beside, prefsWith('builder'));
	await runStartup(beside, prefsWith('builder'));
	assert.equal(agentTabs(beside).length, 1, 'builder beside restored tabs: one session after two bootstraps');
});

test('no double creation: a bootstrap cancelled while it waits for the prefs opens nothing (StrictMode double effect)', async () => {
	const docs = new FakeDocs();
	const { prefs: slow, release } = slowPrefs('builder');
	let firstCancelled = false;
	// step: the first effect run waits for the prefs; its cleanup runs before the second one starts
	const first = runStartup(docs, slow, () => firstCancelled);
	firstCancelled = true;
	const second = runStartup(docs, prefsWith('builder'));
	release();
	const [a, b] = await Promise.all([first, second]);
	assert.equal(agentTabs(docs).length, 1, 'exactly one session');
	assert.equal(a.ready, false, 'the cancelled run never marks the app ready');
	assert.equal(b.ready, true);
});

// =============================================================================
// NEW SESSION (EMPTY PANE)
// =============================================================================

/** A real Documents split in two: A (active) holds a tab, B is empty. */
function splitWithEmptyB(): { docs: Documents; a: string; b: string } {
	const docs = new Documents();
	const a = docs.getState().activeGroupId;
	docs.openStaticDocument('tool:apps/notes', 'Notes');
	const b = docs.splitGroup(a, 'horizontal');
	docs.setActiveGroup(a);
	return { docs, a, b };
}

test("New session opens in its own pane's group, not the active one", () => {
	const { docs, a, b } = splitWithEmptyB();
	assert.equal(docs.getState().activeGroupId, a);
	assert.equal(openSessionInGroup(docs, b, newSession), true);
	const state = docs.getState();
	const inB = state.groups[b].editorIds.map((id) => state.editors[id]?.documentUri);
	assert.equal(inB.length, 1);
	assert.match(inB[0] ?? '', /^tool:agent\/s\d+$/);
	assert.equal(state.groups[a].editorIds.length, 1, 'the active group is untouched');
});

test('New session: a double click opens one session', () => {
	const { docs, b } = splitWithEmptyB();
	assert.equal(openSessionInGroup(docs, b, newSession), true);
	assert.equal(openSessionInGroup(docs, b, newSession), false);
	const state = docs.getState();
	const agents = Object.values(state.editors).filter((e) => e?.documentUri.startsWith('tool:agent/'));
	assert.equal(agents.length, 1);
});
