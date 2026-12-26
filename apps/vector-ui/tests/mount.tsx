// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * One connection's document, mounted on the shell's stand-in document over a
 * client whose tool calls the test answers.
 */

import { afterEach, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import React from 'react';
import type { Root } from 'react-dom/client';
import { ConnectionManager } from 'shell';
import { elementsUnder, installFakeDom, propsOf } from '../../../packages/shell/src/util/testDom';
import type { FakeElement, FakePage } from '../../../packages/shell/src/util/testDom';
import ConnectionView from '../src/components/ConnectionView';

const load = createRequire(__filename);
// The record panel brings in the federation runtime, which must load before a stand-in document is in place.
void (load('shell') as typeof import('shell')).DetailPanel;

export const DOCS = { id: 'v1', name: 'Docs', address: 'acme.kb', storeNodeId: 'rrvector_1' };
export const STATS = { success: true, count: 6, document_count: 5, model: 'm', vector_size: 384 };

/** A source of the pipeline as the server describes it: a dropper that feeds the store unless a test says otherwise. */
export const source = (nodeId: string, more: Record<string, unknown> = {}): Record<string, unknown> => ({
	nodeId, name: nodeId, title: 'Dropper', kind: 'request', entry: 'data', lanes: ['tags'], stores: [{ nodeId: DOCS.storeNodeId, lanes: ['documents'] }], ...more,
});

/** What `interfaces()` says of a pipeline with these sources. */
export const described = (...sources: Array<Record<string, unknown>>): unknown => ({ interfaces: {}, sources: Object.fromEntries(sources.map((one) => [`acme.kb.${String(one.nodeId)}`, one])) });

/** A file on its way: where it was sent, and what the test makes of its steps. */
export interface SentFile { address: string; name: string; steps: string[] }

export interface ToolCall { address: string; nodeId: string; tool: string; input: Record<string, unknown> }

/** One answer of `objdir`: the paths of its offset and limit, each with an id. */
function listPaths({ input }: ToolCall): unknown {
	const { offset, limit } = input as { offset: number; limit: number };
	return { success: true, paths: Object.fromEntries(world.paths.slice(offset, offset + limit).map((path) => [path, `id of ${path}`])) };
}

/** How the server answers for a tool the node does not offer, as with "Allow writes through tools" off. */
function refuseWrites({ tool, nodeId }: ToolCall): never {
	throw new Error(`No handler found for tool "${tool}" on node "${nodeId}"`);
}

/** What a test reads and sets; each test starts afresh. */
export const world = {
	page: undefined as unknown as FakePage,
	/** Every tool call, in order. */
	calls: [] as ToolCall[],
	/** The paths `objdir` answers. */
	paths: [] as string[],
	/** Answers `objdir`, as the tool does over `paths`. */
	objdir: listPaths as (call: ToolCall) => unknown,
	/** Answers `soft_delete` and `restore`; a node that takes no writes unless a test says otherwise. */
	write: refuseWrites as (call: ToolCall) => unknown,
	/** Answers `purge`; a node that offers no such tool unless a test says otherwise. */
	purge: refuseWrites as (call: ToolCall) => unknown,
	/** Answers every other tool call. */
	answer: (_call: ToolCall): unknown => undefined,
	/** Answers `stats`. */
	stats: (): unknown => STATS,
	/** Answers `interfaces()`; a server that says nothing of sources unless a test says otherwise. */
	interfaces: (_address: string): unknown => ({ interfaces: {} }),
	/** The files sent, in order. */
	sent: [] as SentFile[],
	/** Answers a step of a file: `open`, `write`, `cancel` or `close`, whose answer is the result. */
	step: (_file: SentFile, _step: string): unknown => undefined,
};
let root: Root;

const CLIENT = {
	tool: async (call: ToolCall) => {
		world.calls.push(call);
		if (call.tool === 'stats') return world.stats();
		if (call.tool === 'objdir') return world.objdir(call);
		if (call.tool === 'soft_delete' || call.tool === 'restore') return world.write(call);
		if (call.tool === 'purge') return world.purge(call);
		return world.answer(call);
	},
	interfaces: async (address: string) => world.interfaces(address),
	pipe: async (address: string, { name }: { name: string }) => {
		const file: SentFile = { address, name, steps: [] };
		world.sent.push(file);
		const step = async (name: string): Promise<unknown> => {
			file.steps.push(name);
			return world.step(file, name);
		};
		const pipe = {
			isOpened: false,
			open: async () => { await step('open'); pipe.isOpened = true; },
			write: () => step('write'),
			cancel: () => step('cancel'),
			close: async () => {
				try {
					return await step('close');
				} finally {
					pipe.isOpened = false;
				}
			},
		};
		return pipe;
	},
};

export const elements = (): FakeElement[] => elementsUnder(world.page.document.body);
export const text = (): string => world.page.document.body.textContent;
export const role = (name: string): FakeElement[] => elements().filter((e) => e.getAttribute('role') === name);
/** The cells of a row that hold a value, not the one with its box. */
export const cellsOf = (row: FakeElement): FakeElement[] => elementsUnder(row).filter((e) => e.getAttribute('role') === 'gridcell' && !elementsUnder(e).some((inner) => inner.tagName === 'INPUT'));
/** The values of each row. */
export const rows = (): string[][] => role('row').map((row) => cellsOf(row).map((cell) => cell.textContent));
/** The calls of one tool. */
export const callsOf = (tool: string): ToolCall[] => world.calls.filter((c) => c.tool === tool);
/** The buttons with this name; one that says why it is disabled carries the reason as hidden text after it. */
export const buttons = (label: string): FakeElement[] => elements().filter((e) => e.tagName === 'BUTTON' && (e.getAttribute('aria-label') ?? e.firstChild?.textContent) === label);
/** Why a button is disabled; empty when it can be used. */
export const reason = (button: FakeElement): string => (button.getAttribute('aria-disabled') === 'true' ? (button.lastChild?.textContent ?? '') : '');

/** Runs one step and lets the calls it starts settle. */
export const act = (step: () => unknown): Promise<void> => React.act(async () => {
	step();
	await new Promise((resolve) => setImmediate(resolve));
});

/** Presses the last button with this name, which is the innermost page's. */
export const press = (label: string): Promise<void> => {
	const button = buttons(label).at(-1);
	assert.ok(button, `a "${label}" button; the page reads: ${text()}`);
	assert.equal(reason(button), '', `the "${label}" button is enabled`);
	return act(() => { button.focus(); button.click(); });
};

/** Clicks an element. */
export const click = (element: FakeElement): Promise<void> => act(() => element.click());

/** Types into a field, replacing what it held. */
export const type = (field: FakeElement, value: string): Promise<void> => act(() => { propsOf(field).onChange!({ target: { value } }); });

/** The nth row of the grid opened last. */
export const row = (nth: number): FakeElement => elementsUnder(role('grid').at(-1)!).filter((e) => e.getAttribute('role') === 'row')[nth]!;

/** The tick box of the nth row. */
export const box = (nth: number): FakeElement & { checked?: boolean } => elementsUnder(row(nth)).find((e) => e.tagName === 'INPUT')!;

/** Ticks or unticks the nth row's box, as the mouse does. */
export const tick = (nth: number): Promise<void> => act(() => {
	const it = box(nth);
	it.checked = !it.checked;
	it.dispatchEvent({ type: 'change' });
});

/** Presses Space on the nth row, which goes up to what surrounds the grid; says whether the page would still scroll. */
export async function space(nth: number, target = row(nth)): Promise<boolean> {
	let scrolls = true;
	let above = role('grid').at(-1)!.parentNode as FakeElement;
	while (!propsOf(above).onKeyDown) above = above.parentNode as FakeElement;
	await act(() => { propsOf(above).onKeyDown!({ key: ' ', target, preventDefault: () => { scrolls = false; } }); });
	return scrolls;
}

/** Presses a key on an element. */
export const key = (element: FakeElement, name: string): Promise<void> => act(() => { propsOf(element).onKeyDown!({ key: name }); });

export const show = (conn: typeof DOCS, shown = true): Promise<void> => act(() => root.render(<ConnectionView conn={conn} shown={shown} />));

/** Takes the document away; the next `show` mounts it afresh. */
export const unmount = (): Promise<void> => act(() => root.render(null));

/** Opens a connection on its Documents page. */
export async function openDocuments(conn = DOCS): Promise<void> {
	await show(conn);
	await press('Documents');
}

/** Holds the answers of a tool until the test gives them, by the order asked. */
export function hold(tool: string): Array<{ land: (value: unknown) => void; fail: (reason: string) => void }> {
	const held: Array<{ land: (value: unknown) => void; fail: (reason: string) => void }> = [];
	const before = world.answer;
	world.answer = (call) => call.tool !== tool ? before(call) : new Promise((resolve, reject) => {
		held.push({ land: resolve, fail: (why) => reject(new Error(why)) });
	});
	return held;
}

/** Puts a client in place, or takes it away. */
export const connect = (client: unknown = CLIENT): void => { (globalThis as { __shellTestClient?: unknown }).__shellTestClient = client; };

/** What the shell stand-in reads of the session. */
const session = globalThis as { __shellTestAuthUser?: unknown };

/** Says who is signed in, for what mounts next. */
export const signIn = (user: unknown): void => { session.__shellTestAuthUser = user; };

/** Sends one of the shell's events, as its connection manager does. */
export const shellEvent = (event: string, payload: unknown): Promise<void> => act(() => (ConnectionManager.getInstance() as unknown as { emit: (event: string, payload: unknown) => void }).emit(event, payload));

/** Mounts afresh around every test of the file that calls it. */
export function mountEach(): void {
	beforeEach(() => {
		world.page = installFakeDom();
		// The record panel starts its slide with the window's own timer.
		Object.assign(world.page.window, { setTimeout });
		world.calls = [];
		world.paths = [];
		world.objdir = listPaths;
		world.write = refuseWrites;
		world.purge = refuseWrites;
		world.stats = () => STATS;
		world.interfaces = () => ({ interfaces: {} });
		world.sent = [];
		world.step = (file, step) => (step === 'close' ? { objectId: `id of ${file.name}` } : undefined);
		connect();
		const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
		root = createRoot(world.page.document.body.appendChild(world.page.document.createElement('div')) as unknown as HTMLElement);
	});
	afterEach(async () => {
		await act(() => root.unmount());
		delete (globalThis as { __shellTestClient?: unknown }).__shellTestClient;
		delete session.__shellTestAuthUser;
		world.page.uninstall();
	});
}
