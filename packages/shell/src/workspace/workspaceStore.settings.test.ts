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
// PARTITION-RESIDENT SETTINGS — the storage cutover's load-bearing behaviors
// =============================================================================
//
// Settings deltas live in their OWNING partition's file (shell → global.json,
// apps → <id>.workspace.json); the legacy flat settings.json is NEVER read
// nor written. These tests pin exactly that, over a stub fs client.
// =============================================================================

// The shell tsconfig deliberately keeps the browser surface node-free
// ("types": []); this co-located node:test suite opts back in explicitly.
/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import type { RocketRideClient } from 'rocketride';
import { WorkspaceStore, SHELL_PARTITION, appPartition } from './workspaceStore';

/** One microtask-queue drain (the store's load path awaits plain promises). */
const settle = async (): Promise<void> => {
	for (let i = 0; i < 5; i++) await Promise.resolve();
};

/** An in-memory fs stub recording every read and write by path. */
function makeClient(files: Record<string, unknown>, read?: (path: string) => Promise<unknown>, getUserId?: () => string) {
	const reads: string[] = [];
	const writes = new Map<string, unknown>();
	const client = {
		getAccountInfo: () => ({ userId: getUserId?.() }),
		fsReadJson: async (path: string) => {
			reads.push(path);
			if (read) return read(path);
			if (path in files) return files[path];
			throw new Error(`ENOENT ${path}`);
		},
		fsListDir: async (dir: string) => {
			const entries = Object.keys(files)
				.filter((path) => path.startsWith(`${dir}/`))
				.map((path) => ({ name: path.slice(dir.length + 1), type: 'file' }));
			return { entries, count: entries.length };
		},
		fsWriteJson: async (path: string, body: unknown) => {
			writes.set(path, body);
		},
		clearAllMonitors: async () => {},
		identify: async () => {},
	};
	return { client: client as unknown as RocketRideClient, reads, writes };
}

/** A connected store over the stub, fully loaded. */
async function makeStore(files: Record<string, unknown>) {
	const fs = makeClient(files);
	const store = new WorkspaceStore({ defaultAppId: 'test.app' });
	const loaded = new Promise<void>((resolve) => {
		const unsubscribe = store.subscribe(() => {
			if (!store.getSnapshot().loaded) return;
			unsubscribe();
			resolve();
		});
	});
	store.setConnection(fs.client, true);
	await loaded;
	return { store, ...fs };
}

test('load reads shell settings from global.json and NEVER touches settings.json', async () => {
	const { store, reads } = await makeStore({
		'.workspace/global.json': { version: 3, activeAppId: 'test.app', shellPrefs: { theme: 'light' }, settings: { 'rocketride.general.sidebar': 'rocketride' } },
	});

	assert.equal(store.getSnapshot().loaded, true);
	assert.equal(store.getSnapshot().settings['rocketride.general.sidebar'], 'rocketride');
	assert.equal(reads.some((p) => p.endsWith('/settings.json')), false, 'the legacy flat file must never be read');
});

test('shell-partition updates land in global.json (deltas only; undefined deletes)', async () => {
	const { store, writes } = await makeStore({});

	store.updateSetting(SHELL_PARTITION, 'rocketride.general.sidebar', 'vscode');
	store.flushNow();
	await settle();
	let global = writes.get('.workspace/global.json') as { settings?: Record<string, unknown> };
	assert.equal(global.settings?.['rocketride.general.sidebar'], 'vscode');

	store.updateSetting(SHELL_PARTITION, 'rocketride.general.sidebar', undefined);
	store.flushNow();
	await settle();
	global = writes.get('.workspace/global.json') as { settings?: Record<string, unknown> };
	assert.equal('rocketride.general.sidebar' in (global.settings ?? {}), false, 'reset deletes the delta');
});

test('app-partition updates ride the partition file and join the merged snapshot', async () => {
	const { store, writes } = await makeStore({});
	const partition = appPartition('builtin.pipelines');

	store.updateSetting(partition, 'rocketride.pipeBuilder.pipelineTTL', 1800);
	assert.equal(store.getSnapshot().settings['rocketride.pipeBuilder.pipelineTTL'], 1800, 'merged view sees the delta immediately');
	assert.deepEqual(store.settingsFor(partition), { 'rocketride.pipeBuilder.pipelineTTL': 1800 });

	await store.ensurePartition(partition);
	store.flushNow();
	await settle();
	const slice = writes.get('.workspace/builtin.pipelines.workspace.json') as { settings?: Record<string, unknown> };
	assert.equal(slice.settings?.['rocketride.pipeBuilder.pipelineTTL'], 1800);
	assert.equal(writes.has('.workspace/settings.json'), false, 'the legacy flat file must never be written');
});

