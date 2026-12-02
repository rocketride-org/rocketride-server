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
const TOOL = appPartition('acme.tool');
const TOOL_FILE = '.workspace/acme.tool.workspace.json';

/** Each user's files: the server resolves the same path per account. */
const FILES: Record<string, Record<string, unknown>> = {
	A: { [GLOBAL]: { version: 3, activeAppId: 'test.app', shellPrefs: { theme: 'dark', owner: 'A' }, settings: { 'x.owner': 'A' } }, [TOOL_FILE]: { prefs: { owner: 'A' }, appState: {} } },
	B: { [GLOBAL]: { version: 3, activeAppId: 'test.app', shellPrefs: { theme: 'light', owner: 'B' } } },
};

/** A stub client whose signed-in user the test swaps; `hold` parks reads. */
function makeClient() {
	const state = { user: 'A', hold: new Set<string>() };
	const held: Array<() => void> = [];
	const reads: string[] = [];
	const writes: Array<{ user: string; path: string; body: unknown }> = [];
	const client = {
		getAccountInfo: () => ({ userId: state.user }),
		fsReadJson: async (path: string) => {
			const user = state.user;
			reads.push(path);
			if (state.hold.has(path)) await new Promise<void>((resolve) => held.push(resolve));
			if (path in FILES[user]) return FILES[user][path];
			throw new Error(`ENOENT ${path}`);
		},
		fsWriteJson: async (path: string, body: unknown) => {
			writes.push({ user: state.user, path, body });
		},
	};
	const store = new WorkspaceStore({ defaultAppId: 'test.app' });
	const signIn = (user: string) => {
		store.setConnection(client as unknown as RocketRideClient, false);
		state.user = user;
		store.setConnection(client as unknown as RocketRideClient, true);
	};
	return { store, state, held, reads, writes, client: client as unknown as RocketRideClient, signIn };
}

test('after B signs in, B reads only B\'s prefs and settings', async () => {
	const { store, signIn } = makeClient();
	signIn('A');
	await settle();
	await store.ensurePartition(TOOL);
	assert.equal(store.prefsFor(SHELL_PARTITION).owner, 'A');

	const notified: string[] = [];
	store.onPrefsChanged((p) => notified.push(p));
	signIn('B');
	await settle();

	assert.equal(store.getSnapshot().loaded, true);
	assert.equal(store.prefsFor(SHELL_PARTITION).owner, 'B');
	assert.equal(store.getSnapshot().prefs.theme, 'light');
	assert.equal(store.getSnapshot().settings['x.owner'], undefined, 'A\'s overrides are gone');
	assert.equal(store.prefsFor(TOOL).owner, undefined, 'A\'s partition bag is gone');
	assert.ok(notified.includes(TOOL), 'the dropped partition is republished');
});

test('reads for A that answer after B signs in never land', async () => {
	const { store, state, held, signIn } = makeClient();
	state.hold = new Set([GLOBAL, TOOL_FILE]);
	signIn('A');
	const pending = store.ensurePartition(TOOL);
	await settle();
	assert.equal(held.length, 2, 'A\'s global and partition reads are in flight');

	state.hold.clear();
	signIn('B');
	await settle();
	for (const release of held) release();
	await pending;
	await settle();

	assert.equal(store.prefsFor(SHELL_PARTITION).owner, 'B');
	assert.equal(store.getSnapshot().settings['x.owner'], undefined);
	assert.equal(store.prefsFor(TOOL).owner, undefined);
});

test('A\'s pending debounced writes are dropped, never written as B', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, writes, signIn } = makeClient();
	signIn('A');
	await settle();
	store.updatePrefs({ theme: 'a-only' });
	store.setPref(TOOL, 'owner', 'A');

	signIn('B');
	await settle();
	t.mock.timers.tick(1000);
	store.flushNow();
	await settle();

	const leaked = writes.filter((w) => w.user === 'B' && JSON.stringify(w.body).match(/a-only|"owner":"A"/));
	assert.deepEqual(leaked, []);
});

test('the same user signing in again does not reload or drop edits', async () => {
	const { store, reads, client, signIn } = makeClient();
	signIn('A');
	await settle();
	const before = reads.length;
	store.updatePrefs({ activeView: 'kept' });

	signIn('A');
	store.setConnection(client, true);
	await settle();

	assert.equal(reads.length, before, 'no re-read');
	assert.equal(store.getSnapshot().prefs.activeView, 'kept');
});
