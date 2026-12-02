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
// SIGNED-IN USER CHANGE — active-app writes while the new user's read runs
// =============================================================================

// The shell tsconfig deliberately keeps the browser surface node-free
// ("types": []); this co-located node:test suite opts back in explicitly.
/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import type { RocketRideClient } from 'rocketride';
import { WorkspaceStore, appPartition } from './workspaceStore';

const settle = async (): Promise<void> => {
	for (let i = 0; i < 10; i++) await Promise.resolve();
};

const HOME_FILE = '.workspace/home.workspace.json';
const OTHER_FILE = '.workspace/other.workspace.json';

/** Each user's files: the server resolves the same path per account. */
const FILES: Record<string, Record<string, unknown>> = {
	A: { [HOME_FILE]: { prefs: {}, appState: { documents: 'A' } } },
	B: { [HOME_FILE]: { prefs: {}, appState: { documents: 'B' } }, [OTHER_FILE]: { prefs: { owner: 'B' }, appState: { other: 'B' } } },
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
	return { store, state, writes, becomeUser, releaseAll };
}

test('the previous user\'s Documents teardown flush never lands in the new user\'s workspace', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, writes, becomeUser, releaseAll } = makeStore();
	becomeUser('A');
	await settle();
	assert.deepEqual(store.getSnapshot().appState, { documents: 'A' });

	// The change commits loaded=false; RocketApp's bootstrap cleanup then runs
	// destroyDocs(), whose flushPersistence writes A's live tabs and flushes.
	state.hold.add(HOME_FILE);
	becomeUser('B');
	store.updateAppState((prev) => ({ ...prev, documents: 'A-live' }));
	store.flushNow();
	await releaseAll();
	t.mock.timers.tick(1000);
	await settle();

	assert.deepEqual(store.getSnapshot().appState, { documents: 'B' });
	assert.deepEqual(writes.filter((w) => w.user === 'B' && JSON.stringify(w.body).includes('A-live')), []);
});

test('an active-app write during the new user\'s re-read never seeds defaults over the file', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, writes, becomeUser, releaseAll } = makeStore();
	becomeUser('A');
	await settle();
	await store.switchApp('other');

	// 'other' is not the startup app, so it is re-read as an attached partition.
	state.hold.add(OTHER_FILE);
	becomeUser('B');
	store.updateAppState((prev) => ({ ...prev, patched: true }));
	await releaseAll();
	t.mock.timers.tick(1000);
	await settle();

	assert.deepEqual(store.prefsFor(appPartition('other')), { owner: 'B' });
	assert.deepEqual(store.appStateFor(appPartition('other')), { other: 'B' });
	assert.deepEqual(writes.filter((w) => w.user === 'B' && w.path === OTHER_FILE), []);
});