test('ensurePartition pulls a partition file whose settings join the merged view', async () => {
	const partition = appPartition('builtin.pipelines');
	const { store } = await makeStore({
		'.workspace/builtin.pipelines.workspace.json': { prefs: { activeView: 'x' }, appState: {}, settings: { 'rocketride.pipeBuilder.pipelineTraceLevel': 'none' } },
	});

	assert.equal(store.getSnapshot().settings['rocketride.pipeBuilder.pipelineTraceLevel'], undefined, 'not loaded yet');
	await store.ensurePartition(partition);
	assert.equal(store.getSnapshot().settings['rocketride.pipeBuilder.pipelineTraceLevel'], 'none');
});

test('shell and partition deltas merge; settingsFor stays per-partition', async () => {
	const { store } = await makeStore({
		'.workspace/global.json': { version: 3, activeAppId: 'test.app', settings: { 'rocketride.general.sidebar': 'cursor' } },
	});
	const partition = appPartition('acme.tool');
	store.updateSetting(partition, 'acme.tool.flag', true);

	const merged = store.getSnapshot().settings;
	assert.equal(merged['rocketride.general.sidebar'], 'cursor');
	assert.equal(merged['acme.tool.flag'], true);
	assert.deepEqual(store.settingsFor(SHELL_PARTITION), { 'rocketride.general.sidebar': 'cursor' });
	assert.deepEqual(store.settingsFor(partition), { 'acme.tool.flag': true });
	await store.ensurePartition(partition);
	store.flushNow();
});

test('an offline-attached tool saves the disk state plus explicit edits after reconnect', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const file = '.workspace/acme.tool.workspace.json';
	const partition = appPartition('acme.tool');
	const saved = { prefs: { activeView: 'saved-view', layout: 'wide' }, settings: { keep: true, reset: true }, appState: { document: 42 } };
	let finishRead!: (slice: typeof saved) => void;
	const pending = new Promise<typeof saved>((resolve) => {
		finishRead = resolve;
	});
	const { client, reads, writes } = makeClient({ [file]: saved }, async (path) => {
		if (path === file) return pending;
		throw new Error('No file');
	});
	const store = new WorkspaceStore({ defaultAppId: 'test.app' });
	store.setConnection(client, false);
	await store.ensurePartition(partition);
	assert.equal(reads.includes(file), false);

	store.setConnection(client, true);
	store.setPref(partition, 'activeView', 'welcome'); // deliberately the same value as the offline seed
	store.updateSetting(partition, 'reset', undefined);
	store.setAppStateKey(partition, 'newDocument', 43);
	const hydrated = store.ensurePartition(partition);
	t.mock.timers.tick(500);
	store.flushNow();
	assert.equal(writes.has(file), false, 'neither debounce nor flush may write before hydration');

	finishRead(saved);
	await hydrated;
	store.flushNow();
	assert.equal(reads.filter((path) => path === file).length, 1, 'one read serves all concurrent edits');
	assert.deepEqual(writes.get(file), {
		prefs: { activeView: 'welcome', layout: 'wide' },
		settings: { keep: true },
		appState: { document: 42, newDocument: 43 },
	});
});

test('a failed read of an existing partition never authorizes saving the seed', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const file = '.workspace/acme.tool.workspace.json';
	const partition = appPartition('acme.tool');
	const { client, writes } = makeClient({ [file]: { prefs: { activeView: 'saved-view' }, appState: { document: 42 } } }, async () => {
		throw new Error('Read failed');
	});
	const store = new WorkspaceStore({ defaultAppId: 'test.app' });
	store.setConnection(client, false);
	await store.ensurePartition(partition);
	store.setConnection(client, true);
	store.setPref(partition, 'activeView', 'new-view');
	await store.ensurePartition(partition);
	store.flushNow();
	t.mock.timers.tick(500);
	assert.equal(writes.has(file), false);
	assert.equal(store.prefsFor(partition).activeView, 'new-view');
});

