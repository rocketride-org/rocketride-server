// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The app as a dev tool: the frame a host opens for a pipeline's node or for
 * a saved connection, and the sidebar beside it, each mounted over a fake
 * channel and a fake client.
 */

import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import React from 'react';
import type { Root } from 'react-dom/client';
import type { DevToolProps } from 'shell';
import { openToolDocKey } from 'shared/tools/pipelines/components/pipeline-actions/openTool';
import { elementsUnder, installFakeDom } from '../../../packages/shell/src/util/testDom';
import type { FakeElement, FakePage } from '../../../packages/shell/src/util/testDom';
import { loadSavedConnections, resetSavedConnections } from '../src/connect';

const load = createRequire(__filename);
// Documents brings in the federation runtime, which must load before a stand-in document is in place.
void (load('shell') as typeof import('shell')).Documents;
const { default: APP } = load('../src/AppDescriptor') as typeof import('../src/AppDescriptor');
const { appManifest } = load('../package.json') as { appManifest: { categories: string[] } };

const DOCS = { id: 'v1', name: 'Docs', address: 'acme.kb', storeNodeId: 'rrvector_1' };
const FAQ = { ...DOCS, id: 'v2', name: 'FAQ', storeNodeId: 'rrvector_2' };
const STATS = { success: true, count: 1235, document_count: 1234, model: 'multi-qa-MiniLM', vector_size: 384 };
/** The address a run answers on: the pipe's, then the source that runs it. */
const RUN = 'acme.kb.chat_1';

/** A channel that keeps the last state per topic, as the hosts' do, and counts what is still attached. */
function fakeChannel() {
	const listeners = new Map<string, Set<(value: unknown) => void>>();
	const states = new Map<string, unknown>();
	const add = (key: string, cb: (value: unknown) => void): (() => void) => {
		const set = listeners.get(key) ?? new Set();
		listeners.set(key, set.add(cb));
		return () => { set.delete(cb); };
	};
	const send = (key: string, value: unknown): void => listeners.get(key)?.forEach((cb) => cb(value));
	let published = 0;
	const channel = {
		publishState: (topic: string, value: unknown) => { published++; states.set(topic, value); send(`state:${topic}`, value); },
		onState: (topic: string, cb: (value: unknown) => void) => {
			if (states.has(topic)) cb(states.get(topic));
			return add(`state:${topic}`, cb);
		},
		sendEvent: (name: string, value?: unknown) => send(`event:${name}`, value),
		onEvent: (name: string, cb: (value: unknown) => void) => add(`event:${name}`, cb),
		serveOp: (op: string, cb: (value: unknown) => void) => add(`op:${op}`, cb),
		call: async () => { throw new Error('no handler'); },
	} as unknown as DevToolProps['channel'];
	return { channel, attached: () => [...listeners.values()].reduce((n, set) => n + set.size, 0), published: () => published };
}

let page: FakePage;
let root: Root;
let fake: ReturnType<typeof fakeChannel>;
let file: unknown;
let writes: number;
let opened: Array<[string, string]>;
let asked: string[];
let calls: Array<{ address: string; nodeId: string; tool: string }>;
let interfaces: () => unknown;

const CLIENT = {
	fsMkdir: async () => undefined,
	fsReadJson: async () => structuredClone(file),
	fsWriteJson: async () => { writes++; },
	interfaces: async (address: string) => { asked.push(address); return interfaces(); },
	tool: async (call: { address: string; nodeId: string; tool: string }) => {
		calls.push(call);
		return call.tool === 'stats' ? STATS : { success: false, error: 'writes through tools are off' };
	},
};
const documents: NonNullable<DevToolProps['documents']> = { open: (key, title) => { opened.push([key, title]); }, close: () => undefined };

const text = (): string => page.document.body.textContent;
const buttons = (): FakeElement[] => elementsUnder(page.document.body).filter((e) => e.tagName === 'BUTTON');
const labels = (): string[] => buttons().map((b) => b.getAttribute('aria-label') ?? b.textContent);
const act = (step: () => void): Promise<void> => React.act(async () => {
	step();
	await new Promise((resolve) => setImmediate(resolve));
});
const press = (label: string): Promise<void> => act(() => {
	const button = buttons()[labels().indexOf(label)];
	assert.ok(button, `a "${label}" button; the page reads: ${text()}`);
	button.click();
});
const setClient = (client: unknown): void => { (globalThis as { __shellTestClient?: unknown }).__shellTestClient = client; };

/** Mounts what the app declares for a slot, in StrictMode, as a host does with its props. */
const mount = (slot: 'devToolFrame' | 'devToolSidebar', props: Partial<DevToolProps> = {}): Promise<void> => act(() => {
	const Tool = APP[slot]!;
	root.render(<React.StrictMode><Tool channel={fake.channel} documents={documents} {...props} /></React.StrictMode>);
});

