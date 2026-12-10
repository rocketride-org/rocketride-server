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
function makeClient(files: Record<string, unknown>, read?: (path: string) => Promise<unknown>) {
	const reads: string[] = [];
	const writes = new Map<string, unknown>();
	const client = {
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
	store.setConnection(fs.client, true);
	await settle();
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
