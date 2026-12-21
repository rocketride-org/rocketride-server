// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The extension host's prefs ops read a partition before they write to it.

import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import { appPartition, createOpBus, createRetainedRegistry } from 'shell/core';
import { startPrefsMirror } from '../providers/toolhost/prefsMirror';

const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

test('a pref or setting written while its partition is being read is merged into the file, not saved over it', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	let release = (): void => {};
	let written: unknown;
	const client = {
		fsReadJson: (path: string) => (path.endsWith('global.json') ? Promise.resolve(null) : new Promise((resolve) => (release = () => resolve({ prefs: { kept: 1 }, appState: { doc: 1 } })))),
		fsWriteJson: async (_path: string, body: unknown) => void (written = body),
	};
	const connectionManager = Object.assign(new EventEmitter(), { getClient: () => client, isConnected: () => true });
	const bus = createOpBus();
	const mirror = startPrefsMirror({ bus, retained: createRetainedRegistry(), connectionManager: connectionManager as never });
	t.after(() => mirror.dispose());
	const partition = appPartition('acme.tool');

	const attach = bus.request('shell.prefs.attach', { partition });
	const writes = [bus.request('shell.setPref', { partition, key: 'x', value: 1 }), bus.request('shell.updateSetting', { partition, key: 'y', value: 2 })];
	await settle();
	release();
	await Promise.all([attach, ...writes]);
	t.mock.timers.tick(1000);

	assert.deepEqual(written, { prefs: { kept: 1, x: 1 }, appState: { doc: 1 }, settings: { y: 2 } });
});