test('an offline-attached tool with no saved file can still make its first save', async () => {
	const partition = appPartition('acme.tool');
	const file = '.workspace/acme.tool.workspace.json';
	const { client, reads, writes } = makeClient({});
	const store = new WorkspaceStore({ defaultAppId: 'test.app' });
	store.setConnection(client, false);
	await store.ensurePartition(partition);
	store.setConnection(client, true);
	store.setPref(partition, 'activeView', 'new-view');
	await store.ensurePartition(partition);
	store.flushNow();
	assert.ok(reads.includes(file), 'attempt to load any saved state before the first write');
	assert.equal((writes.get(file) as { prefs: { activeView: string } }).prefs.activeView, 'new-view');
});

test('disconnect preserves loaded slices and hydration preserves untouched app state', async () => {
	const partition = appPartition('acme.tool');
	const file = '.workspace/acme.tool.workspace.json';
	const { store, client, writes } = await makeStore({
		'.workspace/test.app.workspace.json': { prefs: { activeView: 'cached-view' }, appState: { cached: true } },
		[file]: { prefs: { activeView: 'saved-view' }, appState: { document: 42, old: 1 } },
	});
	store.setConnection(client, false);
	assert.deepEqual(store.appStateFor(appPartition('test.app')), { cached: true });
	await store.ensurePartition(partition);
	store.setConnection(null, false);
	await store.switchApp('acme.tool');
	store.setAppStateKey(partition, 'old', 2);
	let calls = 0;
	store.updateAppState((prev) => {
		calls++;
		const next: Record<string, unknown> = { ...prev, newDocument: 43 };
		delete next.old;
		return next;
	});
	store.setConnection(client, true);
	await store.ensurePartition(partition);
	store.flushNow();
	assert.equal(calls, 1);
	assert.deepEqual(writes.get(file), { prefs: { activeView: 'saved-view' }, appState: { document: 42, newDocument: 43 } });
});

test('a hydrated app write cannot run on a replacement connection', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const partition = appPartition('acme.tool');
	const file = '.workspace/acme.tool.workspace.json';
	const { store, client, writes } = await makeStore({ [file]: { prefs: { activeView: 'old-workspace' }, appState: {} } });
	const replacement = makeClient({});
	store.setConnection(client, false);
	await store.ensurePartition(partition);
	store.setConnection(null, false);
	await store.switchApp('acme.tool');
	store.setConnection(client, true);
	store.setPref(partition, 'activeView', 'edit-for-old-workspace');
	await store.ensurePartition(partition);
	store.setConnection(replacement.client, true);
	t.mock.timers.tick(500);
	store.flushNow();
	await store.switchApp('test.app');
	assert.equal(writes.has(file), false);
	assert.equal(replacement.writes.has(file), false);
});

test('a dirty app write survives the same workspace disconnect past its debounce', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const file = '.workspace/test.app.workspace.json';
	const saved = { prefs: { activeView: 'saved-view' }, appState: { oldDocument: 42 } };
	const { store, client, writes } = await makeStore({ [file]: saved });
	store.updateAppState((prev) => ({ ...prev, newDocument: 43 }));

	store.setConnection(null, false);
	store.flushNow();
	t.mock.timers.tick(1000);
	assert.equal(writes.has(file), false);

	store.setConnection(client, true);
	t.mock.timers.tick(500);
	assert.deepEqual(writes.get(file), { ...saved, appState: { oldDocument: 42, newDocument: 43 } });
});

test('switch flushes a hydrated app changed while offline, without waiting for a debounce', async () => {
	const file = '.workspace/test.app.workspace.json';
	const saved = { prefs: { activeView: 'saved-view' }, appState: { oldDocument: 42 } };
	const { store, client, writes } = await makeStore({ [file]: saved });

	store.setConnection(client, false);
	store.updatePrefs({ activeView: 'offline-edit' });
	await store.switchApp('acme.tool');
	assert.equal(writes.has(file), false);

	store.setConnection(client, true);
	await store.switchApp('test.app');
	await store.switchApp('acme.tool');
	assert.deepEqual(writes.get(file), { ...saved, prefs: { activeView: 'offline-edit' } });
	store.flushNow();
});

