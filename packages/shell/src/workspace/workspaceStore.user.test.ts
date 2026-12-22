// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Another server or another user: the store reads its workspace again.
// The shell tsconfig keeps "types": []; this node:test suite opts back in.
/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import type { RocketRideClient } from 'rocketride';
import { WorkspaceStore, SHELL_PARTITION as SHELL, appPartition } from './workspaceStore';
import { prefsWriteOps } from '../ops/prefsHost';

const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));
const [GLOBAL, TOOL_FILE] = ['.workspace/global.json', '.workspace/acme.tool.workspace.json'];
const TOOL = appPartition('acme.tool');

test("another server or user is read again, even when both servers call their user 'local'", async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	// One client for every server, as in VS Code; each server and user has its own files (bob has none yet).
	const at = { uri: 'ws://a:5565', userId: 'local' };
	const owner = (): string => `${at.uri} ${at.userId}`;
	const reads: string[] = [];
	const writes: Array<{ owner: string; path: string; body: unknown }> = [];
	const client = {
		getConnectionInfo: () => ({ uri: at.uri }),
		getAccountInfo: () => ({ userId: at.userId }),
		fsReadJson: async (path: string) => {
			reads.push(path);
			if (at.userId === 'local' && path === GLOBAL) return { version: 3, activeAppId: 'vscode', shellPrefs: { owner: owner() }, settings: { owner: owner() } };
			if (at.userId === 'local' && path === TOOL_FILE) return { prefs: { owner: owner() }, appState: {} };
			throw new Error(`ENOENT ${path}`);
		},
		fsWriteJson: async (path: string, body: unknown) => void writes.push({ owner: owner(), path, body }),
	} as unknown as RocketRideClient;
	// The extension host's store (prefsMirror.ts): headless, offered the client again on every connect.
	const store = new WorkspaceStore({ defaultAppId: 'vscode', headless: true });
	const connectAs = (next: Partial<typeof at>): void => {
		store.setConnection(client, false);
		Object.assign(at, next);
		store.setConnection(client, true);
	};
	const shown = () => [store.prefsFor(SHELL), store.settingsFor(SHELL), store.prefsFor(TOOL)];
	const A = 'ws://a:5565 local';
	const B = 'ws://b:5565 local';

	connectAs({});
	await store.ensurePartition(TOOL);
	for (const partition of [SHELL, TOOL]) store.setPref(partition, 'edit', 'kept');
	connectAs({});
	await settle();
	assert.deepEqual(shown(), [{ owner: A, edit: 'kept' }, { owner: A }, { owner: A, edit: 'kept' }], 'the same server and user: nothing is read again');

	// The user picks server B; A's edits come due for their save before B's files are read.
	const published: unknown[] = [];
	const offPublished = store.onPrefsChanged((partition) => partition === TOOL && published.push(store.prefsFor(TOOL)));
	connectAs({ uri: 'ws://b:5565' });
	offPublished();
	assert.deepEqual(published, [{}], "a mirror stops showing A's bag while B's file is read");
	assert.equal(store.getSnapshot().loaded, false, 'a view keyed on loaded tears down at once');
	t.mock.timers.tick(1000);
	await settle();
	assert.equal(store.getSnapshot().loaded, true);
	assert.deepEqual(shown(), [{ owner: B }, { owner: B }, { owner: B }], 'the attached partition is read again');
	store.setPref(TOOL, 'theme', 'dark');
	t.mock.timers.tick(1000);
	assert.deepEqual(writes, [{ owner: B, path: TOOL_FILE, body: { prefs: { owner: B, theme: 'dark' }, appState: {} } }], "nothing of A's is written to B");

	connectAs({ userId: 'bob' });
	await settle();
	assert.deepEqual([store.prefsFor(SHELL), store.settingsFor(SHELL), store.prefsFor(TOOL).owner], [{}, {}, undefined], 'another user on the same server');
	assert.ok(!reads.includes('.workspace/vscode.workspace.json'), 'the headless placeholder is never probed');
});

