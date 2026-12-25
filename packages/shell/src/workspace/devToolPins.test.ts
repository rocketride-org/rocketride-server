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
// DEV TOOL PINS — the module list's reader, writer and edits
// =============================================================================
//
// The default list and when it is saved, the list made whole (Files at the
// top, Modules at the bottom), and the edits every chrome makes: install,
// remove, move, and the one-time offer of a setting-controlled built-in.
// =============================================================================

// The shell tsconfig deliberately keeps the browser surface node-free
// ("types": []); this co-located node:test suite opts back in explicitly.
/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import { addModule, containerIdOf, DEFAULT_MODULE_LIST, DEV_TOOL_PINS_KEY, FILES_MODULE, MODULES_MODULE, moveModule, offerModule, readModuleList, removeModule, saveModuleList, storeToolIds, writeModuleList } from './devToolPins';
import type { ModuleListStore } from './devToolPins';

/** The Playground's app id, as the manifest lists it. */
const PLAYGROUND = 'rocketride.playground';

/** The SQL tool's app id. */
const SQL = 'rocketride.sql';

/** Source Control's list entry. */
const SCM = 'builtin.scm';

/** The record of Source Control's offer. */
const SCM_OFFERED = 'sourceControlOffered';

/** A prefs bag that reads empty until `load` hands it the workspace file's values, as a mirrored store does. */
function fakeStore(): { store: ModuleListStore; load: (file: Record<string, unknown>) => void; writes: number } {
	let values: Record<string, unknown> = {};
	let resolveReady!: () => void;
	const ready = new Promise<void>((resolve) => (resolveReady = resolve));
	const fake = {
		writes: 0,
		store: {
			ready,
			snapshot: () => values,
			set: (key: string, value: unknown) => {
				values = { ...values, [key]: value };
				fake.writes += 1;
			},
		},
		load: (file: Record<string, unknown>) => {
			values = { ...file };
			resolveReady();
		},
	};
	return fake;
}

/** The stored list in a fake store. */
function stored(store: ModuleListStore): unknown {
	return store.snapshot()[DEV_TOOL_PINS_KEY];
}

// ── 3. The default list ─────────────────────────────────────────────────────

test('the default is Files, Agent, Apps, Pipelines, Nodes, Modules, and no Playground', () => {
	assert.deepEqual(DEFAULT_MODULE_LIST, ['builtin.explorer', 'builtin.agent', 'builtin.apps', 'builtin.pipelines', 'builtin.nodes', 'builtin.toolStore']);
	assert.deepEqual(DEFAULT_MODULE_LIST.map(containerIdOf), ['explorer', 'agent', 'apps', 'pipelines', 'nodes', 'toolStore']);
	assert.ok(!DEFAULT_MODULE_LIST.includes(PLAYGROUND));
	assert.deepEqual(storeToolIds(DEFAULT_MODULE_LIST), [], 'the default loads no catalog module');
});

test('an empty or absent list reads as the default', () => {
	assert.deepEqual(readModuleList(undefined), DEFAULT_MODULE_LIST);
	assert.deepEqual(readModuleList({}), DEFAULT_MODULE_LIST);
	assert.deepEqual(readModuleList({ [DEV_TOOL_PINS_KEY]: [] }), DEFAULT_MODULE_LIST);
	assert.deepEqual(readModuleList({ [DEV_TOOL_PINS_KEY]: 'not a list' }), DEFAULT_MODULE_LIST);
	// A fresh list each read: changing one changes nothing shared
	readModuleList({}).push(SQL);
	assert.deepEqual(readModuleList({}), DEFAULT_MODULE_LIST);
});

test('the default is saved, and only once the workspace file has loaded', async () => {
	const fake = fakeStore();
	const saved = saveModuleList(fake.store);
	await Promise.resolve();
	assert.equal(fake.writes, 0, 'nothing is written while the bag reads empty');
	fake.load({});
	await saved;
	assert.deepEqual(stored(fake.store), DEFAULT_MODULE_LIST);
});

test('a save before the load keeps the real list the file holds', async () => {
	const fake = fakeStore();
	const saved = saveModuleList(fake.store);
	const real = [FILES_MODULE, 'builtin.pipelines', SQL, MODULES_MODULE];
	fake.load({ [DEV_TOOL_PINS_KEY]: real });
	await saved;
	assert.deepEqual(stored(fake.store), real);
	assert.equal(fake.writes, 0, 'a whole stored list is not written again');
});

test('Modules cannot be removed, so a saved list is never empty again', async () => {
	assert.equal(removeModule(MODULES_MODULE)(DEFAULT_MODULE_LIST), null);
	const fake = fakeStore();
	fake.load({});
	// An edit that drops everything still saves Files and Modules
	await writeModuleList(fake.store, () => []);
	assert.deepEqual(stored(fake.store), [FILES_MODULE, MODULES_MODULE]);
	assert.deepEqual(readModuleList(fake.store.snapshot()), [FILES_MODULE, MODULES_MODULE]);
});

// ── 4. Listed and shown ─────────────────────────────────────────────────────

test('a stored list that lacks Files gets it at the top', () => {
	assert.deepEqual(readModuleList({ [DEV_TOOL_PINS_KEY]: ['builtin.apps', MODULES_MODULE] }), [FILES_MODULE, 'builtin.apps', MODULES_MODULE]);
});

