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

// Signed-in user change: user B never reads (or writes) user A's workspace.
// The shell tsconfig keeps "types": []; this node:test suite opts back in.
/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import type { RocketRideClient } from 'rocketride';
import { WorkspaceStore, SHELL_PARTITION as SHELL, appPartition } from './workspaceStore';

const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));
const [GLOBAL, HOME_FILE, TOOL_FILE] = ['global.json', 'home.workspace.json', 'acme.tool.workspace.json'].map((f) => `.workspace/${f}`);
const [HOME, TOOL] = [appPartition('home'), appPartition('acme.tool')];

/** Each user's files: the server resolves the same path per account. C is a first-time user. */
const files = (u: string): Record<string, unknown> => ({
	[GLOBAL]: { version: 3, activeAppId: 'home', shellPrefs: { owner: u }, settings: { [`${u}.key`]: u } },
	[HOME_FILE]: { prefs: { owner: u }, appState: { documents: u } },
	[TOOL_FILE]: { prefs: { owner: u }, appState: { doc: u } },
});
const FILES: Record<string, Record<string, unknown>> = { A: files('A'), B: files('B'), C: {} };

/** What the shell, the startup app and an attached realm show. */
const shown = (s: WorkspaceStore) => [s.prefsFor(SHELL), s.settingsFor(SHELL), s.appStateFor(HOME), s.prefsFor(TOOL).owner, s.prefsFor(HOME)];
const AS_B = [{ owner: 'B' }, { 'B.key': 'B' }, { documents: 'B' }, 'B', { owner: 'B' }];

/** A store over a stub client whose user the test swaps; reads of a path in `hold` park until released. */
function makeStore() {
	const state = { user: 'A', hold: new Set<string>() };
	let held: Array<{ user: string; resolve: () => void }> = [];
	const writes: Array<{ user: string; path: string; body: unknown }> = [];
	const client = {
		getAccountInfo: () => ({ userId: state.user }),
		clearAllMonitors: async () => {},
		identify: async () => {},
		fsReadJson: async (path: string) => {
			const user = state.user;
			if (state.hold.has(path)) await new Promise<void>((resolve) => held.push({ user, resolve }));
			if (path in FILES[user]) return FILES[user][path];
			throw new Error(`ENOENT ${path}`);
		},
		fsWriteJson: async (path: string, body: unknown) => void writes.push({ user: state.user, path, body }),
	} as unknown as RocketRideClient;
	const store = new WorkspaceStore({ defaultAppId: 'home' });
	// The account update re-offers the same live connection (useWorkspaceState).
	const becomeUser = async (user: string) => {
		state.user = user;
		store.setConnection(client, true);
		await settle();
	};
	/** Lets `user`'s parked reads answer, once what is already running has settled. */
	const release = async (user: string) => {
		await settle();
		for (const h of held.filter((h) => h.user === user)) h.resolve();
		held = held.filter((h) => h.user !== user);
		await settle();
	};
	return { store, state, writes, becomeUser, release };
}

test("B sees only B's workspace, republished at once; the same user again keeps edits", async () => {
	const { store, state, becomeUser, release } = makeStore();
	await becomeUser('A');
	await store.ensurePartition(TOOL);
	store.updatePrefs({ activeView: 'kept' });
	await becomeUser('A');
	assert.equal(store.getSnapshot().prefs.activeView, 'kept', 'not read again, so no edit is lost');

	// Mounted realms are told before B's read lands, so their mirrors drop A's bags.
	const notified: string[] = [];
	store.onPrefsChanged((p) => notified.push(p));
	state.hold = new Set([GLOBAL, TOOL_FILE]);
	await becomeUser('B');
	assert.ok(notified.includes(SHELL) && notified.includes(TOOL));
	state.hold.clear();
	await release('B');
	assert.deepEqual(shown(store), AS_B, 'the attached realm is read again as B');

	// A's still-mounted chrome toggles the theme while first-time C's read is in flight: dropped.
	state.hold = new Set([GLOBAL]);
	await becomeUser('C');
	store.updatePrefs({ theme: 'A-dark' });
	await release('C');
	assert.deepEqual(shown(store).slice(0, 4), [{}, {}, {}, undefined]);
});

