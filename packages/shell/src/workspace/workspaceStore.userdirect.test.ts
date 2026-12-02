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
// SIGNED-IN USER CHANGE — direct writes into what the new user's load reads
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

const GLOBAL_FILE = '.workspace/global.json';
const HOME_FILE = '.workspace/home.workspace.json';
const HOME = appPartition('home');

/** Each user's files: the server resolves the same path per account. */
const FILES: Record<string, Record<string, unknown>> = {
	A: { [HOME_FILE]: { prefs: { owner: 'A' }, appState: { documents: 'A' } } },
	B: {
		[GLOBAL_FILE]: { version: 3, activeAppId: 'home', shellPrefs: { sidebarMode: 'B' }, settings: { 'b.key': 'B' } },
		[HOME_FILE]: { prefs: { owner: 'B' }, appState: { documents: 'B' } },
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

test('a direct write to the startup app during the new user\'s read never lands', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, becomeUser, releaseAll, leaked } = makeStore();
	becomeUser('A');
	await settle();

	state.hold.add(HOME_FILE);
	becomeUser('B');
	store.setPref(HOME, 'x', 'A-stale');
	store.setAppStateKey(HOME, 'documents', 'A-live');
	await settle();
	t.mock.timers.tick(1000);
	await releaseAll();
	t.mock.timers.tick(1000);
	await settle();

	assert.deepEqual(store.prefsFor(HOME).owner, 'B');
	assert.equal(store.prefsFor(HOME).x, undefined);
	assert.deepEqual(store.appStateFor(HOME), { documents: 'B' });
	assert.deepEqual(leaked('A-stale', 'A-live'), []);
});

test('a direct shell write during the new user\'s read never lands', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, writes, becomeUser, releaseAll, leaked } = makeStore();
	becomeUser('A');
	await settle();

	state.hold.add(GLOBAL_FILE);
	becomeUser('B');
	store.setPref(SHELL_PARTITION, 'sidebarMode', 'A-stale');
	store.updateSetting(SHELL_PARTITION, 'a.key', 'A-stale');
	await settle();
	t.mock.timers.tick(1000);
	await releaseAll();
	t.mock.timers.tick(1000);
	await settle();

	assert.equal(store.prefsFor(SHELL_PARTITION).sidebarMode, 'B');
	assert.deepEqual(store.settingsFor(SHELL_PARTITION), { 'b.key': 'B' });
	assert.deepEqual(leaked('A-stale'), []);
	assert.deepEqual(writes.filter((w) => w.user === 'B' && w.path === GLOBAL_FILE), []);
});

test('a realm\'s shell write during the new user\'s read lands once it is done', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, writes, becomeUser, releaseAll } = makeStore();
	becomeUser('A');
	await settle();

	state.hold.add(GLOBAL_FILE);
	becomeUser('B');
	// prefsHost's shell.setPref / shell.updateSetting await the partition first.
	const pref = store.ensurePartition(SHELL_PARTITION).then(() => store.setPref(SHELL_PARTITION, 'realmKey', 'B-realm'));
	const setting = store.ensurePartition(SHELL_PARTITION).then(() => store.updateSetting(SHELL_PARTITION, 'realm.setting', 'B-set'));
	await releaseAll();
	await Promise.all([pref, setting]);
	t.mock.timers.tick(1000);
	await settle();

	assert.deepEqual(store.prefsFor(SHELL_PARTITION), { sidebarMode: 'B', realmKey: 'B-realm' });
	assert.deepEqual(store.settingsFor(SHELL_PARTITION), { 'b.key': 'B', 'realm.setting': 'B-set' });
	const global = writes.filter((w) => w.user === 'B' && w.path === GLOBAL_FILE);
	assert.equal(global.length, 1);
	assert.deepEqual((global[0].body as { shellPrefs: unknown }).shellPrefs, { sidebarMode: 'B', realmKey: 'B-realm' });
	assert.deepEqual((global[0].body as { settings: unknown }).settings, { 'b.key': 'B', 'realm.setting': 'B-set' });
});
