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
// DEV-TOOL FRAME MOUNT — what DevToolWebview gives a mounted frame's usePrefs
// =============================================================================
//
// The webview realm's bus is faked as the extension host's prefs mirror for
// one partition: it publishes the partition's prefs and records the writes.
// The shell's root module cannot load under node (it imports CSS), so the
// shared app's shell stub stands in for it, serving the prefs plumbing from
// the shell's own sources. It must load before anything imports 'shell'.
// =============================================================================

import '../../../shared/scripts/stub-shell.cjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { usePrefs } from 'shell';
import type { DevToolProps, IPrefsApi } from 'shell';
import { prefsTopic } from 'shell/src/components/workspace/prefsStore';
import type { IPrefsBus } from 'shell/src/components/workspace/prefsStore';
import { appPartition } from 'shell/src/workspace/workspaceStore';
import { toolPrefsStore } from 'shared/tools/core/ToolPrefsProvider';
import { DevToolFrameMount } from '../providers/views/devtool/DevToolFrameMount';

test('a mounted dev-tool frame reads and writes its app partition', async () => {
	const writes: unknown[] = [];
	const host: IPrefsBus = {
		subscribe(topic, cb) {
			if (topic === prefsTopic(appPartition('sql'))) queueMicrotask(() => cb({ 'sql.lastQuery': 'SELECT 1' }));
			return () => {};
		},
		emitOp(op, params) {
			if (op === 'shell.setPref') writes.push(params);
		},
	};
	(globalThis as { __shellTestPrefsBus?: IPrefsBus }).__shellTestPrefsBus = host;

	let prefs: IPrefsApi | null = null;
	const Frame: React.FC<DevToolProps> = () => {
		prefs = usePrefs();
		return React.createElement(React.Fragment, null, String(prefs.getPref('sql.lastQuery')));
	};
	const view = (): string => renderToStaticMarkup(
		React.createElement(DevToolFrameMount, { appId: 'sql', Frame, channel: {} as DevToolProps['channel'] }),
	);

	view();
	await toolPrefsStore('sql').ready;
	assert.equal(view(), 'SELECT 1');

	(prefs as IPrefsApi | null)?.setPref('sql.history', { conn: [] });
	assert.deepEqual(writes, [{ partition: 'app:sql', key: 'sql.history', value: { conn: [] } }]);
});