test('a shell pref set while global.json is still being read is not saved over it', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	let release = (): void => {};
	const writes: string[] = [];
	const client = {
		fsReadJson: () => new Promise((resolve) => (release = () => resolve({ version: 3, shellPrefs: { kept: 1 }, settings: { kept: 1 } }))),
		fsWriteJson: async (path: string) => void writes.push(path),
	} as unknown as RocketRideClient;
	const store = new WorkspaceStore({ defaultAppId: 'vscode', headless: true });
	store.setConnection(client, true);
	store.setPref(SHELL, 'theme', 'dark');
	t.mock.timers.tick(1000);
	release();
	await settle();
	assert.deepEqual([writes, store.settingsFor(SHELL)], [[], { kept: 1 }]);
});

test('a write made while its file is being read is merged into the file, and saved where there is no file yet', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const held: Array<() => void> = [];
	const writes: Record<string, unknown> = {};
	const client = {
		// A server with no global.json yet; the tool's file is there.
		fsReadJson: (path: string) => new Promise((resolve, reject) => held.push(() => (path === GLOBAL ? reject(new Error('ENOENT')) : resolve({ prefs: { kept: 1 }, appState: { doc: 1 } })))),
		fsWriteJson: async (path: string, body: unknown) => void (writes[path] = body),
	} as unknown as RocketRideClient;
	const store = new WorkspaceStore({ defaultAppId: 'vscode', headless: true });
	store.setConnection(client, true);
	void store.ensurePartition(TOOL);
	// The extension host's own writers call the store directly, without waiting for the read.
	store.setPref(SHELL, 'theme', 'dark');
	store.setPref(TOOL, 'x', 1);
	store.setAppStateKey(TOOL, 'doc2', 2);
	store.updateSetting(TOOL, 'y', 3);
	for (const release of held) release();
	await settle();
	t.mock.timers.tick(1000);
	assert.deepEqual(writes, {
		[GLOBAL]: { version: 3, activeAppId: 'vscode', shellPrefs: { theme: 'dark' }, settings: {} },
		[TOOL_FILE]: { prefs: { kept: 1, x: 1 }, appState: { doc: 1, doc2: 2 }, settings: { y: 3 } },
	});
});

test("a view's write to the active app while its file is read again is merged into the file", async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const at = { userId: 'alice' };
	let hold = false;
	let release = (): void => {};
	const writes: Record<string, unknown> = {};
	const client = {
		getAccountInfo: () => ({ userId: at.userId }),
		fsReadJson: (path: string) =>
			new Promise((resolve, reject) => {
				const answer = (): void => (path === TOOL_FILE ? resolve({ prefs: { kept: 1 }, appState: { doc: 1 } }) : reject(new Error('ENOENT')));
				if (hold && path === TOOL_FILE) release = answer;
				else answer();
			}),
		fsWriteJson: async (path: string, body: unknown) => void (writes[path] = body),
		clearAllMonitors: async () => {},
		identify: async () => {},
	} as unknown as RocketRideClient;
	// The browser shell's store: the person is on the tool when another user signs in on the same page.
	const store = new WorkspaceStore({ defaultAppId: 'home' });
	store.setConnection(client, true);
	await settle();
	await store.switchApp('acme.tool');
	hold = true;
	at.userId = 'bob';
	store.setConnection(client, true);
	store.updatePrefs({ activeView: 'grid' });
	store.updateAppState((prev) => ({ ...prev, doc2: 2 }));
	release();
	await settle();
	t.mock.timers.tick(1000);
	assert.deepEqual(writes[TOOL_FILE], { prefs: { kept: 1, activeView: 'grid' }, appState: { doc: 1, doc2: 2 } });
});

