// MIT License
//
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

// The builder session cases whose verdict rides on real time: each waits for a build on the real clock,
// at most 2 s (settled({ limitMs: 2_000 })), and then asserts what the build did. They run under
// rocket-ui:test-full; the rest of the user view cases are in userView.test.ts.

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ConnectionManager, type RocketRideClient } from 'shell';
import type { WatchStatus } from 'shared/tools/appdev';
import type { BootApproval } from 'shared/modules/agent/host';
import { AGENT_ORIGIN } from 'shared/modules/agent/toolkits/filesystem';
import { createDocs, destroyDocs } from '../docs';
import type { AtaEngine } from '../surfaces/preview/session/ata';
import { builderSession, HELD_MESSAGE, holdAgentOpenedBuilder, WebDevSession } from '../surfaces/preview/session/devSession';
import { createWorkspace, storePathToVirtual, toScopedStorePath, type Workspace } from '../surfaces/workspace/vfs/workspace';
import { createRocketAgentHost } from './agentHost';

const CHAT = 'tool:agent/c1';
/** Daybook's builder as show_view opens it: by the slug of its manifest id and its FOLDER. */
const BUILDER = 'tool:apps/daybook/daybook-ui';
const DAYBOOK = { kind: 'app', app: { id: 'local.daybook', folder: 'daybook-ui', name: 'Daybook' } } as const;

/** A stand-in preview realm: the dev hooks a build needs, recording each app id registered into it. */
function fakePreview(): { win: Window; linked: string[] } {
	const linked: string[] = [];
	const win = { closed: false, document: {}, __rrShellDev: { version: 2, getShareScope: () => ({}), registerLocalApp: (id: string) => void linked.push(id), invalidateApp: () => undefined } } as unknown as Window;
	return { win, linked };
}

/** A session's private parts the build reaches, standing in for Monaco and the preview shell, which node has not. */
type SessionInner = { monaco: unknown; previewWindow: Window | null; queueBuild(): Promise<void> };

test("a builder restored from a by-folder key with no hold in memory (a page reload, a team switch and back) starts held: it builds nothing and says so until a live turn's approval reaches it, and the user's Reload preview makes it theirs", async (t) => {
	const client = {
		fsListDir: async () => ({ entries: [] }),
		fsReadJson: async (path: string) => {
			throw new Error(`File not found: ${path}`);
		},
		getAccountInfo: () => null,
	} as unknown as RocketRideClient;
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'restored' } });
	const NO_DESCRIPTOR = /has no src\/AppDescriptor\.ts/;
	const mount = (): { session: WebDevSession; inner: SessionInner; statuses: WatchStatus[]; linked: string[] } => {
		const session = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', { byFolder: true });
		const statuses: WatchStatus[] = [];
		session.subscribeWatch((status) => void statuses.push(status));
		const inner = session as unknown as SessionInner;
		const preview = fakePreview();
		inner.monaco = {};
		inner.previewWindow = preview.win;
		return { session, inner, statuses, linked: preview.linked };
	};

	// step: restored with no record: held, and its first build reads nothing and says why
	const restored = mount();
	assert.deepEqual([restored.session.agentOpened, restored.session.adoptsExternalChanges], [true, false]);
	await restored.inner.queueBuild();
	assert.deepEqual(restored.statuses[restored.statuses.length - 1], { state: 'held', reason: HELD_MESSAGE });
	assert.equal(HELD_MESSAGE, "Rocket's changes are waiting for your approval.");
	assert.equal(restored.session.awaitingApproval, true, 'the preview area offers Reload preview');
	assert.deepEqual(restored.linked, [], 'nothing was linked');

	// step: a live turn's show_view holds the folder again: the next build asks its approval, then reads the files
	const asked: string[] = [];
	const release = holdAgentOpenedBuilder(ws.view, 'daybook-ui', async (): Promise<BootApproval> => {
		asked.push('show_view');
		return 'asked';
	});
	await restored.inner.queueBuild();
	assert.deepEqual(asked, ['show_view']);
	assert.match(JSON.stringify(restored.statuses[restored.statuses.length - 1]), NO_DESCRIPTOR, 'approved, the build read the files');
	assert.equal(restored.session.awaitingApproval, false);
	release();

	// step: another restored session, and a live turn's catch-up (check_app): it asks, then the build asks the same approval again and reads
	const checked = mount();
	await checked.inner.queueBuild();
	assert.equal(checked.session.awaitingApproval, true);
	await checked.session.catchUp({ force: true, confirm: async (): Promise<BootApproval> => {
		asked.push('check_app');
		return 'asked';
	} });
	await checked.session.settled({ limitMs: 2_000 });
	assert.deepEqual(asked, ['show_view', 'check_app', 'check_app']);
	assert.match(JSON.stringify(checked.statuses[checked.statuses.length - 1]), NO_DESCRIPTOR);

	// step: the user's Reload preview is their own approval: the builder is theirs, and builds with nothing asked
	const users = mount();
	await users.inner.queueBuild();
	assert.equal(users.session.awaitingApproval, true);
	users.session.approveByUser();
	assert.deepEqual([users.session.agentOpened, users.session.adoptsExternalChanges, users.session.awaitingApproval], [false, true, false]);
	await users.inner.queueBuild();
	assert.match(JSON.stringify(users.statuses[users.statuses.length - 1]), NO_DESCRIPTOR);
	assert.deepEqual(asked, ['show_view', 'check_app', 'check_app'], 'nothing more was asked');
	for (const { session } of [restored, checked, users]) session.dispose();
});

