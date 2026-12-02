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
// SIGNED-IN USER CHANGE — attached partitions come back as the new user's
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

const TOOL = appPartition('acme.tool');
const TOOL_FILE = '.workspace/acme.tool.workspace.json';

/** Each user's copy of a partition a realm attached (no global files). */
const FILES: Record<string, Record<string, unknown>> = {
	A: { [TOOL_FILE]: { prefs: { owner: 'A' }, appState: {} } },
	B: { [TOOL_FILE]: { prefs: { owner: 'B', saved: 'B-keep' }, appState: { doc: 'B-doc' }, settings: { 'acme.mode': 'B' } } },
};

/** A store over a stub client whose signed-in user the test swaps; `hold` parks A's reads. */
function makeStore(headless: boolean) {
	const state = { user: 'A', hold: false };
	const held: Array<() => void> = [];
	const writes: Array<{ user: string; path: string; body: unknown }> = [];
	const client = {
		getAccountInfo: () => ({ userId: state.user }),
		fsReadJson: async (path: string) => {
			const files = FILES[state.user];
			if (state.hold && state.user === 'A') await new Promise<void>((resolve) => held.push(resolve));
			if (path in files) return files[path];
			throw new Error(`ENOENT ${path}`);
		},
		fsWriteJson: async (path: string, body: unknown) => {
			writes.push({ user: state.user, path, body });
		},
	} as unknown as RocketRideClient;
	const store = new WorkspaceStore({ defaultAppId: headless ? 'vscode' : 'test.app', headless });
	const signIn = (user: string) => {
		store.setConnection(client, false);
		state.user = user;
		store.setConnection(client, true);
	};
	return { store, state, held, writes, signIn };
}

test('a realm attached to another partition gets the new user\'s bag back', async () => {
	const { store, signIn } = makeStore(false);
	signIn('A');
	await settle();
	await store.ensurePartition(TOOL);
	assert.equal(store.prefsFor(TOOL).owner, 'A');

	const published: Array<unknown> = [];
	store.onPrefsChanged((p) => {
		if (p === TOOL) published.push(store.prefsFor(TOOL).owner);
	});
	signIn('B');
	await settle();

	assert.equal(store.prefsFor(TOOL).owner, 'B');
	assert.equal(store.settingsFor(TOOL)['acme.mode'], 'B');
	assert.equal(published.at(-1), 'B', 'the mirrored topic ends on B\'s bag');
});

test('a headless host\'s write right after the change keeps the new user\'s file', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, writes, signIn } = makeStore(true);
	signIn('A');
	await settle();
	await store.ensurePartition(TOOL);

	// The VS Code mirror writes without awaiting an attach first.
	signIn('B');
	store.setPref(TOOL, 'theme', 'x');
	await settle();
	t.mock.timers.tick(1000);
	await settle();

	const written = writes.filter((w) => w.path === TOOL_FILE);
	assert.equal(written.length, 1);
	assert.equal(written[0].user, 'B');
	assert.deepEqual(written[0].body, {
		prefs: { owner: 'B', saved: 'B-keep', theme: 'x' },
		appState: { doc: 'B-doc' },
		settings: { 'acme.mode': 'B' },
	});
});

test('a write waiting on the previous user\'s read never lands for the new user', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, held, writes, signIn } = makeStore(true);
	signIn('A');
	await settle();
	state.hold = true;
	void store.ensurePartition(TOOL);
	store.setPref(TOOL, 'leak', 'A');

	signIn('B');
	await settle();
	for (const release of held) release();
	await settle();
	t.mock.timers.tick(1000);
	await settle();

	assert.equal(store.prefsFor(TOOL).leak, undefined);
	assert.equal(store.prefsFor(TOOL).owner, 'B', 'the attach still in flight is read again as B');
	assert.deepEqual(writes, []);
});