test('a read still in flight when the server or user changes is dropped, and its file is read again', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const at = { userId: 'alice' };
	// Every read answers with the files of the user who asked for it, when the test lets it.
	const held: Array<{ read: string; answer: () => void }> = [];
	const writes: Record<string, unknown> = {};
	const client = {
		getAccountInfo: () => ({ userId: at.userId }),
		fsReadJson: (path: string) => {
			const user = at.userId;
			return new Promise((resolve) => held.push({ read: `${user} ${path}`, answer: () => resolve(path === GLOBAL ? { version: 3, shellPrefs: { user }, settings: {} } : { prefs: { user }, appState: {} }) }));
		},
		fsWriteJson: async (path: string, body: unknown) => void (writes[path] = body),
	} as unknown as RocketRideClient;
	const store = new WorkspaceStore({ defaultAppId: 'vscode', headless: true });
	store.setConnection(client, true);
	void store.ensurePartition(TOOL); // a frame attaches; neither of alice's files has been read yet
	store.setPref(TOOL, 'held', 'alice'); // held behind alice's read: never written to bob's file
	at.userId = 'bob';
	store.setConnection(client, true);
	assert.deepEqual(
		held.map((entry) => entry.read),
		[`alice ${GLOBAL}`, `alice ${TOOL_FILE}`, `bob ${TOOL_FILE}`, `bob ${GLOBAL}`],
		"bob's files are asked for"
	);
	// Alice's tool file lands before bob's, her global.json after his.
	const answer = async (index: number): Promise<void> => (held[index].answer(), await settle());
	await answer(1);
	store.setPref(TOOL, 'x', 1); // bob's read is still the one in flight: the write waits for it
	await answer(3);
	assert.equal(store.getSnapshot().loaded, false, "loaded waits for the attached partition's read");
	await answer(2);
	assert.equal(store.getSnapshot().loaded, true);
	await answer(0);
	assert.deepEqual([store.prefsFor(SHELL), store.prefsFor(TOOL)], [{ user: 'bob' }, { user: 'bob', x: 1 }]);
	t.mock.timers.tick(1000);
	assert.deepEqual(writes, { [TOOL_FILE]: { prefs: { user: 'bob', x: 1 }, appState: {} } });
});

// A browser shell whose tool file is held for the users in `heldFor`, until `held[user]()`.
function shellWithHeldToolFile(...heldFor: string[]) {
	const at = { userId: 'alice' };
	const held: Record<string, () => void> = {};
	const writes: Record<string, unknown> = {};
	const client = {
		getAccountInfo: () => ({ userId: at.userId }),
		fsReadJson: (path: string) =>
			new Promise((resolve, reject) => {
				const user = at.userId;
				const answer = (): void => (path === TOOL_FILE ? resolve({ prefs: { user }, appState: {} }) : reject(new Error('ENOENT')));
				if (heldFor.includes(user) && path === TOOL_FILE) held[user] = answer;
				else answer();
			}),
		fsWriteJson: async (path: string, body: unknown) => void (writes[path] = body),
		clearAllMonitors: async () => {},
		identify: async () => {},
	} as unknown as RocketRideClient;
	const connectAs = (store: WorkspaceStore, userId: string): void => {
		at.userId = userId;
		store.setConnection(client, true);
	};
	return { held, writes, connectAs };
}

test("a write to the startup app while its file is read for another user waits for the read", async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { held, writes, connectAs } = shellWithHeldToolFile('bob', 'carol');
	const store = new WorkspaceStore({ defaultAppId: 'acme.tool' });
	connectAs(store, 'alice');
	await settle();
	connectAs(store, 'bob');
	await settle();
	connectAs(store, 'carol');
	await settle();
	held.bob(); // a read since replaced settles: carol's is still the one in flight
	await settle();
	store.updatePrefs({ activeView: 'grid' });
	t.mock.timers.tick(1000);
	assert.deepEqual(writes, {}, "nothing is saved over carol's file while it is read");
	held.carol();
	await settle();
	t.mock.timers.tick(1000);
	assert.deepEqual(writes[TOOL_FILE], { prefs: { user: 'carol', activeView: 'grid' }, appState: {} });
});

