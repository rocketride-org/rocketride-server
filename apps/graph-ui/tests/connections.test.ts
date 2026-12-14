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
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================
// SAVED CONNECTIONS — the graph file, its reload, and a frame's save
// =============================================================================

import { afterEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { RocketRideClient } from 'rocketride';
import { loadSavedConnections, resetSavedConnections, savedConnectionsStore, upsertSavedConnection } from '../src/connect';
import type { SavedGraphConnection } from '../src/connect';
import { attachGraphDocumentHost, createSidebarToolBridge, sendConnectionSave } from '../src/graphBridge';

type ToolChannel = Parameters<typeof createSidebarToolBridge>[0]['channel'];

const PATH = '.workspace/rocketride.graph.json';
const NEO: SavedGraphConnection = { id: 'g1', name: 'Movies', address: 'acme.movies', pipelineName: 'Movies', nodeId: 'neo4j_1' };
const AGE: SavedGraphConnection = { id: 'g2', name: 'Kb', address: 'acme.kb.chat_1', pipelineName: 'Kb', nodeId: 'graph_1' };

/**
 * A fake owner client over one stored value.
 *
 * @param stored - What the file holds.
 * @returns The client, the paths read and every [path, value] written.
 */
function ownerClient(stored: unknown) {
	const reads: string[] = [];
	const writes: Array<[string, unknown]> = [];
	const client = {
		fsMkdir: async () => undefined,
		fsReadJson: async (path: string) => { reads.push(path); return stored; },
		fsWriteJson: async (path: string, value: unknown) => { writes.push([path, structuredClone(value)]); },
	} as unknown as RocketRideClient;
	return { client, reads, writes };
}

/**
 * One realm's channel as the shell wires it in-shell: state is retained and
 * replayed, payloads are cloned, ops are served by name.
 *
 * @returns The channel.
 */
function loopbackChannel(): ToolChannel {
	const retained = new Map<string, unknown>();
	const subs = new Map<string, Set<(value: unknown) => void>>();
	const served = new Map<string, (params: unknown) => unknown>();
	const add = (key: string, cb: (value: unknown) => void): (() => void) => {
		const set = subs.get(key) ?? new Set();
		subs.set(key, set);
		set.add(cb);
		return () => { set.delete(cb); };
	};
	const emit = (key: string, value: unknown): void => subs.get(key)?.forEach((cb) => cb(structuredClone(value)));
	return {
		publishState: (topic: string, snapshot: unknown) => { retained.set(topic, snapshot); emit(`state:${topic}`, snapshot); },
		onState: (topic: string, cb: (snapshot: unknown) => void) => {
			const off = add(`state:${topic}`, cb);
			if (retained.has(topic)) cb(structuredClone(retained.get(topic)));
			return off;
		},
		sendEvent: (name: string, payload?: unknown) => emit(`event:${name}`, payload),
		onEvent: (name: string, cb: (payload: unknown) => void) => add(`event:${name}`, cb),
		serveOp: (op: string, handler: (params: unknown) => unknown) => {
			served.set(op, handler);
			return () => { served.delete(op); };
		},
		call: async (op: string, params?: unknown) => {
			const handler = served.get(op);
			if (!handler) throw new Error(`no handler for ${op}`);
			return structuredClone(await handler(structuredClone(params)));
		},
	} as unknown as ToolChannel;
}

afterEach(() => resetSavedConnections());

describe('the graph saved connections', () => {
	it('are written to .workspace/rocketride.graph.json and read back after a reload', async () => {
		const first = ownerClient(null);
		await loadSavedConnections(first.client);
		await upsertSavedConnection(NEO);
		assert.deepEqual(first.writes, [[PATH, [NEO]]]);

		// A reload: a fresh owner load over what the file now holds.
		resetSavedConnections();
		const second = ownerClient(first.writes[0]![1]);
		await loadSavedConnections(second.client);
		assert.deepEqual(second.reads, [PATH]);
		assert.deepEqual(savedConnectionsStore.list(), [NEO]);
	});

	it('drop a stored record without an address or node id', async () => {
		const owner = ownerClient([{ id: 'x', name: 'No address', nodeId: 'neo4j_1' }, { id: 'y', name: 'No node', address: 'acme.p' }, NEO]);
		await loadSavedConnections(owner.client);
		assert.deepEqual(savedConnectionsStore.list(), [NEO]);
	});

	it('take a frame\'s editor save through the controller, which writes the file', async () => {
		(globalThis as { document?: unknown }).document = Object.assign(new EventTarget(), { visibilityState: 'visible' });
		const channel = loopbackChannel();
		try {
			const owner = ownerClient([NEO]);
			await loadSavedConnections(owner.client);
			const controller = createSidebarToolBridge({ channel });
			const detachFrame = attachGraphDocumentHost({ channel });
			await sendConnectionSave({ channel }, AGE);
			detachFrame();
			controller.dispose();
			assert.deepEqual(owner.writes, [[PATH, [NEO, AGE]]]);
		} finally {
			delete (globalThis as { document?: unknown }).document;
		}
	});
});