test('the same workspace reconnect restarts a pending attach and ignores the stale read', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const partition = appPartition('acme.tool');
	const file = '.workspace/acme.tool.workspace.json';
	const saved = { prefs: { activeView: 'current-view' }, appState: { document: 42 } };
	let finishStale!: (slice: typeof saved) => void;
	const stale = new Promise<typeof saved>((resolve) => {
		finishStale = resolve;
	});
	let attempts = 0;
	const { client, writes } = makeClient({ [file]: saved }, async (path) => {
		if (path !== file) throw new Error('No file');
		return ++attempts === 1 ? stale : saved;
	});
	const store = new WorkspaceStore({ defaultAppId: 'test.app' });
	store.setConnection(client, true);
	await settle();

	const firstAttach = store.ensurePartition(partition);
	store.setPref(partition, 'layout', 'wide');
	store.setConnection(client, false);
	store.setConnection(client, true);
	await settle();
	assert.equal(attempts, 2, 'reconnect retries the attach without a second caller');

	finishStale({ prefs: { activeView: 'stale-view' }, appState: { document: 0 } });
	await firstAttach;
	t.mock.timers.tick(500);
	assert.deepEqual(writes.get(file), { ...saved, prefs: { activeView: 'current-view', layout: 'wide' } });
});

test('a later edit on a replacement client uses that workspace baseline', async () => {
	const file = '.workspace/test.app.workspace.json';
	const saved = { prefs: { activeView: 'other-workspace' }, appState: { other: 43 } };
	const { store, client, writes } = await makeStore({ [file]: { prefs: { activeView: 'old-workspace' }, appState: { old: 42 } } });
	const replacement = makeClient({ [file]: saved });
	store.setAppStateKey(store.activePartition, 'oldPending', true);
	store.setConnection(null, false);
	store.setConnection(replacement.client, true);
	await settle();
	store.setPref(store.activePartition, 'layout', 'wide');
	await store.ensurePartition(store.activePartition);
	store.flushNow();

	assert.equal(writes.has(file), false);
	assert.deepEqual(replacement.writes.get(file), { ...saved, prefs: { activeView: 'other-workspace', layout: 'wide' } });
});

test('a different authenticated user on the same client does not inherit pending or cached state', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const file = '.workspace/test.app.workspace.json';
	const global = '.workspace/global.json';
	let userId = 'first';
	const saved = { prefs: { activeView: 'saved-view', theme: 'current-theme' }, appState: { current: true } };
	const { client, writes } = makeClient(
		{},
		async (path) => {
			if (path === global && userId === 'first') return { shellPrefs: { theme: 'old-theme' }, settings: { oldSetting: true } };
			if (path === file) return userId === 'first' ? { prefs: { activeView: 'old-view' }, appState: { old: true } } : saved;
			throw new Error('No file');
		},
		() => userId,
	);
	const store = new WorkspaceStore({ defaultAppId: 'test.app' });
	store.setConnection(client, true);
	await settle();
	await store.ensurePartition(store.activePartition);
	await settle();
	store.setAppStateKey(store.activePartition, 'oldPending', true);
	store.updateSetting(SHELL_PARTITION, 'oldPendingSetting', true);

	store.setConnection(client, false);
	userId = 'second';
	store.setConnection(client, true);
	await settle();
	await store.ensurePartition(store.activePartition);
	await settle();
	t.mock.timers.tick(500);
	assert.equal(writes.size, 0);
	assert.deepEqual(store.settingsFor(SHELL_PARTITION), {});
	assert.equal(store.getSnapshot().prefs.theme, 'current-theme');

	store.setAppStateKey(store.activePartition, 'newEdit', true);
	store.flushNow();
	assert.deepEqual(writes.get(file), { ...saved, appState: { current: true, newEdit: true } });
});

test('an in-progress app switch survives a reconnect to the same workspace', async () => {
	const file = '.workspace/acme.tool.workspace.json';
	const { store, client } = await makeStore({ [file]: { prefs: { activeView: 'saved-tool' }, appState: {} } });
	let finishMonitors!: () => void;
	const monitors = new Promise<void>((resolve) => {
		finishMonitors = resolve;
	});
	client.clearAllMonitors = () => monitors;

	const switching = store.switchApp('acme.tool');
	store.setConnection(client, false);
	store.setConnection(client, true);
	finishMonitors();
	await switching;
	assert.equal(store.getSnapshot().activeAppId, 'acme.tool');
	assert.equal(store.getSnapshot().prefs.activeView, 'saved-tool');
	store.flushNow();
});