test("a switch still reading the previous user's file does not keep it, even when the next user asks for the same app", async () => {
	const { held, connectAs } = shellWithHeldToolFile('alice');
	const store = new WorkspaceStore({ defaultAppId: 'home' });
	connectAs(store, 'alice');
	await settle();
	const switching = store.switchApp('acme.tool');
	await settle();
	connectAs(store, 'bob');
	const asked = store.switchApp('acme.tool');
	held.alice();
	await Promise.all([switching, asked]);
	assert.deepEqual(store.prefsFor(TOOL), { user: 'bob' });
});

test("the first load's read of the startup app, landing after the user changed, is dropped", async () => {
	const { held, connectAs } = shellWithHeldToolFile('alice');
	const store = new WorkspaceStore({ defaultAppId: 'acme.tool' });
	connectAs(store, 'alice');
	await settle();
	connectAs(store, 'bob');
	await settle();
	held.alice();
	await settle();
	assert.deepEqual(store.prefsFor(TOOL), { user: 'bob' });
});

test('a save that comes due after the connection dropped is not sent', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const { writes, connectAs } = shellWithHeldToolFile();
	const store = new WorkspaceStore({ defaultAppId: 'acme.tool' });
	connectAs(store, 'alice');
	await settle();
	store.updatePrefs({ theme: 'dark' }); // the app's file and global.json both come due
	store.setConnection(null, false);
	t.mock.timers.tick(1000);
	assert.deepEqual(writes, {});
});

test("a reader waiting on a partition's read across a change of user gets the next user's bag", async () => {
	const { held, connectAs } = shellWithHeldToolFile('alice', 'bob');
	const store = new WorkspaceStore({ defaultAppId: 'home' });
	connectAs(store, 'alice');
	const ready = store.ensurePartition(TOOL).then(() => store.prefsFor(TOOL));
	connectAs(store, 'bob');
	held.alice();
	await settle();
	held.bob();
	assert.deepEqual(await ready, { user: 'bob' });
});

test("a reader waiting on the startup app's read across two changes of user gets the last user's bag", async () => {
	const { held, connectAs } = shellWithHeldToolFile('bob', 'carol');
	const store = new WorkspaceStore({ defaultAppId: 'acme.tool' });
	connectAs(store, 'alice');
	await settle();
	connectAs(store, 'bob');
	await settle();
	const ready = store.ensurePartition(TOOL).then(() => store.prefsFor(TOOL));
	connectAs(store, 'carol');
	await settle();
	held.bob();
	await settle();
	held.carol();
	assert.deepEqual(await ready, { user: 'carol' });
});

test("a global.json save pending or held for the previous user is not sent for the next", async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	// held: alice's global.json is never read, and bob's read fails; pending: alice's is read, bob's never is.
	for (const held of [true, false]) {
		const at = { userId: 'alice' };
		const writes: string[] = [];
		const client = {
			getAccountInfo: () => ({ userId: at.userId }),
			fsReadJson: () => ((at.userId === 'alice') === held ? new Promise(() => {}) : held ? Promise.reject(new Error('Connection lost')) : Promise.resolve({ version: 3, shellPrefs: {}, settings: {} })),
			fsWriteJson: async (path: string) => void writes.push(path),
		} as unknown as RocketRideClient;
		const store = new WorkspaceStore({ defaultAppId: 'vscode', headless: true });
		store.setConnection(client, true);
		await settle();
		store.setPref(SHELL, 'k', 'alice');
		at.userId = 'bob';
		store.setConnection(client, true);
		store.flushNow();
		await settle();
		t.mock.timers.tick(1000);
		assert.deepEqual(writes, [], held ? 'held' : 'pending');
	}
});

test("a realm's write for the previous user, still waiting for its file, is not saved for the next", async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	for (const op of ['shell.setPref', 'shell.updateSetting'] as const) {
		const { held, writes, connectAs } = shellWithHeldToolFile('alice');
		const store = new WorkspaceStore({ defaultAppId: 'home' });
		connectAs(store, 'alice');
		void prefsWriteOps(store)[op]({ partition: TOOL, key: 'k', value: 'alice' });
		connectAs(store, 'bob');
		held.alice();
		await settle();
		t.mock.timers.tick(1000);
		assert.deepEqual(writes, {}, op);
	}
});
