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
// TOOL MOUNT — a mounted tool's prefs are the full app's partition
// =============================================================================
//
// The realm's prefs bus is served by the shell's real WorkspaceStore, the one
// the full app writes through, the way the browser shell root serves it. A
// builtin mounted with ToolMount reads its storage app's partition from that
// store, and its writes land there.
// =============================================================================

import { it } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { usePrefs } from 'shell';
import type { IPrefsApi, IPrefsBus } from 'shell';
// The test drives the full app's real store; the barrel does not export it, and nothing here is bundled
// eslint-disable-next-line no-restricted-imports
import { prefsTopic, WorkspaceStore } from 'shell/core';
import { registerBuiltinTool } from './registry';
import { ToolMount } from './ToolMount';

/** Lets every queued promise callback run. */
const tick = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

it('a builtin mounted with ToolMount shares its storage app partition with the full app', async () => {
	// The full app (active app: the builtin's storage app) serves the realm's bus.
	const manager = new WorkspaceStore({ defaultAppId: 'rocketride.pipeBuilder' });
	const subs = new Map<string, Set<(snapshot: unknown) => void>>();
	const publish = (partition: string): void => subs.get(prefsTopic(partition))?.forEach((cb) => cb(manager.prefsFor(partition)));
	manager.onPrefsChanged(publish);
	(globalThis as { __shellTestPrefsBus?: IPrefsBus }).__shellTestPrefsBus = {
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

	let toolPrefs: IPrefsApi | null = null;
	const Probe: React.FC = () => {
		toolPrefs = usePrefs();
		return <>{String(toolPrefs.getPref('note') ?? '')}</>;
	};
	registerBuiltinTool({ manifest: { name: 'Stored', storageAppId: 'rocketride.pipeBuilder' }, descriptor: { id: 'probe-stored', name: 'Stored', devToolFrame: Probe } });

	manager.updatePrefs({ note: 'from the app' });
	const view = (): string => renderToStaticMarkup(<ToolMount appId="probe-stored" slot="frame" channel={{} as never} />);
	view();
	await tick();
	assert.match(view(), />from the app</);

	(toolPrefs as IPrefsApi | null)?.setPref('note', 'from the tool');
	await tick();
	assert.equal(manager.getSnapshot().prefs.note, 'from the tool');

	// A store tool (the explorers) reads its own app id's partition.
	await manager.ensurePartition('app:sql');
	manager.setPref('app:sql', 'note', 'from sql');
	const store = (): string => renderToStaticMarkup(<ToolMount appId="sql" slot="frame" channel={{} as never} source={{ status: 'ready', descriptor: { id: 'sql', name: 'SQL', devToolFrame: Probe } }} />);
	store();
	await tick();
	assert.match(store(), />from sql</);
});