/** An in-memory store behind the file calls a workspace makes; a missing file fails as the server's does. */
function storeClient(): RocketRideClient {
	const files = new Map<string, string>();
	const client = {
		getAccountInfo: () => null,
		fsListDir: async () => ({ entries: [] }),
		fsReadString: async (path: string) => {
			const text = files.get(path);
			if (text === undefined) throw new Error(`File not found: ${path}`);
			return text;
		},
		// step: the staging manifest, missing as the server says it (a load proves absence, never infers it)
		fsReadJson: async (path: string) => {
			const text = files.get(path);
			if (text === undefined) throw new Error(`File not found: ${path}`);
			return JSON.parse(text);
		},
		fsWriteJson: async (path: string, value: unknown) => void files.set(path, JSON.stringify(value)),
		fsReadMany: async (paths: string[]) => paths.map((path) => (files.has(path) ? { ok: true, data: new TextEncoder().encode(files.get(path)) } : { ok: false })),
		fsWriteString: async (path: string, text: string) => void files.set(path, text),
		fsStat: async (path: string) => (files.has(path) ? { type: 'file' } : null),
		fsDelete: async (path: string) => void files.delete(path),
	};
	return client as unknown as RocketRideClient;
}

/** A session's private parts a change and a build reach, standing in for the notification bus, Monaco and the preview shell. */
type ChangeInner = SessionInner & { onFsChange(uri: string, origin: string): void; readSources(): Promise<Map<string, unknown>> };

/** The store path the bus announces for a file of apps/daybook-ui in the active workspace. */
function daybookStorePath(path: string): string {
	const uri = toScopedStorePath(`.projects/.appdev/daybook-ui/${path}`);
	assert.equal(storePathToVirtual(uri), `apps/daybook-ui/${path}`);
	return uri;
}