beforeEach(() => {
	page = installFakeDom();
	Object.assign(page.document, { visibilityState: 'visible' });
	fake = fakeChannel();
	file = [DOCS, FAQ];
	writes = 0;
	opened = [];
	asked = [];
	calls = [];
	// As the server answers: a source under its own address, every other node under the pipe's.
	interfaces = () => ({
		interfaces: {
			[RUN]: { source: [{ nodeId: 'chat_1', name: 'Chat' }] },
			'acme.kb': {
				store: [{ nodeId: 'rrvector_1', name: 'Manuals' }, { nodeId: 'filestore_1', name: 'File Store' }],
				tool: [{ nodeId: 'rrvector_1', name: 'Manuals' }, { nodeId: 'mcp_1', name: 'MCP' }],
			},
		},
	});
	setClient(CLIENT);
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	root = createRoot(page.document.body.appendChild(page.document.createElement('div')) as unknown as HTMLElement);
});

afterEach(async () => {
	await act(() => root.unmount());
	resetSavedConnections();
	assert.equal(writes, 0, 'the dev tool never writes the saved list');
	setClient(undefined);
	page.uninstall();
});

it('the app is listed as a tool and as a dev tool', () => {
	assert.deepEqual(appManifest.categories, ['tools', 'devTool']);
});

describe('opened for a node', () => {
	it('shows the store\'s figures, called at the address the host gave, and touches no saved connection', async () => {
		let read = false;
		setClient({ ...CLIENT, fsReadJson: async () => { read = true; return []; } });
		await mount('devToolFrame', { docKey: openToolDocKey(RUN, 'rrvector_1') });
		assert.match(text(), /Manuals/);
		assert.match(text(), /1,234Documents.*multi-qa-MiniLMEmbedding model.*384Vector size/);
		assert.deepEqual(new Set(calls.map((c) => `${c.address} ${c.nodeId}`)), new Set([`${RUN} rrvector_1`]));
		assert.equal(read, false);
	});

	for (const [what, nodeId] of [['a store that answers no tools', 'filestore_1'], ['a tool that is no store', 'mcp_1'], ['a node the pipe does not have', 'gone_1']] as const) {
		it(`${what} shows one sentence and is not called`, async () => {
			await mount('devToolFrame', { docKey: openToolDocKey(RUN, nodeId) });
			assert.equal(text(), 'This node is not a vector store that answers tool calls, so there is nothing to show.');
			assert.deepEqual(calls, []);
		});
	}

	it('a pipe that could not be read shows the reason, and Try again asks once more', async () => {
		const answer = interfaces;
		interfaces = () => { throw new Error('no such pipeline'); };
		await mount('devToolFrame', { docKey: openToolDocKey(RUN, 'rrvector_1') });
		assert.match(text(), /no such pipeline/);
		assert.deepEqual(calls, []);
		interfaces = answer;
		await press('Try again');
		assert.match(text(), /1,234Documents/);
		assert.doesNotMatch(text(), /no such pipeline/);
	});

	it('another node in the same frame is checked before it is called', async () => {
		await mount('devToolFrame', { docKey: openToolDocKey(RUN, 'rrvector_1') });
		calls = [];
		await mount('devToolFrame', { docKey: openToolDocKey(RUN, 'mcp_1') });
		assert.deepEqual(calls, []);
		assert.doesNotMatch(text(), /1,234/);
	});

	it('waits for a connection', async () => {
		setClient(undefined);
		await mount('devToolFrame', { docKey: openToolDocKey(RUN, 'rrvector_1') });
		assert.equal(text(), 'Not connected to a server.');
		assert.deepEqual(asked, []);
	});
});

describe('opened for a saved connection', () => {
	it('shows its figures from the list the sidebar published, and leaves nothing attached', async () => {
		fake.channel.publishState('connections', [DOCS]);
		await mount('devToolFrame', { docKey: 'v1' });
		assert.match(text(), /Docs.*1,234Documents/);
		assert.ok(fake.attached() > 0);
		await act(() => root.render(null));
		assert.equal(fake.attached(), 0);
	});

	it('says it is waiting until the list arrives, and then that the connection is gone', async () => {
		await mount('devToolFrame', { docKey: 'v9' });
		assert.match(text(), /Loading/);
		await act(() => fake.channel.publishState('connections', [DOCS]));
		assert.match(text(), /not in your list/);
		assert.deepEqual(calls, []);
	});

	it('with no document of its own it points at the sidebar', async () => {
		await mount('devToolFrame');
		assert.match(text(), /Open a connection from the sidebar/);
		assert.equal(fake.attached(), 0);
	});
});

describe('the sidebar', () => {
	it('lists the saved connections, opens one in its own document, and offers no change to the list', async () => {
		await mount('devToolSidebar', { activeDocKey: 'v2' });
		assert.deepEqual(labels(), ['Docs', 'FAQ']);
		assert.equal(buttons().find((b) => b.getAttribute('aria-current') !== null)!.textContent, 'FAQ');
		assert.deepEqual(opened, []);
		await press('Docs');
		assert.deepEqual(opened, [['v1', 'Docs']]);
		assert.match(text(), /in the Vector Explorer app/);
	});

	it('publishes the list while it is mounted, also after StrictMode mounted it twice, and stops with it', async () => {
		await mount('devToolSidebar');
		assert.ok(fake.published() > 0);
		// The two events of the shared bridge; nothing was left by the first mount.
		assert.equal(fake.attached(), 2);
		await act(() => root.render(null));
		assert.equal(fake.attached(), 0);
		const before = fake.published();
		await act(() => { void loadSavedConnections(CLIENT as unknown as Parameters<typeof loadSavedConnections>[0]); });
		assert.equal(fake.published(), before);
	});
});