test('a headless host does not probe its placeholder after connecting from offline', async () => {
	const { client, reads, writes } = makeClient({});
	const store = new WorkspaceStore({ defaultAppId: 'vscode', headless: true });
	store.setConnection(client, false);
	store.setConnection(client, true);
	await settle();

	assert.equal(store.getSnapshot().loaded, true);
	assert.deepEqual(reads, ['.workspace/global.json']);
	assert.equal(writes.size, 0);
});

test('recovering a provisional active app keeps the shell theme and panel state', async () => {
	const file = '.workspace/test.app.workspace.json';
	const saved = { prefs: { activeView: 'saved-view', theme: 'old-theme', sidePanelOpen: false }, appState: { document: 42 } };
	let readApp = false;
	const { client } = makeClient({ [file]: saved }, async (path) => {
		if (path === '.workspace/global.json') return { shellPrefs: { theme: 'shell-theme', sidePanelOpen: true } };
		if (path === file && readApp) return saved;
		throw new Error('Temporarily unreadable');
	});
	const store = new WorkspaceStore({ defaultAppId: 'test.app' });
	store.setConnection(client, true);
	await settle();
	await settle();
	assert.equal(store.getSnapshot().loaded, true);
	assert.equal(store.getSnapshot().prefs.theme, 'shell-theme');

	readApp = true;
	await store.ensurePartition(store.activePartition);
	assert.deepEqual(store.getSnapshot().prefs, { activeView: 'saved-view', theme: 'shell-theme', sidePanelOpen: true });
	assert.deepEqual(store.getSnapshot().appState, { document: 42 });
});

test('a failed app write stays dirty for an explicit retry without spinning', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const file = '.workspace/test.app.workspace.json';
	const { store, client } = await makeStore({ [file]: { prefs: { activeView: 'saved-view' }, appState: {} } });
	let attempts = 0;
	client.fsWriteJson = async () => {
		attempts++;
		throw new Error('Persistent write failure');
	};

	store.setAppStateKey(store.activePartition, 'newDocument', 43);
	store.flushNow();
	await settle();
	t.mock.timers.tick(2000);
	assert.equal(attempts, 1, 'do not retry a failed write on the same socket without another trigger');

	store.flushNow();
	await settle();
	assert.equal(attempts, 2, 'another explicit flush can retry the same edit');
	t.mock.timers.tick(2000);
	assert.equal(attempts, 2);
});

test('a failed old socket write is retried after reconnect to the same workspace', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const file = '.workspace/test.app.workspace.json';
	const { store, client, writes } = await makeStore({ [file]: { prefs: { activeView: 'saved-view' }, appState: {} } });
	let failOld!: (error: Error) => void;
	const oldWrite = new Promise<void>((_, reject) => {
		failOld = reject;
	});
	let attempts = 0;
	client.fsWriteJson = async (path, body) => {
		if (++attempts === 1) return oldWrite;
		writes.set(path, body);
	};

	store.setAppStateKey(store.activePartition, 'newDocument', 43);
	store.flushNow();
	store.setConnection(client, false);
	store.setConnection(client, true);
	t.mock.timers.tick(500);
	assert.equal(attempts, 1, 'keep one write in flight per partition');

	failOld(new Error('Old socket closed'));
	await settle();
	t.mock.timers.tick(500);
	await settle();
	assert.equal(attempts, 2);
	assert.deepEqual(writes.get(file), { prefs: { activeView: 'saved-view' }, appState: { newDocument: 43 } });
});