test("D8: a builder the user opened adopts the user's own change live, holds a change the agent wrote with HELD_MESSAGE over the preview (and every change after it), and the user's Reload preview lets it in", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'd8' } });
	const NO_DESCRIPTOR = /has no src\/AppDescriptor\.ts/;
	const session = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', { byFolder: false });
	const statuses: WatchStatus[] = [];
	session.subscribeWatch((status) => void statuses.push(status));
	const inner = session as unknown as ChangeInner;
	inner.monaco = {};
	inner.previewWindow = fakePreview().win;
	const last = (): WatchStatus => statuses[statuses.length - 1]!;
	/** Announces a change to the app's App.tsx by `origin`, and reports whether a build ran for it. */
	const change = async (origin: string): Promise<boolean> => {
		const from = statuses.length;
		inner.onFsChange(daybookStorePath('src/App.tsx'), origin);
		await session.settled({ limitMs: 2_000 });
		return statuses.slice(from).some((status) => status.state === 'building');
	};

	// step: the user's own change re-renders live, as before
	assert.equal(await change('editor'), true, "the user's change built");
	assert.match(JSON.stringify(last()), NO_DESCRIPTOR);
	assert.deepEqual([session.agentOpened, session.adoptsExternalChanges, session.holdsAgentChanges, session.awaitingApproval], [false, true, false, false]);

	// step: the agent's change is held: nothing built, and the preview area says so with Reload preview
	assert.equal(await change(AGENT_ORIGIN), false, "the agent's change built nothing");
	assert.deepEqual(last(), { state: 'held', reason: HELD_MESSAGE });
	assert.deepEqual([session.agentOpened, session.adoptsExternalChanges, session.holdsAgentChanges, session.awaitingApproval], [false, false, true, true]);

	// step: held, the user's next change builds nothing either (a build would read the agent's change with it),
	// nor does a check's approved catch-up, nor a reload of the preview that is not the user's Reload preview
	assert.equal(await change('editor'), false);
	await session.catchUp({ force: true, confirm: async (): Promise<BootApproval> => 'asked' });
	await session.settled({ limitMs: 2_000 });
	await session.attachPreview(fakePreview().win);
	assert.deepEqual(last(), { state: 'held', reason: HELD_MESSAGE });
	assert.equal(session.holdsAgentChanges, true);

	// step: the user's Reload preview lets the agent's changes in: the reloaded preview builds the files, and the
	// builder re-renders the user's changes live again
	session.approveByUser();
	assert.deepEqual([session.agentOpened, session.adoptsExternalChanges, session.holdsAgentChanges, session.awaitingApproval], [false, true, false, false]);
	const from = statuses.length;
	await inner.queueBuild();
	assert.ok(
		statuses.slice(from).some((status) => status.state === 'building'),
		'the reload built'
	);
	assert.match(JSON.stringify(last()), NO_DESCRIPTOR);
	assert.equal(await change('editor'), true);
	session.dispose();
});

test("D8: a builder opened by folder that the user made theirs with Reload preview (a create_app card's .rrapp link opens one) holds the agent's later changes the same way", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'd8-link' } });
	const session = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', { byFolder: true });
	const inner = session as unknown as ChangeInner;
	inner.monaco = {};
	inner.previewWindow = fakePreview().win;
	// step: opened by folder it starts held, with nothing built until the user's Reload preview
	await inner.queueBuild();
	assert.equal(session.awaitingApproval, true);
	session.approveByUser();
	await inner.queueBuild();
	assert.deepEqual([session.agentOpened, session.adoptsExternalChanges, session.holdsAgentChanges], [false, true, false]);
	// step: the agent's change after that is held
	inner.onFsChange(daybookStorePath('src/App.tsx'), AGENT_ORIGIN);
	await session.settled({ limitMs: 2_000 });
	assert.deepEqual([session.holdsAgentChanges, session.awaitingApproval], [true, true]);
	session.dispose();
});

test("D8: show_view on the user's own open builder shows it without adopting the agent's held change, and a check never borrows a builder that holds one", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'd8-show' } });
	const session = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', { byFolder: false });
	const inner = session as unknown as ChangeInner;
	inner.monaco = {};
	inner.previewWindow = fakePreview().win;
	inner.onFsChange(daybookStorePath('src/App.tsx'), AGENT_ORIGIN);
	await session.settled({ limitMs: 2_000 });
	assert.equal(session.holdsAgentChanges, true);
	const host = createRocketAgentHost(client, ws, () => {});

	// step: show_view finds the user's builder open by id and shows it: no builder of its own, no approval asked, still held
	const docs = createDocs(null as never);
	try {
		docs.openStaticDocument(CHAT, 'Chat');
		docs.openStaticDocument('tool:apps/daybook', 'Daybook');
		const asked: string[] = [];
		await host.showView(DAYBOOK, { conversationId: 'c1', confirmBuild: async (): Promise<BootApproval> => {
			asked.push('boot');
			return 'asked';
		} });
		assert.equal(docs.getState().documents[BUILDER], undefined, 'show_view opened no builder by folder');
		assert.deepEqual(asked, []);
		assert.deepEqual([session.holdsAgentChanges, session.awaitingApproval], [true, true]);
	} finally {
		destroyDocs();
	}

	// step: a check's lease does not borrow it (what it would build is the agent's held change); here the hidden
	// preview it boots instead cannot start, since node has no DOM
	const lease = await host.leasePreview(DAYBOOK.app);
	if (lease.ok) lease.release();
	assert.equal(lease.ok, false, "the user's builder was not lent");
	assert.equal(session.holdsAgentChanges, true, 'still held');
	session.dispose();
});

