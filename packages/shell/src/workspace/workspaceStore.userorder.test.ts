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
// SIGNED-IN USER CHANGE — orderings of the reads and writes around the swap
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

// The partition VS Code's view-state handler writes without an attach.
const PIPE = appPartition('rocketride.pipeBuilder');
const PIPE_FILE = '.workspace/rocketride.pipeBuilder.workspace.json';

/** Each user's copy of the partition (no global files). */
const FILES: Record<string, Record<string, unknown>> = {
	A: { [PIPE_FILE]: { prefs: { owner: 'A' }, appState: { 'a.pipe': { zoom: 1 } } } },
	B: { [PIPE_FILE]: { prefs: { owner: 'B', pins: ['x'] }, appState: { 'b.pipe': { zoom: 2 } }, settings: { k: 'B' } } },
};

/** A headless store over a stub client; while `hold` is set, partition reads park in `held`. */
function makeStore() {
	const state = { user: 'A', hold: false };
	const held: Array<{ user: string; release: () => void }> = [];
	const writes: Array<{ user: string; path: string; body: unknown }> = [];
	const client = {
		getAccountInfo: () => ({ userId: state.user }),
		fsReadJson: async (path: string) => {
			const user = state.user;
			if (state.hold && path === PIPE_FILE) await new Promise<void>((release) => held.push({ user, release }));
			if (path in FILES[user]) return FILES[user][path];
			throw new Error(`ENOENT ${path}`);
		},
		fsWriteJson: async (path: string, body: unknown) => {
			writes.push({ user: state.user, path, body });
		},
	} as unknown as RocketRideClient;
	const store = new WorkspaceStore({ defaultAppId: 'vscode', headless: true });
	const signIn = (user: string) => {
		store.setConnection(client, false);
		state.user = user;
		store.setConnection(client, true);
	};
	const release = async (user: string) => {
		for (const h of held.filter((x) => x.user === user)) h.release();
		await settle();
	};
	return { store, state, writes, signIn, release };
}

test('a view-state write right after the change keeps the new user\'s file', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, writes, signIn } = makeStore();
	signIn('A');
	await settle();
	await store.ensurePartition(PIPE);

	// host.pipeline.viewState writes without awaiting an attach first.
	signIn('B');
	store.setAppStateKey(PIPE, 'b.other', { zoom: 3 });
	await settle();
	t.mock.timers.tick(1000);
	await settle();

	const written = writes.filter((w) => w.path === PIPE_FILE);
	assert.equal(written.length, 1);
	assert.equal(written[0].user, 'B');
	assert.deepEqual(written[0].body, {
		prefs: { owner: 'B', pins: ['x'] },
		appState: { 'b.pipe': { zoom: 2 }, 'b.other': { zoom: 3 } },
		settings: { k: 'B' },
	});
});

test('the previous user\'s read answering before the new user\'s never lands', async () => {
	const { store, state, signIn, release } = makeStore();
	signIn('A');
	await settle();
	state.hold = true;
	void store.ensurePartition(PIPE);
	signIn('B');
	await settle();

	await release('A');
	await release('B');

	assert.equal(store.prefsFor(PIPE).owner, 'B');
	assert.deepEqual(store.appStateFor(PIPE), { 'b.pipe': { zoom: 2 } });
});

test('a write during the new user\'s read still waits after the previous read settles', async () => {
	const { store, state, signIn, release } = makeStore();
	signIn('A');
	await settle();
	state.hold = true;
	void store.ensurePartition(PIPE);
	signIn('B');
	await settle();

	await release('A');
	store.setPref(PIPE, 'theme', 'x');
	await release('B');

	assert.deepEqual(store.prefsFor(PIPE), { owner: 'B', pins: ['x'], theme: 'x' });
});
