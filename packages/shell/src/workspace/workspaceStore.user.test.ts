// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// =============================================================================
// SIGNED-IN USER CHANGE — user B never reads (or writes) user A's workspace
// =============================================================================

// The shell tsconfig deliberately keeps the browser surface node-free
// ("types": []); this co-located node:test suite opts back in explicitly.
/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import type { RocketRideClient } from 'rocketride';
import { WorkspaceStore, SHELL_PARTITION, appPartition } from './workspaceStore';

const settle = async (): Promise<void> => {
	for (let i = 0; i < 10; i++) await Promise.resolve();
};

const GLOBAL = '.workspace/global.json';
const HOME = appPartition('home');
const HOME_FILE = '.workspace/home.workspace.json';
const TOOL = appPartition('acme.tool');
const TOOL_FILE = '.workspace/acme.tool.workspace.json';

/** Each user's files: the server resolves the same path per account. */
const FILES: Record<string, Record<string, unknown>> = {
	A: {
		[GLOBAL]: { version: 3, activeAppId: 'home', shellPrefs: { owner: 'A' }, settings: { 'a.key': 'A' } },
		[HOME_FILE]: { prefs: { owner: 'A' }, appState: { documents: 'A' } },
		[TOOL_FILE]: { prefs: { owner: 'A' }, appState: {} },
	},
	B: {
		[GLOBAL]: { version: 3, activeAppId: 'home', shellPrefs: { owner: 'B' }, settings: { 'b.key': 'B' } },
		[HOME_FILE]: { prefs: { owner: 'B' }, appState: { documents: 'B' } },
		[TOOL_FILE]: { prefs: { owner: 'B' }, appState: { doc: 'B' } },
	},
};

/** A store over a stub client whose user the test swaps; reads of a path in `hold` park until released. */
function makeStore(headless = false) {
	const state = { user: 'A', hold: new Set<string>() };
	let held: Array<{ user: string; resolve: () => void }> = [];
	const reads: string[] = [];
	const writes: Array<{ user: string; path: string; body: unknown }> = [];
	const client = {
		getAccountInfo: () => ({ userId: state.user }),
		fsReadJson: async (path: string) => {
			const user = state.user;
			reads.push(path);
			if (state.hold.has(path)) await new Promise<void>((resolve) => held.push({ user, resolve }));
			if (path in FILES[user]) return FILES[user][path];
			throw new Error(`ENOENT ${path}`);
		},
		fsWriteJson: async (path: string, body: unknown) => {
			writes.push({ user: state.user, path, body });
		},
	} as unknown as RocketRideClient;
	const store = new WorkspaceStore({ defaultAppId: headless ? 'vscode' : 'home', headless });
	// The account update re-offers the same live connection (useWorkspaceState).
	const becomeUser = (user: string) => {
		state.user = user;
		store.setConnection(client, true);
	};
	/** Lets `user`'s parked reads answer. */
	const release = async (user: string) => {
		await settle();
		const parked = held.filter((h) => h.user === user);
		held = held.filter((h) => h.user !== user);
		for (const h of parked) h.resolve();
		await settle();
	};
	/** B's writes carrying any of `values`. */
	const leaked = (...values: string[]) => writes.filter((w) => w.user === 'B' && values.some((v) => JSON.stringify(w.body).includes(v)));
	return { store, state, reads, writes, becomeUser, release, leaked };
}

test('after B signs in, B reads only B\'s prefs, settings and attached partitions', async () => {
	const { store, becomeUser } = makeStore();
	becomeUser('A');
	await settle();
	await store.ensurePartition(TOOL);
	assert.equal(store.prefsFor(TOOL).owner, 'A');

	becomeUser('B');
	await settle();

	assert.equal(store.getSnapshot().loaded, true);
	assert.equal(store.prefsFor(SHELL_PARTITION).owner, 'B');
	assert.deepEqual(store.settingsFor(SHELL_PARTITION), { 'b.key': 'B' });
	assert.deepEqual(store.getSnapshot().appState, { documents: 'B' });
	assert.equal(store.prefsFor(TOOL).owner, 'B', 'the attached partition is read again as B');
});

test('A\'s reads answering after B has loaded never land', async () => {
	const { store, state, becomeUser, release } = makeStore();
	state.hold = new Set([GLOBAL, TOOL_FILE]);
	becomeUser('A');
	const attach = store.ensurePartition(TOOL);
	await settle();

	state.hold.clear();
	becomeUser('B');
	await settle();
	await release('A');
	await attach;
	await settle();

	assert.equal(store.prefsFor(SHELL_PARTITION).owner, 'B');
	assert.deepEqual(store.settingsFor(SHELL_PARTITION), { 'b.key': 'B' });
	assert.equal(store.prefsFor(TOOL).owner, 'B');
});