test('a successful write does not clear a newer dirty edit', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const file = '.workspace/test.app.workspace.json';
	const { store, client, writes } = await makeStore({ [file]: { prefs: { activeView: 'saved-view' }, appState: {} } });
	let acknowledge!: () => void;
	const firstWrite = new Promise<void>((resolve) => {
		acknowledge = resolve;
	});
	let attempts = 0;
	client.fsWriteJson = async (path, body) => {
		if (++attempts === 1) await firstWrite;
		writes.set(path, body);
	};

	store.setAppStateKey(store.activePartition, 'firstEdit', 42);
	store.flushNow();
	store.setAppStateKey(store.activePartition, 'secondEdit', 43);
	t.mock.timers.tick(500);
	assert.equal(attempts, 1);

	acknowledge();
	await settle();
	t.mock.timers.tick(500);
	await settle();
	assert.equal(attempts, 2);
	assert.deepEqual(writes.get(file), { prefs: { activeView: 'saved-view' }, appState: { firstEdit: 42, secondEdit: 43 } });
});

test('dispose drains an edit that arrived while its write was in flight', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const file = '.workspace/test.app.workspace.json';
	const { store, client, writes } = await makeStore({ [file]: { prefs: { activeView: 'saved-view' }, appState: {} } });
	let acknowledge!: () => void;
	const firstWrite = new Promise<void>((resolve) => {
		acknowledge = resolve;
	});
	let attempts = 0;
	client.fsWriteJson = async (path, body) => {
		if (++attempts === 1) await firstWrite;
		writes.set(path, body);
	};

	store.setAppStateKey(store.activePartition, 'firstEdit', 42);
	store.flushNow();
	store.setAppStateKey(store.activePartition, 'secondEdit', 43);
	store.dispose();
	acknowledge();
	await settle();
	await settle();

	assert.equal(attempts, 2, 'the edit queued behind the in-flight write is written before detaching');
	assert.deepEqual(writes.get(file), { prefs: { activeView: 'saved-view' }, appState: { firstEdit: 42, secondEdit: 43 } });
});

test('dispose still drains the latest edit when the in-flight write fails', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const file = '.workspace/test.app.workspace.json';
	const { store, client, writes } = await makeStore({ [file]: { prefs: { activeView: 'saved-view' }, appState: {} } });
	let failFirst!: (error: Error) => void;
	const firstWrite = new Promise<void>((_, reject) => {
		failFirst = reject;
	});
	let attempts = 0;
	client.fsWriteJson = async (path, body) => {
		if (++attempts === 1) await firstWrite;
		writes.set(path, body);
	};

	store.setAppStateKey(store.activePartition, 'firstEdit', 42);
	store.flushNow();
	store.setAppStateKey(store.activePartition, 'secondEdit', 43);
	store.dispose();
	failFirst(new Error('write failed'));
	await settle();
	await settle();

	assert.equal(attempts, 2, 'a failed write does not strand the edit queued behind it');
	assert.deepEqual(writes.get(file), { prefs: { activeView: 'saved-view' }, appState: { firstEdit: 42, secondEdit: 43 } });
});

test('a reconnect write waits for the disposal drain instead of overlapping it', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const file = '.workspace/test.app.workspace.json';
	const { store, client, writes } = await makeStore({ [file]: { prefs: { activeView: 'saved-view' }, appState: {} } });
	let acknowledge!: () => void;
	const firstWrite = new Promise<void>((resolve) => {
		acknowledge = resolve;
	});
	let attempts = 0;
	client.fsWriteJson = async (path, body) => {
		if (++attempts === 1) await firstWrite;
		writes.set(path, body);
	};

	store.setAppStateKey(store.activePartition, 'firstEdit', 42);
	store.flushNow();
	store.setAppStateKey(store.activePartition, 'secondEdit', 43);
	store.dispose();
	store.setConnection(client, true);
	t.mock.timers.tick(500);
	assert.equal(attempts, 1, 'the reconnect does not start a second write to the same file');

	acknowledge();
	await settle();
	t.mock.timers.tick(500);
	await settle();

	assert.equal(attempts, 2);
	assert.deepEqual(writes.get(file), { prefs: { activeView: 'saved-view' }, appState: { firstEdit: 42, secondEdit: 43 } });
});

