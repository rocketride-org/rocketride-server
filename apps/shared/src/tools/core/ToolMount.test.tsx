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
// tool mounted with ToolMount reads the partition that store holds for the
// tool's storage app, and its writes land there.
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { usePrefs } from 'shell';
import type { AppDescriptor, IPrefsApi } from 'shell';
import { prefsTopic } from 'shell/src/components/workspace/prefsStore';
import type { IPrefsBus } from 'shell/src/components/workspace/prefsStore';
import { WorkspaceStore } from 'shell/src/workspace/workspaceStore';
import { registerBuiltinTool } from './registry';
import { ToolMount } from './ToolMount';

/** The full app's store; the realm's prefs bus is served by it. */
const manager = new WorkspaceStore({ defaultAppId: 'acme.sql' });

const subs = new Map<string, Set<(snapshot: unknown) => void>>();
const publish = (partition: string): void => {
	for (const cb of subs.get(prefsTopic(partition)) ?? []) cb(manager.prefsFor(partition));
};
manager.onPrefsChanged(publish);
const bus: IPrefsBus = {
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
(globalThis as { __shellTestPrefsBus?: IPrefsBus }).__shellTestPrefsBus = bus;

/** What the mounted tool last got from usePrefs. */
let toolPrefs: IPrefsApi | null = null;

/** A frame that shows the `note` pref. */
const Probe: React.FC = () => {
	toolPrefs = usePrefs();
	return <>{String(toolPrefs.getPref('note') ?? '')}</>;
};

registerBuiltinTool({ manifest: { name: 'Stored', storageAppId: 'rocketride.pipeBuilder' }, descriptor: { id: 'probe-stored', name: 'Stored', devToolFrame: Probe } });
registerBuiltinTool({ manifest: { name: 'Own' }, descriptor: { id: 'probe-own', name: 'Own', devToolFrame: Probe } });

/** Lets every queued promise callback run. */
function tick(): Promise<void> {
	return new Promise((resolve) => setImmediate(resolve));
}

/**
 * Mounts one tool's frame and renders it once its partition has arrived.
 *
 * @param appId - The tool id.
 * @param descriptor - A store tool's resolved descriptor.
 * @returns The rendered markup.
 */
async function mounted(appId: string, descriptor?: AppDescriptor): Promise<string> {
	const view = (): string => renderToStaticMarkup(<ToolMount appId={appId} slot="frame" channel={{} as never} {...(descriptor ? { source: { status: 'ready', descriptor } } : {})} />);
	view();
	await tick();
	return view();
}

describe('ToolMount prefs', () => {
	it('gives a store tool its own app partition, and lands its writes there', async () => {
		manager.updatePrefs({ note: 'from the app' });
		const html = await mounted('acme.sql', { id: 'acme.sql', name: 'SQL', devToolFrame: Probe } as never);
		assert.match(html, /from the app/);

		(toolPrefs as IPrefsApi).setPref('note', 'from the frame');
		await tick();
		assert.equal(manager.getSnapshot().prefs.note, 'from the frame');
	});

	it('gives a builtin its storage app partition, or its own manifest id without one', async () => {
		manager.setPref('app:rocketride.pipeBuilder', 'note', 'builder bag');
		manager.setPref('app:builtin.probe-own', 'note', 'own bag');
		assert.match(await mounted('probe-stored'), /builder bag/);
		assert.match(await mounted('probe-own'), /own bag/);
	});
});