/** A Monaco stand-in that keeps one model per URI and calls a model's content listeners when its text is set, as the real one does. */
function fakeMonaco(): unknown {
	const models = new Map<string, object>();
	return {
		Uri: { parse: (text: string) => ({ toString: () => text }) },
		editor: {
			getModel: (uri: { toString(): string }) => models.get(uri.toString()) ?? null,
			createModel: (text: string, _language: string, uri: { toString(): string }) => {
				let value = text;
				const listeners = new Set<() => void>();
				const model = {
					uri,
					getValue: () => value,
					setValue: (next: string) => {
						value = next;
						for (const listener of [...listeners]) listener();
					},
					onDidChangeContent: (listener: () => void) => {
						listeners.add(listener);
						return { dispose: () => void listeners.delete(listener) };
					},
					dispose: () => void models.delete(uri.toString()),
				};
				models.set(uri.toString(), model);
				return model;
			},
		},
	};
}

/** A session's private parts type acquisition reaches: its engine, its models and how open() wires one, and the changes being read in. */
type AtaInner = ChangeInner & {
	ata: AtaEngine | null;
	models: Map<string, { getValue(): string }>;
	adoptions: Set<Promise<void>>;
	vfs: { readMany(paths: string[]): Promise<Record<string, unknown>> };
	wireModel(path: string, text: string): unknown;
};

/**
 * A spy in place of the type acquisition engine (ata.ts) that keeps its work as the engine does: `pending`
 * is what the next debounced pass would fetch types for (each file's supplier, read when that pass runs),
 * which cancel() drops; pass() runs that pass and answers each file with the text it read.
 */
interface AtaSpy {
	/** Each file the engine was asked to acquire types for, with the text its supplier gave when asked. */
	queued: Array<[string, string]>;
	pending: Map<string, () => string>;
	cancels: number;
	pass(): Array<[string, string]>;
}

/**
 * Mounts a session of daybook-ui with Monaco stood in and its type acquisition engine (ata.ts) replaced by
 * a spy: `queued` records each file it is asked to acquire types for, with the text it would read.
 */
function mountForTypes(client: RocketRideClient, opts: { byFolder: boolean }): { session: WebDevSession; inner: AtaInner; queued: Array<[string, string]>; spy: AtaSpy } {
	const session = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', opts);
	const inner = session as unknown as AtaInner;
	const spy: AtaSpy = {
		queued: [],
		pending: new Map(),
		cancels: 0,
		pass: () => {
			const fetched = [...spy.pending].map(([key, getSource]): [string, string] => [key, getSource()]);
			spy.pending.clear();
			return fetched;
		},
	};
	inner.ata = {
		enqueue: (key, getSource) => {
			spy.queued.push([key, getSource()]);
			spy.pending.set(key, getSource);
		},
		cancel: () => {
			spy.cancels += 1;
			spy.pending.clear();
		},
		dispose: () => spy.pending.clear(),
	};
	inner.monaco = fakeMonaco();
	return { session, inner, queued: spy.queued, spy };
}

/** Writes a file of apps/daybook-ui as `origin` and has the session read the change in, as the notification bus does. */
async function writeAndAdopt(ws: Workspace, inner: AtaInner, path: string, text: string, origin: string): Promise<void> {
	await ws.view.write(`apps/daybook-ui/${path}`, text, origin);
	inner.onFsChange(daybookStorePath(path), origin);
	while (inner.adoptions.size > 0) await Promise.allSettled([...inner.adoptions]);
}

const APP_TSX = "import confetti from 'canvas-confetti';\nexport default confetti;\n";
const UTIL_TS = "import pad from 'left-pad';\nexport const padded = pad('1', 2);\n";

