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
// TOOL PREFS PROVIDER — a dev-tool mount reads and writes the full app's prefs
// =============================================================================
//
// The manager is the shell's real WorkspaceStore with its active app set to
// the tool, which is exactly what the full app writes through (ShellLayout's
// accessor calls `updatePrefs` and reads the active snapshot). It is served to
// the mount's realm the way `usePrefsHost` serves it: attach publishes the
// partition, `shell.setPref` writes one key, every change republishes.
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { usePrefs } from 'shell';
import type { IPrefsApi } from 'shell';
import { createMirroredPrefsStore, prefsTopic } from 'shell/src/components/workspace/prefsStore';
import type { IPrefsBus } from 'shell/src/components/workspace/prefsStore';
import { WorkspaceStore, appPartition } from 'shell/src/workspace/workspaceStore';
import { ToolPrefsProvider } from './ToolPrefsProvider';

/**
 * A realm bus served by one manager, as the browser shell root serves it.
 *
 * @param manager - The workspace manager (single writer).
 * @returns The bus a realm's mirrored store talks to.
 */
function servedBy(manager: WorkspaceStore): IPrefsBus {
	const subs = new Map<string, Set<(snapshot: unknown) => void>>();
	const publish = (partition: string): void => {
		for (const cb of subs.get(prefsTopic(partition)) ?? []) cb(manager.prefsFor(partition));
	};
	manager.onPrefsChanged(publish);
	return {
		subscribe(topic, cb) {
			if (!subs.has(topic)) subs.set(topic, new Set());
			subs.get(topic)!.add(cb);
			return () => subs.get(topic)?.delete(cb);
		},
		emitOp(op, params) {
			const { partition, key, value } = params as { partition: string; key: string; value: unknown };
			void manager.ensurePartition(partition).then(() => {
				if (op === 'shell.prefs.attach') publish(partition);
				if (op === 'shell.setPref') manager.setPref(partition, key, value);
			});
		},
	};
}

/** Lets every queued promise callback run. */
function tick(): Promise<void> {
	return new Promise((resolve) => setImmediate(resolve));
}

describe('ToolPrefsProvider', () => {
	it('gives a mounted tool the prefs the full app wrote, once the partition has arrived', async () => {
		const manager = new WorkspaceStore({ defaultAppId: 'sql' });
		manager.updatePrefs({ 'sql.lastQuery': 'SELECT 1' });
		const { store } = createMirroredPrefsStore(servedBy(manager), appPartition('sql'));

		const Probe: React.FC = () => <>{String(usePrefs().getPref('sql.lastQuery'))}</>;
		const view = (): string => renderToStaticMarkup(<ToolPrefsProvider store={store}><Probe /></ToolPrefsProvider>);

		// Before the first snapshot the tool is not mounted: a history store
		// hydrating now would read nothing and its next write would erase the bag.
		assert.equal(view(), '');
		await tick();
		assert.equal(view(), 'SELECT 1');
	});

	it('lands a tool write in the full app partition', async () => {
		const manager = new WorkspaceStore({ defaultAppId: 'sql' });
		const { store } = createMirroredPrefsStore(servedBy(manager), appPartition('sql'));

		let prefs: IPrefsApi | null = null;
		const Capture: React.FC = () => {
			prefs = usePrefs();
			return null;
		};
		const view = (): string => renderToStaticMarkup(<ToolPrefsProvider store={store}><Capture /></ToolPrefsProvider>);
		view();
		await tick();
		view();
		assert.ok(prefs, 'the tool rendered under the provider');
		(prefs as IPrefsApi).setPref('sql.historyRecording', { conn: false });
		await tick();

		assert.deepEqual(manager.getSnapshot().prefs['sql.historyRecording'], { conn: false });
	});
});