test('a stored list that lacks Modules gets it at the bottom', () => {
	assert.deepEqual(readModuleList({ [DEV_TOOL_PINS_KEY]: [FILES_MODULE, 'builtin.apps', SQL] }), [FILES_MODULE, 'builtin.apps', SQL, MODULES_MODULE]);
	// Lacking both: one at each end
	assert.deepEqual(readModuleList({ [DEV_TOOL_PINS_KEY]: ['builtin.nodes'] }), [FILES_MODULE, 'builtin.nodes', MODULES_MODULE]);
});

test('a stored list is otherwise read as it is: its order, its entries, nothing from the catalog', () => {
	const arranged = ['builtin.pipelines', MODULES_MODULE, SQL, FILES_MODULE, PLAYGROUND];
	assert.deepEqual(readModuleList({ [DEV_TOOL_PINS_KEY]: arranged }), arranged);
	// Each entry once, in its first place
	assert.deepEqual(readModuleList({ [DEV_TOOL_PINS_KEY]: [FILES_MODULE, SQL, MODULES_MODULE, SQL] }), [FILES_MODULE, SQL, MODULES_MODULE]);
});

test('a catalog module enters the list when it is installed, at the end', async () => {
	assert.deepEqual(addModule(SQL)(DEFAULT_MODULE_LIST), [...DEFAULT_MODULE_LIST, SQL]);
	assert.equal(addModule(SQL)([...DEFAULT_MODULE_LIST, SQL]), null, 'installed already: no change');
	const fake = fakeStore();
	fake.load({});
	await writeModuleList(fake.store, addModule(SQL));
	assert.deepEqual(stored(fake.store), [...DEFAULT_MODULE_LIST, SQL]);
});

test('an install made before the load lands in the stored list, not in the default', async () => {
	const fake = fakeStore();
	const installed = writeModuleList(fake.store, addModule(SQL));
	fake.load({ [DEV_TOOL_PINS_KEY]: [FILES_MODULE, 'builtin.apps', MODULES_MODULE] });
	await installed;
	assert.deepEqual(stored(fake.store), [FILES_MODULE, 'builtin.apps', MODULES_MODULE, SQL]);
});

test('removing a module takes it out of the list; a module the list lacks changes nothing', () => {
	assert.deepEqual(removeModule('builtin.agent')(DEFAULT_MODULE_LIST), DEFAULT_MODULE_LIST.filter((id) => id !== 'builtin.agent'));
	assert.equal(removeModule(SQL)(DEFAULT_MODULE_LIST), null);
});

test('a move puts one module beside another; every other entry, a hidden one included, keeps its place', () => {
	const list = [FILES_MODULE, SCM, 'builtin.agent', 'builtin.apps', MODULES_MODULE];
	// Source Control is hidden while the drag happens: the chrome moves Apps above the Agent
	assert.deepEqual(moveModule('builtin.apps', 'builtin.agent', false)(list), [FILES_MODULE, SCM, 'builtin.apps', 'builtin.agent', MODULES_MODULE]);
	assert.deepEqual(moveModule(FILES_MODULE, MODULES_MODULE, true)(list), [SCM, 'builtin.agent', 'builtin.apps', MODULES_MODULE, FILES_MODULE]);
	assert.equal(moveModule('builtin.apps', 'builtin.apps', true)(list), null);
	assert.equal(moveModule(SQL, 'builtin.apps', true)(list), null, 'a module the list lacks is not moved into it');
});

test('a setting-controlled built-in is added at the end the first time its setting shows it', async () => {
	const fake = fakeStore();
	fake.load({ [DEV_TOOL_PINS_KEY]: [...DEFAULT_MODULE_LIST, SQL] });
	await offerModule(fake.store, SCM, SCM_OFFERED);
	assert.deepEqual(stored(fake.store), [...DEFAULT_MODULE_LIST, SQL, SCM]);
	assert.equal(fake.store.snapshot()[SCM_OFFERED], true);
});

test('a setting-controlled built-in the person removed is not added again', async () => {
	const fake = fakeStore();
	fake.load({});
	await offerModule(fake.store, SCM, SCM_OFFERED);
	await writeModuleList(fake.store, removeModule(SCM));
	assert.ok(!readModuleList(fake.store.snapshot()).includes(SCM));
	// The setting shows it again (the workspace goes back to manual commit)
	await offerModule(fake.store, SCM, SCM_OFFERED);
	assert.ok(!readModuleList(fake.store.snapshot()).includes(SCM));
});

test('a setting-controlled built-in already in the list keeps its place when offered', async () => {
	const fake = fakeStore();
	const list = [FILES_MODULE, SCM, 'builtin.agent', MODULES_MODULE];
	fake.load({ [DEV_TOOL_PINS_KEY]: list });
	await offerModule(fake.store, SCM, SCM_OFFERED);
	assert.deepEqual(stored(fake.store), list);
	assert.equal(fake.store.snapshot()[SCM_OFFERED], true);
});

test('an offer made before the load waits for it', async () => {
	const fake = fakeStore();
	const offered = offerModule(fake.store, SCM, SCM_OFFERED);
	await Promise.resolve();
	assert.equal(fake.writes, 0);
	// The file records an earlier offer, and the person removed the module since
	fake.load({ [DEV_TOOL_PINS_KEY]: [...DEFAULT_MODULE_LIST], [SCM_OFFERED]: true });
	await offered;
	assert.equal(fake.writes, 0);
});