test('A\'s teardown flush (Documents.destroy) never lands in B\'s workspace', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, becomeUser, release, leaked } = makeStore();
	becomeUser('A');
	await settle();

	// The change commits loaded=false; the app's cleanup then destroys
	// Documents, whose flushPersistence writes A's live tabs and flushes.
	state.hold.add(HOME_FILE);
	becomeUser('B');
	store.updateAppState((prev) => ({ ...prev, documents: 'A-live' }));
	store.flushNow();
	await release('B');
	t.mock.timers.tick(1000);
	await settle();

	assert.deepEqual(store.getSnapshot().appState, { documents: 'B' });
	assert.deepEqual(leaked('A-live'), []);
});

test('direct writes to the shell or startup partition during B\'s load never carry A\'s values', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, becomeUser, release, leaked } = makeStore();
	becomeUser('A');
	await settle();

	// The chrome and view still showing A's state write straight to the store.
	state.hold.add(GLOBAL);
	becomeUser('B');
	store.setPref(SHELL_PARTITION, 'sidebarMode', 'A-stale');
	store.updateSetting(SHELL_PARTITION, 'a.stale', 'A-stale');
	store.setPref(HOME, 'x', 'A-stale');
	store.setAppStateKey(HOME, 'documents', 'A-live');
	await release('B');
	t.mock.timers.tick(1000);
	await settle();

	assert.deepEqual(store.prefsFor(SHELL_PARTITION), { owner: 'B' });
	assert.deepEqual(store.settingsFor(SHELL_PARTITION), { 'b.key': 'B' });
	assert.deepEqual(store.prefsFor(HOME), { owner: 'B' });
	assert.deepEqual(store.appStateFor(HOME), { documents: 'B' });
	assert.deepEqual(leaked('A-stale', 'A-live'), []);
});

test('a writer handed to A\'s view never writes B\'s file', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, becomeUser, leaked } = makeStore();
	becomeUser('A');
	await settle();
	// An app that binds Documents once keeps the writers it was handed.
	const aView = store.getSnapshot().writers;

	becomeUser('B');
	await settle();
	aView.updateAppState((prev) => ({ ...prev, documents: 'A-docs' }));
	aView.updatePrefs({ owner: 'A-prefs' } as never);
	t.mock.timers.tick(1000);
	await settle();

	assert.deepEqual(store.getSnapshot().appState, { documents: 'B' });
	assert.equal(store.getSnapshot().prefs.owner, 'B');
	assert.deepEqual(leaked('A-docs', 'A-prefs'), []);
});

test('B\'s own edits during B\'s read land after it, over B\'s saved values', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, writes, becomeUser, release } = makeStore();
	becomeUser('A');
	await settle();
	// A's attach is still reading when B signs in, and answers first.
	state.hold = new Set([TOOL_FILE]);
	void store.ensurePartition(TOOL);
	state.hold.add(GLOBAL);
	becomeUser('B');
	const bView = store.getSnapshot().writers;
	await release('A');

	// prefsHost awaits the partition before a realm's shell write.
	const realm = store.ensurePartition(SHELL_PARTITION).then(() => store.setPref(SHELL_PARTITION, 'realmKey', 'B-realm'));
	store.setPref(TOOL, 'theme', 'B-theme');
	await release('B');
	await realm;
	bView.updatePrefs({ activeView: 'B-view' });
	t.mock.timers.tick(1000);
	await settle();

	assert.deepEqual(store.prefsFor(SHELL_PARTITION), { owner: 'B', realmKey: 'B-realm' });
	assert.deepEqual(store.prefsFor(TOOL), { owner: 'B', theme: 'B-theme' });
	assert.equal(store.getSnapshot().prefs.activeView, 'B-view', 'the writers handed to B\'s view write once B has loaded');
	const tool = writes.filter((w) => w.path === TOOL_FILE);
	assert.deepEqual(tool, [{ user: 'B', path: TOOL_FILE, body: { prefs: { owner: 'B', theme: 'B-theme' }, appState: { doc: 'B' } } }]);
});

test('the same user signing in again neither reloads nor drops edits', async () => {
	const { store, reads, becomeUser } = makeStore();
	becomeUser('A');
	await settle();
	const before = reads.length;
	store.updatePrefs({ activeView: 'kept' });

	becomeUser('A');
	await settle();

	assert.equal(reads.length, before, 'no re-read');
	assert.equal(store.getSnapshot().prefs.activeView, 'kept');
});

test('a VS Code host write right after the change waits for B\'s re-read of the attached partition', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, writes, becomeUser } = makeStore(true);
	becomeUser('A');
	await settle();
	await store.ensurePartition(TOOL);

	// The prefs mirror and view-state handler write without awaiting an attach.
	becomeUser('B');
	store.setPref(TOOL, 'theme', 'x');
	store.setAppStateKey(TOOL, 'b.pipe', { zoom: 3 });
	await settle();
	t.mock.timers.tick(1000);
	await settle();

	const tool = writes.filter((w) => w.path === TOOL_FILE);
	assert.deepEqual(tool, [{ user: 'B', path: TOOL_FILE, body: { prefs: { owner: 'B', theme: 'x' }, appState: { doc: 'B', 'b.pipe': { zoom: 3 } } } }]);
});