test('a completion from a replaced workspace does not affect its new writes', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const file = '.workspace/test.app.workspace.json';
	const { store, client } = await makeStore({ [file]: { prefs: { activeView: 'old-view' }, appState: {} } });
	let failOld!: (error: Error) => void;
	client.fsWriteJson = () =>
		new Promise<void>((_, reject) => {
			failOld = reject;
		});
	store.setAppStateKey(store.activePartition, 'oldEdit', true);
	store.flushNow();

	const saved = { prefs: { activeView: 'current-view' }, appState: { saved: 42 } };
	const replacement = makeClient({ [file]: saved });
	let acknowledge!: () => void;
	const newWrite = new Promise<void>((resolve) => {
		acknowledge = resolve;
	});
	let attempts = 0;
	replacement.client.fsWriteJson = async (path, body) => {
		attempts++;
		await newWrite;
		replacement.writes.set(path, body);
	};
	store.setConnection(replacement.client, true);
	await settle();
	await store.ensurePartition(store.activePartition);
	store.setAppStateKey(store.activePartition, 'currentEdit', 43);
	store.flushNow();

	failOld(new Error('Old socket closed'));
	await settle();
	store.flushNow();
	assert.equal(attempts, 1, 'the replacement still has one write in flight');

	acknowledge();
	await settle();
	t.mock.timers.tick(1000);
	assert.equal(attempts, 1);
	assert.deepEqual(replacement.writes.get(file), { ...saved, appState: { saved: 42, currentEdit: 43 } });
});

test('a case-variant listing entry cannot establish that a workspace file is absent', async () => {
	const file = '.workspace/acme.tool.workspace.json';
	const { store, writes } = await makeStore({ '.workspace/Acme.Tool.workspace.json': { prefs: { activeView: 'saved-view' }, appState: { document: 42 } } });
	const partition = appPartition('acme.tool');
	store.setPref(partition, 'activeView', 'new-view');
	await store.ensurePartition(partition);
	store.flushNow();

	assert.equal(writes.has(file), false);
	assert.equal(store.prefsFor(partition).activeView, 'new-view');
});

test('replacement clears retained prefs and settings, then hydrates an already attached partition', async () => {
	const partition = appPartition('acme.tool');
	const file = '.workspace/acme.tool.workspace.json';
	const { store } = await makeStore({
		[file]: { prefs: { activeView: 'old' }, appState: {}, settings: { 'acme.tool.flag': true } },
	});
	await store.ensurePartition(partition);
	let retainedPrefs = store.prefsFor(partition);
	let retainedSettings = store.settingsFor(partition);
	const unsubscribe = store.onPrefsChanged((changed) => {
		if (changed === partition) {
			retainedPrefs = store.prefsFor(partition);
			retainedSettings = store.settingsFor(partition);
		}
	});
	let finishRead!: (value: unknown) => void;
	const read = new Promise<unknown>((resolve) => { finishRead = resolve; });
	const replacement = makeClient({}, async (path) => {
		if (path === file) return read;
		throw new Error('ENOENT');
	});
	store.setConnection(replacement.client, true);
	assert.deepEqual(retainedPrefs, {}, 'the old retained prefs must be invalidated synchronously');
	assert.deepEqual(retainedSettings, {}, 'the old retained settings must be invalidated synchronously');
	finishRead({ prefs: { activeView: 'new' }, appState: {}, settings: { 'acme.tool.flag': false } });
	await settle();
	assert.equal(retainedPrefs.activeView, 'new');
	assert.deepEqual(retainedSettings, { 'acme.tool.flag': false });
	assert.equal(replacement.reads.filter((path) => path === file).length, 1);
	assert.equal(replacement.writes.size, 0);
	unsubscribe();
});

test('headless replacement reconnects requested partitions without probing the placeholder', async () => {
	const partition = appPartition('acme.tool');
	const file = '.workspace/acme.tool.workspace.json';
	const original = makeClient({ [file]: { prefs: { activeView: 'old' }, appState: {} } });
	const store = new WorkspaceStore({ defaultAppId: 'vscode', headless: true });
	store.setConnection(original.client, true);
	await store.ensurePartition(partition);
	await settle();
	const replacement = makeClient({ [file]: { prefs: { activeView: 'new' }, appState: {} } });
	store.setConnection(replacement.client, false);
	assert.notEqual(store.prefsFor(partition).activeView, 'old');
	assert.equal(replacement.reads.length, 0);
	store.setConnection(replacement.client, true);
	await settle();
	assert.equal(store.prefsFor(partition).activeView, 'new');
	assert.equal(replacement.reads.filter((path) => path === file).length, 1);
	assert.equal(replacement.reads.some((path) => path.endsWith('/vscode.workspace.json')), false);
	assert.equal(replacement.writes.size, 0);
});
