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
// DEV-TOOL PREFS — a VS Code dev-tool frame and the full app share a partition
// =============================================================================
//
// The full app runs in the browser shell and persists `app:<id>` to the
// engine's `.workspace/` file; a VS Code dev-tool frame mounted by
// DevToolFrameMount mirrors the same partition through the extension host's
// prefs mirror. The engine file is faked as an in-memory disk behind the
// client's fsReadJson/fsWriteJson. The shared app's shell stub serves the
// webview realm's prefs hub over the bus a test installs; it must load before
// anything imports 'shell'.
// =============================================================================

import '../../../shared/scripts/stub-shell.cjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { usePrefs } from 'shell';
import type { DevToolProps, IPrefsApi } from 'shell';
import type { IPrefsBus } from 'shell/src/components/workspace/prefsStore';
import { createOpBus } from 'shell/src/ops/busOps';
import { createRetainedRegistry } from 'shell/src/ops/retained';
import { WorkspaceStore } from 'shell/src/workspace/workspaceStore';
import { toolPrefsStore } from 'shared/tools/core/ToolPrefsProvider';
import { DevToolFrameMount } from '../providers/views/devtool/DevToolFrameMount';
import { startPrefsMirror } from '../providers/toolhost/prefsMirror';

/** Lets every queued promise callback run. */
const tick = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

test('a VS Code dev-tool frame and the full app read what the other wrote', async () => {
	const disk = new Map<string, string>();
	const client = {
		fsReadJson: async (path: string) => {
			const body = disk.get(path);
			if (body === undefined) throw new Error('not found');
			return JSON.parse(body);
		},
		fsWriteJson: async (path: string, body: unknown) => {
			disk.set(path, JSON.stringify(body));
		},
	} as never;
	/** The browser shell with the full app open, loaded from the engine. */
	const fullApp = async (): Promise<WorkspaceStore> => {
		const store = new WorkspaceStore({ defaultAppId: 'sql' });
		store.setConnection(client, true);
		await tick();
		return store;
	};

	const app = await fullApp();
	app.updatePrefs({ 'sql.lastQuery': 'SELECT 1' });
	app.flushNow();
	await tick();

	// The extension host's mirror; the webview realm's bus talks to it.
	const bus = createOpBus();
	const retained = createRetainedRegistry();
	const mirror = startPrefsMirror({ bus, retained, connectionManager: { getClient: () => client, isConnected: () => true, on: () => {}, off: () => {} } });
	(globalThis as { __shellTestPrefsBus?: IPrefsBus }).__shellTestPrefsBus = { subscribe: (topic, cb) => retained.subscribe(topic, cb), emitOp: (op, params) => bus.emitOp(op, params) };

	let prefs: IPrefsApi | null = null;
	const Frame: React.FC<DevToolProps> = () => {
		prefs = usePrefs();
		return React.createElement(React.Fragment, null, String(prefs.getPref('sql.lastQuery')));
	};
	const view = (): string => renderToStaticMarkup(React.createElement(DevToolFrameMount, { appId: 'sql', Frame, channel: {} as DevToolProps['channel'] }));
	assert.equal(view(), '');
	await toolPrefsStore('sql').ready;
	assert.equal(view(), 'SELECT 1');

	(prefs as IPrefsApi | null)?.setPref('sql.lastQuery', 'SELECT 2');
	await tick();
	mirror.store.flushNow();
	await tick();
	assert.equal((await fullApp()).getSnapshot().prefs['sql.lastQuery'], 'SELECT 2');
});