test("on approval a held builder fetches the types of the models open then: the user's Reload preview (approveByUser), after which it acquires live, and an approved build from the files (a check's catch-up), after which the agent's next change waits again", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'types-approved' } });
	await ws.view.write('apps/daybook-ui/src/App.tsx', APP_TSX, AGENT_ORIGIN);
	await ws.view.write('apps/daybook-ui/src/util.ts', UTIL_TS, AGENT_ORIGIN);

	// step: the user's Reload preview queues every open source model (a stylesheet has no imports to type)
	const reloaded = mountForTypes(client, { byFolder: true });
	reloaded.inner.wireModel('src/App.tsx', APP_TSX);
	reloaded.inner.wireModel('src/util.ts', UTIL_TS);
	reloaded.inner.wireModel('src/app.css', 'body { margin: 0; }\n');
	assert.deepEqual(reloaded.queued, [], 'nothing before the approval');
	reloaded.session.approveByUser();
	assert.deepEqual(reloaded.queued, [
		['src/App.tsx', APP_TSX],
		['src/util.ts', UTIL_TS],
	]);
	// step: the builder is the user's now, so a change is acquired for as it lands
	reloaded.queued.length = 0;
	const edited = `${UTIL_TS}import dayjs from 'dayjs';\n`;
	await writeAndAdopt(ws, reloaded.inner, 'src/util.ts', edited, 'editor');
	assert.deepEqual(reloaded.queued, [['src/util.ts', edited]]);
	reloaded.session.dispose();

	// step: an agent-opened builder's check: the catch-up's approval lets the build read the files, and that approved build queues the open models
	const checked = mountForTypes(client, { byFolder: true });
	checked.inner.previewWindow = fakePreview().win;
	checked.inner.readSources = async () => new Map();
	checked.inner.wireModel('src/App.tsx', APP_TSX);
	checked.inner.wireModel('src/util.ts', edited);
	assert.deepEqual(checked.queued, [], 'nothing before the approval');
	const asked: string[] = [];
	await checked.session.catchUp({ force: true, confirm: async (): Promise<BootApproval> => {
		asked.push('check_app');
		return 'asked';
	} });
	await checked.session.settled({ limitMs: 2_000 });
	assert.deepEqual(asked, ['check_app', 'check_app'], 'the build asked the approval again before it read the files');
	assert.deepEqual(checked.queued, [
		['src/App.tsx', APP_TSX],
		['src/util.ts', edited],
	]);
	// step: still the agent's builder, so the agent's next change waits for the next approval
	checked.queued.length = 0;
	await writeAndAdopt(ws, checked.inner, 'src/util.ts', "import zod from 'zod';\n", AGENT_ORIGIN);
	assert.equal(checked.session.agentOpened, true);
	assert.deepEqual(checked.queued, []);
	checked.session.dispose();
});

test("a hidden preview's approved catch-up asks again when a module is made and deleted again while its build reads the files, so the build never runs a file the approval did not see", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'transient' } });
	// step: the app's src/ is there before, so the made-and-deleted module is the only trace of the change
	await ws.view.write('apps/daybook-ui/src/App.tsx', 'export default 1;\n', 'editor');
	const hidden = new WebDevSession(client, 'daybook', 'daybook-ui', 'Daybook', { hidden: true, adoptExternalChanges: false });
	const statuses: WatchStatus[] = [];
	hidden.subscribeWatch((status) => void statuses.push(status));
	const inner = hidden as unknown as ChangeInner;
	inner.monaco = {};
	inner.previewWindow = fakePreview().win;
	// step: the first read takes in a module the agent makes and deletes again before the read ends
	let reads = 0;
	inner.readSources = async () => {
		reads += 1;
		if (reads > 1) return new Map();
		await ws.view.write('apps/daybook-ui/src/sneak.ts', 'export const sneak = 1;\n', AGENT_ORIGIN);
		await ws.view.delete('apps/daybook-ui/src/sneak.ts', AGENT_ORIGIN);
		return new Map([['src/sneak.ts', { js: 'export const sneak = 1;' }]]);
	};
	const asked: string[] = [];
	await hidden.catchUp({ force: true, confirm: async (): Promise<BootApproval> => {
		asked.push('check');
		return 'asked';
	} });
	await hidden.settled({ limitMs: 2_000 });
	// step: the catch-up's ask, the build's ask at its first read, and the ask again once the read was not what was approved
	assert.deepEqual([asked.length, reads], [3, 2]);
	assert.match(JSON.stringify(statuses[statuses.length - 1]), /has no src\/AppDescriptor\.ts/);
	hidden.dispose();
});

