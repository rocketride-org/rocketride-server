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
// SIGNED-IN USER CHANGE — the writers the view is handed
// =============================================================================

// The shell tsconfig deliberately keeps the browser surface node-free
// ("types": []); this co-located node:test suite opts back in explicitly.
/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import type { RocketRideClient } from 'rocketride';
import { WorkspaceStore } from './workspaceStore';

const settle = async (): Promise<void> => {
	for (let i = 0; i < 10; i++) await Promise.resolve();
};

const GLOBAL_FILE = '.workspace/global.json';
const HOME_FILE = '.workspace/home.workspace.json';

/** Each user's files: the server resolves the same path per account. */
const FILES: Record<string, Record<string, unknown>> = {
	A: { [HOME_FILE]: { prefs: { owner: 'A' }, appState: { documents: 'A' } } },
	B: {
		[GLOBAL_FILE]: { version: 3, activeAppId: 'home', shellPrefs: { sidebarMode: 'B' }, settings: { 'b.key': 'B' } },
		[HOME_FILE]: { prefs: { owner: 'B', tableLayouts: { t1: 'B1', t2: 'B2' } }, appState: { documents: 'B' } },
	},
};

/** A store over a stub client; reads of a path in `hold` park until released. */
function makeStore() {
	const state = { user: 'A', hold: new Set<string>() };
	const held: Array<() => void> = [];
	const writes: Array<{ user: string; path: string; body: unknown }> = [];
	const client = {
		getAccountInfo: () => ({ userId: state.user }),
		clearAllMonitors: async () => {},
		identify: async () => {},
		fsReadJson: async (path: string) => {
			const user = state.user;
			if (state.hold.has(path)) await new Promise<void>((resolve) => held.push(resolve));
			if (path in FILES[user]) return FILES[user][path];
			throw new Error(`ENOENT ${path}`);
		},
		fsWriteJson: async (path: string, body: unknown) => {
			writes.push({ user: state.user, path, body });
		},
	} as unknown as RocketRideClient;
	const store = new WorkspaceStore({ defaultAppId: 'home' });
	// The account update re-offers the same live connection (useWorkspaceState).
	const becomeUser = (user: string) => {
		state.user = user;
		store.setConnection(client, true);
	};
	const releaseAll = async () => {
		await settle();
		for (const resolve of held.splice(0)) resolve();
		await settle();
	};
	/** B's writes carrying any of `values`. */
	const leaked = (...values: string[]) => writes.filter((w) => w.user === 'B' && values.some((v) => JSON.stringify(w.body).includes(v)));
	return { store, state, writes, becomeUser, releaseAll, leaked };
}

test('a writer handed to the previous user\'s view never writes the new user\'s file', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, becomeUser, leaked } = makeStore();
	becomeUser('A');
	await settle();
	// An app that binds Documents once (test-ui keys it on `seeded`) keeps these.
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

test('the new user\'s view edits during their read are dropped', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, writes, becomeUser, releaseAll } = makeStore();
	becomeUser('A');
	await settle();

	state.hold.add(HOME_FILE);
	becomeUser('B');
	const bView = store.getSnapshot().writers;
	bView.updatePrefs({ theme: 'B-dark' });
	bView.updateAppState((prev) => ({ ...prev, picked: true }));
	await releaseAll();
	t.mock.timers.tick(1000);
	await settle();

	// The view showed defaults, not B's workspace: what it wrote then is not B's.
	assert.equal(store.getSnapshot().prefs.theme, undefined);
	assert.equal(store.getSnapshot().prefs.owner, 'B');
	assert.deepEqual(store.getSnapshot().appState, { documents: 'B' });
	assert.deepEqual(writes.filter((w) => w.user === 'B' && w.path === HOME_FILE), []);
	// Once B's workspace has loaded, the same writers write.
	bView.updatePrefs({ theme: 'B-dark' });
	assert.equal(store.getSnapshot().prefs.theme, 'B-dark');
});

test('a view write built from the defaults during the new user\'s read never replaces their saved values', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, writes, becomeUser, releaseAll } = makeStore();
	becomeUser('A');
	await settle();

	state.hold.add(HOME_FILE);
	becomeUser('B');
	// The grid's layout write spreads the bag the view holds: the defaults.
	const snap = store.getSnapshot();
	const stored = (snap.prefs.tableLayouts ?? {}) as Record<string, unknown>;
	snap.writers.updatePrefs({ tableLayouts: { ...stored, t3: 'B3' } } as never);
	await releaseAll();
	t.mock.timers.tick(1000);
	await settle();

	assert.deepEqual(store.getSnapshot().prefs.tableLayouts, { t1: 'B1', t2: 'B2' });
	assert.deepEqual(writes.filter((w) => w.user === 'B' && w.path === HOME_FILE), []);
});

test('a view write made in the previous user\'s last app never lands in the new user\'s startup app', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, becomeUser, releaseAll, leaked } = makeStore();
	becomeUser('A');
	await settle();
	await store.switchApp('other');
	await settle();

	state.hold.add(HOME_FILE);
	becomeUser('B');
	assert.equal(store.getSnapshot().activeAppId, 'other');
	store.getSnapshot().writers.updateAppState((prev) => ({ ...prev, otherAppOnly: 'x' }));
	await releaseAll();
	t.mock.timers.tick(1000);
	await settle();

	assert.equal(store.getSnapshot().activeAppId, 'home');
	assert.deepEqual(store.getSnapshot().appState, { documents: 'B' });
	assert.deepEqual(leaked('otherAppOnly'), []);
});