test("A's reads and app switch answering after B has loaded never land", async () => {
	// A's load parks on global.json, or on the startup app's file; B then opens the same app, or not.
	for (const parkedAt of [GLOBAL, HOME_FILE]) {
		const bOpensTool = parkedAt === HOME_FILE;
		const { store, state, becomeUser, release } = makeStore();
		state.hold = new Set([parkedAt, TOOL_FILE]);
		await becomeUser('A');
		const pending = Promise.all([store.ensurePartition(TOOL), store.switchApp('acme.tool')]);
		await settle();
		state.hold.clear();
		await becomeUser('B');
		if (bOpensTool) void store.switchApp('acme.tool');
		await release('A');
		await pending;
		assert.deepEqual(shown(store), AS_B);
		assert.equal(store.getSnapshot().activeAppId, bOpensTool ? 'acme.tool' : 'home', "A's pick is not B's");
	}
});

test("A's writes never reach B; B's own edits during B's read land after it, over B's saved values", async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { store, state, writes, becomeUser, release } = makeStore();
	await becomeUser('A');
	const aView = store.getSnapshot().writers; // an app that binds Documents once keeps these
	store.setPref(SHELL, 'pending', 'A-pending');
	// A's attach is still reading when B signs in, and answers first.
	state.hold = new Set([TOOL_FILE, GLOBAL]);
	void store.ensurePartition(TOOL);
	store.setPref(TOOL, 'stale', 'A-stale');
	await becomeUser('B');
	const bView = store.getSnapshot().writers;
	assert.equal(bView.updatePrefs({ activeView: 'early' }), false, "refused until B's workspace has loaded, and says so");
	t.mock.timers.tick(1000);
	// The chrome and view still showing A write straight to the store; Documents.destroy flushes.
	for (const p of [SHELL, HOME]) store.setPref(p, 'x', 'A-stale');
	store.updateSetting(SHELL, 'a.stale', 'A-stale');
	store.setAppStateKey(HOME, 'documents', 'A-live');
	store.updateAppState((prev) => ({ ...prev, documents: 'A-live' }));
	store.flushNow();
	await release('A');
	// prefsHost awaits the partition before a realm's write.
	const realm = Promise.all([SHELL, HOME].map((p) => store.ensurePartition(p).then(() => store.setPref(p, 'realm', 'B'))));
	store.setPref(TOOL, 'theme', 'B');
	store.setAppStateKey(TOOL, 'k', 'B');
	store.updateSetting(TOOL, 's', 'B');
	await release('B');
	await realm;
	aView.updateAppState((prev) => ({ ...prev, documents: 'A-docs' }));
	assert.equal(aView.updatePrefs({ owner: 'A-prefs' } as never), false);
	assert.equal(bView.updatePrefs({ activeView: 'B' }), true);
	t.mock.timers.tick(1000);
	await settle();
	assert.deepEqual(shown(store), [{ owner: 'B', realm: 'B' }, { 'B.key': 'B' }, { documents: 'B' }, 'B', { owner: 'B', realm: 'B', activeView: 'B' }]);
	const asB = writes.filter((w) => w.user === 'B');
	assert.deepEqual(asB.map((w) => w.path).sort(), [TOOL_FILE, GLOBAL, HOME_FILE], "one save each, after B's read");
	assert.ok(!JSON.stringify(asB).includes('A-'), "nothing of A's is written as B");
	assert.deepEqual(asB.find((w) => w.path === TOOL_FILE)?.body, { prefs: { owner: 'B', theme: 'B' }, appState: { doc: 'B', k: 'B' }, settings: { s: 'B' } });
});

test("a realm's write waiting on a read is dropped when another user signs in before it answers", async () => {
	const { store, state, becomeUser, release } = makeStore();
	await becomeUser('A');
	// A's attach of the tool is reading; prefsHost queues A's realm writes behind it.
	state.hold = new Set([TOOL_FILE]);
	const aWrites = [store.writeWhenLoaded(TOOL, () => store.setPref(TOOL, 'r', 'A-realm')), store.writeWhenLoaded(TOOL, () => store.updateSetting(TOOL, 's', 'A-realm'))];
	await settle();
	await becomeUser('B');
	await release('A');
	await release('B');
	await Promise.all(aWrites);
	assert.deepEqual([store.prefsFor(TOOL), store.settingsFor(TOOL)], [{ owner: 'B' }, {}]);

	// C's realm writes the shell partition while C's global.json is reading; A signs in and loads first.
	state.hold = new Set([GLOBAL]);
	await becomeUser('C');
	const cWrites = [store.writeWhenLoaded(SHELL, () => store.setPref(SHELL, 'r', 'C-realm')), store.writeWhenLoaded(SHELL, () => store.updateSetting(SHELL, 's', 'C-realm'))];
	await settle();
	state.hold.clear();
	await becomeUser('A');
	await release('C');
	await Promise.all(cWrites);
	assert.deepEqual([store.prefsFor(SHELL), store.settingsFor(SHELL)], [{ owner: 'A' }, { 'A.key': 'A' }]);
});