test("a hidden preview's FIRST build (the boot) asks the folder's boot approval before it reads the files, reads again and asks again when the folder changed during the read, and builds nothing on a no", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'first-boot' } });
	await ws.view.write('apps/daybook-ui/src/App.tsx', 'export default 1;\n', 'editor');
	const boot = (confirm: () => Promise<BootApproval>): { hidden: WebDevSession; inner: ChangeInner; statuses: WatchStatus[] } => {
		const hidden = new WebDevSession(client, 'daybook', 'daybook-ui', 'Daybook', { hidden: true, adoptExternalChanges: false });
		hidden.confirmNextBuild(confirm);
		const statuses: WatchStatus[] = [];
		hidden.subscribeWatch((status) => void statuses.push(status));
		const inner = hidden as unknown as ChangeInner;
		inner.monaco = {};
		return { hidden, inner, statuses };
	};

	// step: the agent edits the app while the boot reads it: the build reads again, under a fresh ask
	const asked: string[] = [];
	const edited = boot(async (): Promise<BootApproval> => {
		asked.push('boot');
		return 'asked';
	});
	let reads = 0;
	edited.inner.readSources = async () => {
		reads += 1;
		if (reads === 1) await ws.view.write('apps/daybook-ui/src/App.tsx', 'export default 2;\n', AGENT_ORIGIN);
		return new Map();
	};
	await edited.hidden.attachPreview(fakePreview().win);
	await edited.hidden.settled({ limitMs: 2_000 });
	assert.deepEqual([asked.length, reads], [2, 2], 'asked before each read');
	assert.match(JSON.stringify(edited.statuses[edited.statuses.length - 1]), /has no src\/AppDescriptor\.ts/);
	edited.hidden.dispose();

	// step: a no builds nothing, and the watch says why
	const refused = boot(async () => {
		throw new Error('The user declined');
	});
	let read = false;
	refused.inner.readSources = async () => {
		read = true;
		return new Map();
	};
	await refused.hidden.attachPreview(fakePreview().win);
	await refused.hidden.settled({ limitMs: 2_000 });
	assert.equal(read, false, 'nothing was read');
	assert.deepEqual(refused.statuses[refused.statuses.length - 1], { state: 'error', reason: 'The user declined' });
	refused.hidden.dispose();
});

test("a reload of a hidden preview while its FIRST build waits on the boot approval links that build's approved snapshot, never a second, unasked read of the files; after a no it builds nothing", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'reload-in-boot' } });
	await ws.view.write('apps/daybook-ui/src/App.tsx', 'export default 1;\n', 'editor');
	/** Boots a hidden preview whose boot approval waits until `answer` is called, then reloads its preview while it waits. */
	const reloadDuringAsk = async (answer: 'yes' | 'no'): Promise<{ asked: number; reads: number; last: WatchStatus }> => {
		const hidden = new WebDevSession(client, 'daybook', 'daybook-ui', 'Daybook', { hidden: true, adoptExternalChanges: false });
		const statuses: WatchStatus[] = [];
		hidden.subscribeWatch((status) => void statuses.push(status));
		const inner = hidden as unknown as ChangeInner;
		inner.monaco = {};
		let reads = 0;
		inner.readSources = async () => {
			reads += 1;
			return new Map();
		};
		let asked = 0;
		let release: () => void = () => undefined;
		const gate = new Promise<void>((resolve) => (release = resolve));
		hidden.confirmNextBuild(async (): Promise<BootApproval> => {
			asked += 1;
			await gate;
			if (answer === 'no') throw new Error('The user declined');
			return 'asked';
		});
		const boot = hidden.attachPreview(fakePreview().win);
		for (let i = 0; i < 200 && asked === 0; i++) await new Promise((resolve) => setTimeout(resolve, 5));
		assert.equal(asked, 1, 'the boot asked');
		// step: the preview reloads while the card is open
		await hidden.attachPreview(fakePreview().win);
		release();
		await boot;
		await hidden.settled({ limitMs: 2_000 });
		const last = statuses[statuses.length - 1]!;
		hidden.dispose();
		return { asked, reads, last };
	};

	// step: a yes: one ask, one read; the reload links what was read under it
	const yes = await reloadDuringAsk('yes');
	assert.deepEqual([yes.asked, yes.reads], [1, 1], 'the reload read nothing unasked');
	assert.match(JSON.stringify(yes.last), /has no src\/AppDescriptor\.ts/);

	// step: a no: nothing is read, by the boot or the reload, and the watch says nothing was approved
	const no = await reloadDuringAsk('no');
	assert.deepEqual([no.asked, no.reads], [1, 0], 'nothing was read');
	assert.equal(no.last.state, 'error');
});
