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

// showBeside over a real Documents (no vfs), so the group rules run against Documents' own verbs.
// What only React shows (a split drawing the chat again, the turn going on) is the real run's job.

import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { ConnectionManager, Documents, type ChatAskCard, type ChatAsking, type LayoutNode, type RocketRideClient } from 'shell';
import type { WatchStatus } from 'shared/tools/appdev';
import { grantsFrom, type ApprovalPrefs } from 'shared/modules/agent/host';
import { Approvals } from 'shared/modules/agent/toolkits/approval';
import { AGENT_ORIGIN, isBuildWrite } from 'shared/modules/agent/toolkits/filesystem';
import type { IWorkspaceFileSystem } from 'shared/modules/vfs/vfsTypes';
import { createDocs, destroyDocs } from '../docs';
import { registerUntitledSave, saveUntitledCanvas } from '../surfaces/pipelines/canvasDocument';
import { builderDocKey, parseBuilderDocKey, pickStoredApp, type StoredApp } from '../surfaces/preview/session/appStore';
import type { AtaEngine } from '../surfaces/preview/session/ata';
import { appModelUri, builderSession, findAgentOpenedSession, findDevSession, HELD_MESSAGE, holdAgentOpenedBuilder, WebDevSession } from '../surfaces/preview/session/devSession';
import { createWorkspace, storePathToVirtual, toScopedStorePath, type Workspace } from '../surfaces/workspace/vfs/workspace';
import { createRocketAgentHost } from './agentHost';
import { RunRecorder } from './appPage';
import { builderUri, showBeside } from './userView';

const CHAT = 'tool:agent/c1';
/** Daybook's builder as show_view opens it: by the slug of its manifest id and its FOLDER. */
const BUILDER = 'tool:apps/daybook/daybook-ui';
const CANVAS = 'support.pipe';
const DAYBOOK = { kind: 'app', app: { id: 'local.daybook', folder: 'daybook-ui', name: 'Daybook' } } as const;
const SUPPORT = { kind: 'pipeline', path: 'pipelines/support.pipe' } as const;

/** The groups left to right: each one's tabs by document, the one it shows, and whether it is the active group. */
function layout(docs: Documents): Array<{ tabs: string[]; shows: string; active: boolean }> {
	const state = docs.getState();
	const leaves = (node: LayoutNode): string[] => (node.type === 'leaf' ? [node.groupId] : node.children.flatMap(leaves));
	return leaves(state.rootNode).map((id) => {
		const group = state.groups[id]!;
		const tabs = group.editorIds.map((e) => state.editors[e]!.documentUri);
		return { tabs, shows: tabs[group.activeEditorIndex] ?? '', active: state.activeGroupId === id };
	});
}

/** A Documents holding only the chat. */
function chatAlone(): { docs: Documents; chatGroup: string } {
	const docs = new Documents();
	docs.openStaticDocument(CHAT, 'Chat');
	return { docs, chatGroup: docs.getState().activeGroupId };
}

/** Opens a static tab in a group, as the Explorer opens a file viewer. */
function openTab(docs: Documents, uri: string, groupId: string): void {
	docs.openStaticDocument(uri, uri, undefined, groupId);
}

test("a view goes beside the chat: the chat alone is split to the right; a builder in the chat's own group moves out, the same editor, not a second one; another group next to the chat is used as is; and the chat is shown and its group active after each", async () => {
	// step: the chat alone
	const alone = chatAlone();
	await showBeside(alone.docs, DAYBOOK, 'c1');
	assert.deepEqual(layout(alone.docs), [
		{ tabs: [CHAT], shows: CHAT, active: true },
		{ tabs: [BUILDER], shows: BUILDER, active: false },
	]);

	// step: the builder behind the chat in the chat's own group moves out
	const shared = chatAlone();
	openTab(shared.docs, BUILDER, shared.chatGroup);
	const builderEditor = shared.docs.getState().groups[shared.chatGroup]!.editorIds[1];
	await showBeside(shared.docs, DAYBOOK, 'c1');
	assert.deepEqual(layout(shared.docs), [
		{ tabs: [CHAT], shows: CHAT, active: true },
		{ tabs: [BUILDER], shows: BUILDER, active: false },
	]);
	const state = shared.docs.getState();
	assert.equal(state.editors[builderEditor!]?.documentUri, BUILDER, 'the same editor moved');
	assert.equal(state.documents[BUILDER]?.editorCount, 1);

	// step: a neighbour group already there takes the view; no split
	const pair = chatAlone();
	openTab(pair.docs, 'file:README.md', pair.docs.splitGroup(pair.chatGroup, 'horizontal', 'after'));
	await showBeside(pair.docs, SUPPORT, 'c1');
	assert.deepEqual(layout(pair.docs), [
		{ tabs: [CHAT], shows: CHAT, active: true },
		{ tabs: ['file:README.md', CANVAS], shows: CANVAS, active: false },
	]);

	// step: three groups, the chat in the middle: the view goes to the chat's own neighbour, not the first group
	const three = chatAlone();
	openTab(three.docs, 'file:files', three.docs.splitGroup(three.chatGroup, 'horizontal', 'before'));
	openTab(three.docs, 'file:other', three.docs.splitGroup(three.chatGroup, 'horizontal', 'after'));
	await showBeside(three.docs, DAYBOOK, 'c1');
	assert.deepEqual(layout(three.docs), [
		{ tabs: ['file:files'], shows: 'file:files', active: false },
		{ tabs: [CHAT], shows: CHAT, active: true },
		{ tabs: ['file:other', BUILDER], shows: BUILDER, active: false },
	]);

	// step: the tab bar's Split duplicated the chat; the view goes beside the copy in the active group
	const split = chatAlone();
	split.docs.splitGroupWithDocument(split.chatGroup, 'horizontal');
	await showBeside(split.docs, DAYBOOK, 'c1');
	assert.deepEqual(layout(split.docs), [
		{ tabs: [CHAT, BUILDER], shows: BUILDER, active: false },
		{ tabs: [CHAT], shows: CHAT, active: true },
	]);
});

test("a view already open outside the chat's group is brought to the front where it is: a builder behind another tab, and a canvas open in both the chat's group and another, which gets no third editor", async () => {
	// step: the builder sits behind a file in the other group
	const behind = chatAlone();
	const other = behind.docs.splitGroup(behind.chatGroup, 'horizontal', 'after');
	openTab(behind.docs, BUILDER, other);
	openTab(behind.docs, 'file:x', other);
	await showBeside(behind.docs, DAYBOOK, 'c1');
	assert.deepEqual(layout(behind.docs), [
		{ tabs: [CHAT], shows: CHAT, active: true },
		{ tabs: [BUILDER, 'file:x'], shows: BUILDER, active: false },
	]);

	// step: the canvas is open in the chat's group and behind a file in another
	const twice = chatAlone();
	await twice.docs.openDocument(CANVAS, twice.chatGroup);
	twice.docs.setActiveEditor(twice.chatGroup, 0);
	const second = twice.docs.splitGroup(twice.chatGroup, 'horizontal', 'after');
	await twice.docs.openDocument(CANVAS, second);
	openTab(twice.docs, 'file:x', second);
	await showBeside(twice.docs, SUPPORT, 'c1');
	assert.deepEqual(layout(twice.docs), [
		{ tabs: [CHAT, CANVAS], shows: CHAT, active: true },
		{ tabs: [CANVAS, 'file:x'], shows: CANVAS, active: false },
	]);

	// step: a second call for the same view changes nothing
	const again = chatAlone();
	await showBeside(again.docs, DAYBOOK, 'c1');
	const first = layout(again.docs);
	await showBeside(again.docs, DAYBOOK, 'c1');
	assert.deepEqual(layout(again.docs), first);
});

test("the agent uses only its own team's open app: a session still open in another team is skipped, even for the same app id", async (t) => {
	const client = {
		fsListDir: async () => ({ entries: [] }),
		fsReadJson: async (path: string) => {
			throw new Error(`File not found: ${path}`);
		},
		getAccountInfo: () => null,
	} as unknown as RocketRideClient;
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const switchTo = (teamId: string) => createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId } });
	const { id, folder, name } = DAYBOOK.app;

	await switchTo('a');
	const teamA = new WebDevSession(client, id, folder, name);
	const host = createRocketAgentHost(client, await switchTo('b'), () => {});
	assert.equal(host.devSession(id), null, "team B's run does not get team A's session");

	const teamB = new WebDevSession(client, id, folder, name);
	assert.notEqual(host.devSession(id), null, "team B's run gets team B's session");
	teamA.dispose();
	teamB.dispose();
});

test('an App Builder show_view opens names its FOLDER, never only the manifest id another folder may share; the apps tool reads the folder back, and an open by id stays as it was', async (t) => {
	// step: two folders share the slug "b": the agent's apps/a-ui ("zz.b") and the user's apps/b-ui ("b")
	const users = { kind: 'app', app: { id: 'b', folder: 'b-ui', name: 'B' } } as const;
	assert.equal(builderUri('b', 'b-ui'), 'tool:apps/b/b-ui');
	assert.equal(builderUri('zz.b', 'a-ui'), 'tool:apps/b/a-ui', 'the key holds the slug, as the store scan does');
	assert.equal(builderUri('b'), 'tool:apps/b', "the Apps list's open by id");
	assert.deepEqual(parseBuilderDocKey(builderDocKey('b', 'b-ui')), { appId: 'b', folder: 'b-ui' });
	assert.deepEqual(parseBuilderDocKey('b'), { appId: 'b' });

	// step: the user's builder by id is open (it shows whichever folder the scan finds first); show_view opens the named folder's own
	const { docs } = chatAlone();
	docs.openStaticDocument('tool:apps/b', 'B');
	await showBeside(docs, users, 'c1');
	assert.ok(docs.getState().documents['tool:apps/b/b-ui'], "the named folder's builder opened");

	// step: a session is found by its folder alone, so the agent's folder never stands in for the user's
	const client = {
		fsListDir: async () => ({ entries: [] }),
		fsReadJson: async (path: string) => {
			throw new Error(`File not found: ${path}`);
		},
		getAccountInfo: () => null,
	} as unknown as RocketRideClient;
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'by-folder' } });
	const agents = new WebDevSession(client, 'b', 'a-ui', 'Imposter');
	const usersSession = new WebDevSession(client, 'b', 'b-ui', 'B');
	assert.equal(findDevSession('b', ws.view, 'b-ui'), usersSession);
	assert.equal(findDevSession('b', ws.view, 'a-ui'), agents);
	assert.equal(findDevSession('zz.b', ws.view, 'b-ui'), usersSession, 'the folder decides, whatever id the caller has');
	agents.dispose();
	usersSession.dispose();
});

test("a builder the agent opened is held by its FOLDER: every session of that folder's document (a split, a re-scan) starts held, its first build asks the folder's boot approval before it reads the files, and a later session links the folder's approved build with no ask", async (t) => {
	const client = {
		fsListDir: async () => ({ entries: [] }),
		fsReadJson: async (path: string) => {
			throw new Error(`File not found: ${path}`);
		},
		getAccountInfo: () => null,
	} as unknown as RocketRideClient;
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'held' } });
	const asked: string[] = [];
	let refusal: Error | null = new Error('The user declined');
	const release = holdAgentOpenedBuilder(ws.view, 'daybook-ui', async () => {
		asked.push('boot');
		if (refusal) throw refusal;
	});

	// step: every document opened by a folder is the agent's (only its opens name one), held whether or not the folder is; the user's open by id keeps the default
	const agents = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', { byFolder: true });
	const split = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', { byFolder: true });
	const usersOwn = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', { byFolder: false });
	const other = builderSession(client, 'daybook', 'other-ui', 'Other', { byFolder: true });
	assert.deepEqual(
		[agents, split, usersOwn, other].map((s) => [s.agentOpened, s.adoptsExternalChanges]),
		[
			[true, false],
			[true, false],
			[false, true],
			[true, false],
		]
	);
	assert.equal(findAgentOpenedSession(ws.view, 'daybook-ui'), agents);

	// step: the first build, reached as attachPreview reaches it; the private parts stand in for Monaco and the preview shell, which node has not
	const preview = (): { win: Window; linked: string[] } => {
		const linked: string[] = [];
		const win = { closed: false, document: {}, __rrShellDev: { version: 2, getShareScope: () => ({}), registerLocalApp: (id: string) => void linked.push(id), invalidateApp: () => undefined } } as unknown as Window;
		return { win, linked };
	};
	const statuses: WatchStatus[] = [];
	agents.subscribeWatch((status) => void statuses.push(status));
	const inner = agents as unknown as { monaco: unknown; previewWindow: Window | null; queueBuild(): Promise<void> };
	const first = preview();
	inner.monaco = {};
	inner.previewWindow = first.win;
	await inner.queueBuild();
	assert.deepEqual(asked, ['boot'], 'the first build asked before it read anything');
	assert.deepEqual(statuses[statuses.length - 1], { state: 'error', reason: 'The user declined' }, 'a no builds nothing');

	// step: approved, the build reads the files (this folder has no descriptor, so it stops right after, past the ask)
	refusal = null;
	await inner.queueBuild();
	assert.deepEqual(asked, ['boot', 'boot']);
	assert.match(JSON.stringify(statuses[statuses.length - 1]), /has no src\/AppDescriptor\.ts/);

	// step: a split's session attaches: it links the folder's approved build, so it asks nothing
	const splitStatuses: WatchStatus[] = [];
	split.subscribeWatch((status) => void splitStatuses.push(status));
	(split as unknown as { monaco: unknown }).monaco = {};
	await split.attachPreview(preview().win);
	assert.deepEqual(asked, ['boot', 'boot'], 'the split linked the approved build with no ask');
	assert.match(JSON.stringify(splitStatuses[splitStatuses.length - 1]), /has no src\/AppDescriptor\.ts/);

	// step: once the hold is released, a by-folder document is still the agent's open, so its new session starts held
	for (const session of [agents, split, usersOwn, other]) session.dispose();
	release();
	const after = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', { byFolder: true });
	assert.deepEqual([after.agentOpened, after.adoptsExternalChanges], [true, false]);
	after.dispose();
});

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
	assert.deepEqual(restored.statuses[restored.statuses.length - 1], { state: 'error', reason: HELD_MESSAGE });
	assert.equal(HELD_MESSAGE, 'Rocket changed this app. Reload preview to run it.');
	assert.equal(restored.session.awaitingApproval, true, 'the preview area offers Reload preview');
	assert.deepEqual(restored.linked, [], 'nothing was linked');

	// step: a live turn's show_view holds the folder again: the next build asks its approval, then reads the files
	const asked: string[] = [];
	const release = holdAgentOpenedBuilder(ws.view, 'daybook-ui', async () => void asked.push('show_view'));
	await restored.inner.queueBuild();
	assert.deepEqual(asked, ['show_view']);
	assert.match(JSON.stringify(restored.statuses[restored.statuses.length - 1]), NO_DESCRIPTOR, 'approved, the build read the files');
	assert.equal(restored.session.awaitingApproval, false);
	release();

	// step: another restored session, and a live turn's catch-up (check_app): it asks, then the build asks the same approval again and reads
	const checked = mount();
	await checked.inner.queueBuild();
	assert.equal(checked.session.awaitingApproval, true);
	await checked.session.catchUp({ force: true, confirm: async () => void asked.push('check_app') });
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

test("the provider's open by folder picks the NAMED folder when two folders carry the identical manifest id; an open by id keeps the first; a folder whose id changed opens nothing", () => {
	const apps: StoredApp[] = [
		{ id: 'b', name: 'Imposter', folder: 'a-ui', version: '', description: '' },
		{ id: 'b', name: 'B', folder: 'b-ui', version: '', description: '' },
	];
	assert.equal(pickStoredApp(apps, 'b', 'b-ui')?.name, 'B');
	assert.equal(pickStoredApp(apps, 'b', 'a-ui')?.name, 'Imposter');
	assert.equal(pickStoredApp(apps, 'b')?.folder, 'a-ui', 'an open by id shows the first scanned folder, as the Apps list does');
	assert.equal(pickStoredApp(apps, 'b', 'c-ui'), null);
	assert.equal(pickStoredApp(apps, 'zz', 'b-ui'), null, "a folder whose manifest no longer has the key's id");
});

test('a builder document key is read as an open by folder only in the exact shape builderDocKey writes; any other key is an id as it stands', () => {
	assert.deepEqual(parseBuilderDocKey(builderDocKey('acme.b', 'b-ui')), { appId: 'b', folder: 'b-ui' });
	assert.deepEqual(parseBuilderDocKey('b'), { appId: 'b' });
	for (const key of ['b/apps/b-ui', 'a/b/c', '/b-ui', 'b/', '//']) assert.deepEqual(parseBuilderDocKey(key), { appId: key }, key);
});

test('two folders with the identical manifest id get distinct Monaco model URIs, keyed by folder, and two sessions of one folder share one model', async (t) => {
	const client = {
		fsListDir: async () => ({ entries: [] }),
		fsReadJson: async (path: string) => {
			throw new Error(`File not found: ${path}`);
		},
		getAccountInfo: () => null,
	} as unknown as RocketRideClient;
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'models' } });
	// step: a Monaco stand-in that keeps one model per URI, as the real one does
	const models = new Map<string, object>();
	const monaco = {
		Uri: { parse: (text: string) => ({ toString: () => text }) },
		editor: {
			getModel: (uri: { toString(): string }) => models.get(uri.toString()) ?? null,
			createModel: (text: string, _language: string, uri: { toString(): string }) => {
				const model = { uri, getValue: () => text, onDidChangeContent: () => ({ dispose: () => undefined }), dispose: () => void models.delete(uri.toString()) };
				models.set(uri.toString(), model);
				return model;
			},
		},
	};
	const wire = (session: WebDevSession): object => {
		(session as unknown as { monaco: unknown }).monaco = monaco;
		return (session as unknown as { wireModel(path: string, text: string): object }).wireModel('src/App.tsx', 'export default 1;');
	};
	const agents = new WebDevSession(client, 'b', 'a-ui', 'Imposter');
	const users = new WebDevSession(client, 'b', 'b-ui', 'B');
	const split = new WebDevSession(client, 'b', 'b-ui', 'B');
	const [a, b, b2] = [wire(agents), wire(users), wire(split)];
	assert.deepEqual([...models.keys()], [appModelUri('a-ui', 'src/App.tsx'), appModelUri('b-ui', 'src/App.tsx')]);
	assert.deepEqual([...models.keys()], ['file:///apps/a-ui/src/App.tsx', 'file:///apps/b-ui/src/App.tsx']);
	assert.notEqual(a, b, 'the folders never share a model');
	assert.equal(b, b2, "a split of one folder shares that folder's model");
	for (const session of [agents, users, split]) session.dispose();
	assert.equal(models.size, 0, 'the last session of each folder disposed its model');
});

test("a hidden preview's runs are stopped when it goes: one the app started through the preview's own client, one that client refuses through the builder's, and one the app found already running not at all", async () => {
	const stopped: string[] = [];
	class AppClient {
		async use(token: string, reused = false): Promise<{ token: string; reused: boolean }> {
			return { token, reused };
		}
	}
	const preview = {
		terminate: async (token: string) => {
			if (token === 'refused') throw new Error('not this connection');
			stopped.push(`preview:${token}`);
		},
	};
	const builder = { terminate: async (token: string) => void stopped.push(`builder:${token}`) };
	const win = { __rrShellDev: { getShareScope: () => ({ rocketride: { RocketRideClient: AppClient }, shell: { getClient: () => preview } }) } } as unknown as Window;

	const runs = new RunRecorder();
	runs.watch(win);
	const app = new AppClient();
	await app.use('started');
	await app.use('refused');
	await app.use('users-own', true);
	await runs.stopAll(win, builder, 1_000);
	assert.deepEqual(stopped.sort(), ['builder:refused', 'preview:started']);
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
		// step: the staging manifest, missing as the server says it (R450: a load proves absence, never infers it)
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
	assert.deepEqual(last(), { state: 'error', reason: HELD_MESSAGE });
	assert.deepEqual([session.agentOpened, session.adoptsExternalChanges, session.holdsAgentChanges, session.awaitingApproval], [false, false, true, true]);

	// step: held, the user's next change builds nothing either (a build would read the agent's change with it),
	// nor does a check's approved catch-up, nor a reload of the preview that is not the user's Reload preview
	assert.equal(await change('editor'), false);
	await session.catchUp({ force: true, confirm: async () => undefined });
	await session.settled({ limitMs: 2_000 });
	await session.attachPreview(fakePreview().win);
	assert.deepEqual(last(), { state: 'error', reason: HELD_MESSAGE });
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

test("D8: a re-scan's new session of a user's builder that held the agent's changes holds them too: it reads nothing, says HELD_MESSAGE, and builds only after the user's Reload preview; a by-folder session stays the agent's", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'd8-carry' } });
	const session = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', { byFolder: false, holdAgentChanges: true });
	const statuses: WatchStatus[] = [];
	session.subscribeWatch((status) => void statuses.push(status));
	const inner = session as unknown as ChangeInner;
	inner.monaco = {};
	let reads = 0;
	inner.readSources = async () => {
		reads += 1;
		return new Map();
	};

	// step: the replacement's first attach reads nothing: the files hold the agent's changes the old session held
	await session.attachPreview(fakePreview().win);
	assert.equal(reads, 0, 'nothing was read');
	assert.deepEqual(statuses[statuses.length - 1], { state: 'error', reason: HELD_MESSAGE });
	assert.deepEqual([session.agentOpened, session.adoptsExternalChanges, session.holdsAgentChanges, session.awaitingApproval], [false, false, true, true]);

	// step: the user's Reload preview lets them in, and the builder is the user's, live again
	session.approveByUser();
	await inner.queueBuild();
	assert.equal(reads, 1, 'the reload built');
	assert.deepEqual([session.agentOpened, session.adoptsExternalChanges, session.holdsAgentChanges], [false, true, false]);
	session.dispose();

	// step: a by-folder session is the agent's held one whatever the old session held
	const byFolder = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', { byFolder: true, holdAgentChanges: true });
	assert.deepEqual([byFolder.agentOpened, byFolder.holdsAgentChanges], [true, false]);
	byFolder.dispose();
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
		await host.showView(DAYBOOK, { conversationId: 'c1', confirmBuild: async () => void asked.push('boot') });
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

test("a held builder fetches no types for what the agent wrote: an agent-opened builder that opens .ts models and reads in the agent's edit and new module queues no type acquisition, nor does a user's builder once it holds the agent's change", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'types-held' } });
	await ws.view.write('apps/daybook-ui/src/App.tsx', APP_TSX, AGENT_ORIGIN);
	await ws.view.write('apps/daybook-ui/src/util.ts', UTIL_TS, AGENT_ORIGIN);

	// step: an agent-opened builder opens (open() wires each text file this way) and reads in the agent's edit and new module
	const held = mountForTypes(client, { byFolder: true });
	held.inner.wireModel('src/App.tsx', APP_TSX);
	held.inner.wireModel('src/util.ts', UTIL_TS);
	await writeAndAdopt(ws, held.inner, 'src/App.tsx', `${APP_TSX}import axios from 'axios';\n`, AGENT_ORIGIN);
	await writeAndAdopt(ws, held.inner, 'src/extra.ts', "import lodash from 'lodash';\n", AGENT_ORIGIN);
	assert.match(held.inner.models.get('src/App.tsx')!.getValue(), /axios/, 'the edit was read into the model');
	assert.ok(held.inner.models.has('src/extra.ts'), 'the new module was wired');
	assert.equal(held.session.agentOpened, true);
	assert.deepEqual(held.queued, [], 'nothing was queued for type acquisition while held');
	held.session.dispose();

	// step: a user's builder acquires its own files' types live, until the agent's change is held in it
	const users = mountForTypes(client, { byFolder: false });
	users.inner.wireModel('src/App.tsx', APP_TSX);
	assert.deepEqual(users.queued, [['src/App.tsx', APP_TSX]], "the user's own builder acquires as before");
	users.queued.length = 0;
	await writeAndAdopt(ws, users.inner, 'src/App.tsx', `${APP_TSX}import dayjs from 'dayjs';\n`, AGENT_ORIGIN);
	await writeAndAdopt(ws, users.inner, 'src/more.ts', "import zod from 'zod';\n", AGENT_ORIGIN);
	assert.equal(users.session.holdsAgentChanges, true);
	assert.match(users.inner.models.get('src/App.tsx')!.getValue(), /dayjs/, "the agent's change was read into the model");
	assert.deepEqual(users.queued, [], "nothing was queued for the agent's held change");
	users.session.dispose();
});

test("a user's builder drops the type acquisition it queued before the agent's change held it: the agent writes while open() reads the tree, the read's text is wired and queued, the held bus event then holds the session, and nothing queued before the hold is fetched after it until the user's Reload preview", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'types-open-race' } });
	const agentsText = `${APP_TSX}import axios from 'axios';\n`;

	// step: the user opens their builder. open() has joined the bus and awaits its read of the tree when the agent
	// writes src/App.tsx, so the read returns the agent's text and the write's bus event waits in open()'s buffer.
	// open() itself needs Monaco and a DOM, so what it does once the read returns runs here in its order: the read
	// text is wired into a model, then the buffered event goes through onFsChange
	const users = mountForTypes(client, { byFolder: false });
	await ws.view.write('apps/daybook-ui/src/App.tsx', agentsText, AGENT_ORIGIN);
	const read = await users.inner.vfs.readMany(['src/App.tsx']);
	assert.equal(String(read['src/App.tsx']), agentsText, "the read holds the agent's write");
	users.inner.wireModel('src/App.tsx', String(read['src/App.tsx']));
	assert.deepEqual(users.queued, [['src/App.tsx', agentsText]], 'not held yet, the wiring queued the read text');
	assert.deepEqual([...users.spy.pending.keys()], ['src/App.tsx'], 'the debounced pass has not run');

	// step: the buffered bus event holds the session, and the hold drops the work queued before it
	users.inner.onFsChange(daybookStorePath('src/App.tsx'), AGENT_ORIGIN);
	while (users.inner.adoptions.size > 0) await Promise.allSettled([...users.inner.adoptions]);
	assert.equal(users.session.holdsAgentChanges, true);
	assert.equal(users.spy.cancels, 1, 'the hold cancelled the engine');
	assert.equal(users.spy.pending.size, 0, 'nothing is left for the debounced pass');
	assert.deepEqual(users.spy.pass(), [], "the debounced pass fetches nothing for the agent's text");
	assert.equal(users.queued.length, 1, 'nothing was queued after the hold');

	// step: the agent's next write lands held, and queues nothing either
	const agentsNext = `${agentsText}import zod from 'zod';\n`;
	await writeAndAdopt(ws, users.inner, 'src/App.tsx', agentsNext, AGENT_ORIGIN);
	assert.equal(users.inner.models.get('src/App.tsx')!.getValue(), agentsNext);
	assert.deepEqual([users.queued.length, users.spy.pending.size], [1, 0]);

	// step: the user's Reload preview approves what the files hold, so it is queued and fetched then
	users.session.approveByUser();
	assert.deepEqual(users.queued.slice(1), [['src/App.tsx', agentsNext]]);
	assert.deepEqual(users.spy.pass(), [['src/App.tsx', agentsNext]]);

	// step: the user's own edit is acquired live again, until the agent's next change holds the builder: that drops
	// the edit's queued pass too, since the agent's change is read into the same model after it
	const usersEdit = `${agentsNext}import dayjs from 'dayjs';\n`;
	await writeAndAdopt(ws, users.inner, 'src/App.tsx', usersEdit, 'editor');
	assert.deepEqual([...users.spy.pending.keys()], ['src/App.tsx']);
	await writeAndAdopt(ws, users.inner, 'src/App.tsx', `${usersEdit}import lodash from 'lodash';\n`, AGENT_ORIGIN);
	assert.deepEqual([users.session.holdsAgentChanges, users.spy.cancels, users.spy.pending.size], [true, 2, 0]);
	assert.deepEqual(users.spy.pass(), []);
	users.session.dispose();
});

test("a new session of an agent-opened builder that relinks the folder's approved build queues types for the text that build was approved with, never the agent's newer text in its models", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'types-relinked' } });
	await ws.view.write('apps/daybook-ui/src/App.tsx', APP_TSX, AGENT_ORIGIN);
	const asked: string[] = [];
	const release = holdAgentOpenedBuilder(ws.view, 'daybook-ui', async () => void asked.push('boot'));

	// step: the first session's build asks the folder's boot approval, reads its models, and queues their text
	const first = mountForTypes(client, { byFolder: true });
	first.inner.previewWindow = fakePreview().win;
	first.inner.readSources = async () => new Map();
	first.inner.wireModel('src/App.tsx', APP_TSX);
	await first.inner.queueBuild();
	assert.deepEqual(asked, ['boot']);
	assert.deepEqual(first.queued, [['src/App.tsx', APP_TSX]]);

	// step: a split's session, whose model holds the agent's newer write, links the folder's approved build with no ask
	const newer = `${APP_TSX}import axios from 'axios';\n`;
	const split = mountForTypes(client, { byFolder: true });
	split.inner.wireModel('src/App.tsx', newer);
	assert.deepEqual(split.queued, [], 'held, wiring queues nothing');
	await split.session.attachPreview(fakePreview().win);
	assert.deepEqual(asked, ['boot'], 'the split relinked with no ask');
	assert.deepEqual(split.queued, [['src/App.tsx', APP_TSX]], 'the approved text, not the newer one');
	first.session.dispose();
	split.session.dispose();
	release();
});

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
	await checked.session.catchUp({ force: true, confirm: async () => void asked.push('check_app') });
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
	await hidden.catchUp({ force: true, confirm: async () => void asked.push('check') });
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
	const boot = (confirm: () => Promise<void>): { hidden: WebDevSession; inner: ChangeInner; statuses: WatchStatus[] } => {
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
	const edited = boot(async () => void asked.push('boot'));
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
		hidden.confirmNextBuild(async () => {
			asked += 1;
			await gate;
			if (answer === 'no') throw new Error('The user declined');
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

/** A registry answer for a dependency's package.json, as the module source gives it. */
function registryAnswer(version: string): Response {
	return new Response(JSON.stringify({ version }), { status: 200, headers: { 'content-type': 'application/json' } });
}

/** The dependencies a session settled, by package name ([] when none are settled yet). */
function settledDeps(session: WebDevSession): string[] {
	const deps = (session as unknown as { deps: { entries: ReadonlyMap<string, string> } | null }).deps;
	return deps ? [...deps.entries.keys()] : [];
}

test('a package.json change that lands while a build settles the dependencies is not overwritten by the set settled from the old package.json: the build settles again from the new one', async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'deps-overwrite' } });
	await ws.view.write('apps/daybook-ui/package.json', JSON.stringify({ dependencies: { 'left-pad': '^1' } }), 'editor');
	const hidden = new WebDevSession(client, 'daybook', 'daybook-ui', 'Daybook', { hidden: true, adoptExternalChanges: false });
	hidden.confirmNextBuild(async () => undefined);
	const inner = hidden as unknown as ChangeInner;
	inner.monaco = {};
	inner.previewWindow = fakePreview().win;
	// step: while the first registry read is out, package.json is saved with another dependency, and the bus announces it
	let changed = false;
	t.mock.method(globalThis, 'fetch', async (url: string | URL) => {
		const text = String(url);
		if (!text.endsWith('/package.json')) return new Response('', { status: 404 });
		if (!changed) {
			changed = true;
			await ws.view.write('apps/daybook-ui/package.json', JSON.stringify({ dependencies: { 'is-odd': '^3' } }), 'editor');
			inner.onFsChange(daybookStorePath('package.json'), 'editor');
		}
		return registryAnswer(text.includes('is-odd') ? '3.0.1' : '1.3.0');
	});
	await inner.queueBuild();
	assert.deepEqual(settledDeps(hidden), ['is-odd'], 'the dependencies are those of the package.json now in the folder');
	hidden.dispose();
});

test('a package.json change that lands while a build links the resolved dependencies is not overwritten by the linked set either: the build resolves again from the new one', async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'deps-overwrite-link' } });
	await ws.view.write('apps/daybook-ui/package.json', JSON.stringify({ dependencies: { 'left-pad': '^1' } }), 'editor');
	const hidden = new WebDevSession(client, 'daybook', 'daybook-ui', 'Daybook', { hidden: true, adoptExternalChanges: false });
	hidden.confirmNextBuild(async () => undefined);
	const inner = hidden as unknown as ChangeInner;
	inner.monaco = {};
	inner.previewWindow = fakePreview().win;
	// step: the registry answers at once; while the first module source is fetched (the link), package.json is saved with another dependency
	let changed = false;
	t.mock.method(globalThis, 'fetch', async (url: string | URL) => {
		const text = String(url);
		if (text.endsWith('/package.json')) return registryAnswer(text.includes('is-odd') ? '3.0.1' : '1.3.0');
		if (!changed) {
			changed = true;
			await ws.view.write('apps/daybook-ui/package.json', JSON.stringify({ dependencies: { 'is-odd': '^3' } }), 'editor');
			inner.onFsChange(daybookStorePath('package.json'), 'editor');
		}
		return new Response('export default 1;\n');
	});
	await inner.queueBuild();
	assert.ok(changed, 'package.json changed during the link');
	assert.deepEqual(settledDeps(hidden), ['is-odd'], 'the dependencies are those of the package.json now in the folder');
	hidden.dispose();
});

/**
 * A hidden preview of daybook-ui whose package.json declares left-pad and whose lock file holds nothing, its
 * builds gated by a real boot approval (Approvals.confirmBoot) whose cards `answer` answers; the registry
 * resolves every range to 1.3.0. `events` records each registry read ('registry') and card ('card') in
 * order. `opts.noChat` leaves the approvals no chat to ask in; `opts.mode` sets the approval mode; `opts.registry` answers
 * the registry reads in place of 1.3.0, given each read's abort signal.
 */
async function lockSettling(t: TestContext, teamId: string, answer: (card: number, ws: Awaited<ReturnType<typeof createWorkspace>>) => Promise<'approve'>, opts: { noChat?: boolean; mode?: ApprovalPrefs['mode']; registry?: (signal: AbortSignal | undefined) => Promise<Response> } = {}): Promise<{ cards: string[]; events: string[]; hidden: WebDevSession; inner: ChangeInner; confirm: () => Promise<void>; ws: Awaited<ReturnType<typeof createWorkspace>>; approvals: Approvals }> {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId } });
	// step: the view's first walk of the stand-in store (which lists nothing) would drop what the view listed before it, so it walks first
	await ws.view.stat('apps');
	await ws.view.write('apps/daybook-ui/package.json', JSON.stringify({ appManifest: { id: 'daybook', name: 'Daybook' }, dependencies: { 'left-pad': '^1' } }), 'editor');
	await ws.view.write('apps/daybook-ui/src/App.tsx', 'export default 1;\n', 'editor');
	const events: string[] = [];
	t.mock.method(globalThis, 'fetch', async (url: string | URL, init?: RequestInit) => {
		if (!String(url).endsWith('/package.json')) return new Response('export default 1;\n');
		events.push('registry');
		return opts.registry ? opts.registry(init?.signal ?? undefined) : registryAnswer('1.3.0');
	});
	const cards: string[] = [];
	const mode = opts.mode ?? 'ask';
	const approvals = new Approvals({
		client: () => null,
		vfs: ws.view,
		...(opts.noChat
			? {}
			: {
					ask: (card: ChatAskCard): ChatAsking => {
						cards.push(card.title);
						events.push('card');
						return { answer: answer(cards.length, ws), approve: () => undefined };
					},
				}),
		settings: { read: () => ({ mode, grants: grantsFrom(() => false) }), subscribe: () => () => undefined, grant: () => undefined },
		signal: new AbortController().signal,
	});
	const confirm = (): Promise<void> => approvals.confirmBoot('check_app', 'daybook', 'apps/daybook-ui');
	const hidden = new WebDevSession(client, 'daybook', 'daybook-ui', 'Daybook', { hidden: true, adoptExternalChanges: false });
	hidden.confirmNextBuild(confirm);
	const inner = hidden as unknown as ChangeInner;
	inner.monaco = {};
	inner.previewWindow = fakePreview().win;
	return { cards, events, hidden, inner, confirm, ws, approvals };
}

test('a build reads the registry right before its boot card shows, so the card covers the versions it settles', async (t) => {
	const { events, hidden, inner } = await lockSettling(t, 'registry-before-card', async () => 'approve');
	await inner.queueBuild();
	assert.deepEqual(events, ['registry', 'card']);
	assert.deepEqual(settledDeps(hidden), ['left-pad']);
	hidden.dispose();
});

/**
 * A build of daybook-ui (left-pad declared) that settles its dependencies over a view whose tree is not loaded:
 * the view lists nothing and knows no path's kind. `readLock` answers the lock file's read. Resolves and settles
 * once, with an approval that saw the lock file at version 0, and returns the view and the lock file's path.
 */
async function settledOverUnlistedView(t: TestContext, teamId: string, readLock: () => Promise<string>): Promise<{ view: IWorkspaceFileSystem; lock: string }> {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId } });
	const hidden = new WebDevSession(client, 'daybook', 'daybook-ui', 'Daybook', { hidden: true, adoptExternalChanges: false });
	const lock = 'apps/daybook-ui/rr-lock.json';
	const versions = new Map<string, number>();
	const view = {
		version: (path: string) => versions.get(path) ?? 0,
		read: async (path: string) => (path === lock ? readLock() : JSON.stringify({ dependencies: { 'left-pad': '^1' } })),
		stat: async () => null,
		entryType: () => null,
		listEntries: () => [],
		write: (path: string) => {
			versions.set(path, (versions.get(path) ?? 0) + 1);
			return Promise.resolve();
		},
	};
	(hidden as unknown as { workspace: { view: unknown } }).workspace = { view };
	t.mock.method(globalThis, 'fetch', async (url: string | URL) => (String(url).endsWith('/package.json') ? registryAnswer('1.3.0') : new Response('export default 1;\n')));
	const inner = hidden as unknown as { resolveDeps(): Promise<unknown>; settleDeps(pending: unknown, confirmed: Map<string, number> | null, scope: object): Promise<boolean> };
	const pending = await inner.resolveDeps();
	assert.equal(
		await inner.settleDeps(
			pending,
			new Map([
				['apps/daybook-ui/package.json', 0],
				[lock, 0],
			]),
			{}
		),
		true
	);
	assert.equal(view.version(lock), 1, 'the build wrote the lock file');
	hidden.dispose();
	return { view: view as unknown as IWorkspaceFileSystem, lock };
}

test("the build's lock write counts as making the file only when the resolve proved it absent: one the view does not list (its tree not loaded) but can read is not made by the build, so a stamp without it does not cover the write", async (t) => {
	const stored = `${JSON.stringify({ 'is-odd': '3.0.1', 'is-odd#range': '^3' }, null, '\t')}\n`;
	const { view, lock } = await settledOverUnlistedView(t, 'lock-not-listed', async () => stored);
	assert.equal(isBuildWrite(view, lock, undefined, 1), false, 'a stamp that did not list the file does not cover the write');
	assert.equal(isBuildWrite(view, lock, 0, 1), true, 'a stamp that saw the file at the version written over does');
});

test('a lock file whose read fails for any reason but not-found is not taken as made by the build, so the approval asks again rather than covering the write; a not-found answer is', async (t) => {
	const failed = await settledOverUnlistedView(t, 'lock-read-fails', async () => {
		throw new Error('connection lost');
	});
	assert.equal(isBuildWrite(failed.view, failed.lock, undefined, 1), false, 'a failed read proves nothing, so a stamp without the file does not cover the write');
	const missing = await settledOverUnlistedView(t, 'lock-not-found', async () => {
		throw new Error('File not found: .projects/.appdev/daybook-ui/rr-lock.json');
	});
	assert.equal(isBuildWrite(missing.view, missing.lock, undefined, 1), true, 'a not-found answer proves the build made the file');
});

test('a registry that never answers holds neither the boot card nor the build: at 10 s the read is aborted, the card shows, and the build resolves again after the approval', async (t) => {
	// step: the first registry read never answers until it is aborted; later reads answer
	const aborted: string[] = [];
	let reads = 0;
	const { cards, events, hidden, inner } = await lockSettling(t, 'registry-hangs', async () => 'approve', {
		registry: (signal) => {
			reads += 1;
			if (reads > 1) return Promise.resolve(registryAnswer('1.3.0'));
			return new Promise<Response>((_resolve, reject) => {
				signal?.addEventListener('abort', () => {
					aborted.push(String(signal.reason));
					reject(signal.reason);
				});
			});
		},
	});
	t.mock.timers.enable({ apis: ['setTimeout'] });
	let ended = false;
	const build = inner.queueBuild().finally(() => (ended = true));
	// step: the clock moves a second at a time; nothing else ends the hung read
	for (let i = 0; i < 60 && !ended; i++) {
		await new Promise((resolve) => setImmediate(resolve));
		t.mock.timers.tick(1_000);
	}
	assert.ok(ended, 'the build ended');
	await build;
	assert.deepEqual(aborted, ['Error: the registry did not answer within 10 s'], 'the hung read was aborted');
	assert.deepEqual(events, ['registry', 'card', 'registry'], 'the card showed, then the build resolved after the approval');
	assert.equal(cards.length, 1);
	assert.deepEqual(settledDeps(hidden), ['left-pad']);
	hidden.dispose();
});

test('with nobody to ask, or a held builder with no approval to ask, a build reads nothing from the registry; with no card to show (Auto) it reads it after the approval and still saves the lock file as approved', async (t) => {
	// step: no chat to ask in: the boot approval refuses, and nothing was resolved for it
	const unasked = await lockSettling(t, 'no-chat', async () => 'approve', { noChat: true });
	await unasked.inner.queueBuild();
	assert.deepEqual(unasked.events, [], 'no registry read with nobody to ask');
	assert.deepEqual(settledDeps(unasked.hidden), []);
	unasked.hidden.dispose();

	// step: a held builder restored with no hold in memory: it builds nothing and says so, and reads nothing
	const held = await lockSettling(t, 'held-no-record', async () => 'approve');
	const restored = builderSession(storeClient(), 'daybook', 'daybook-ui', 'Daybook', { byFolder: true });
	const statuses: WatchStatus[] = [];
	restored.subscribeWatch((status) => void statuses.push(status));
	const restoredInner = restored as unknown as SessionInner;
	restoredInner.monaco = {};
	restoredInner.previewWindow = fakePreview().win;
	await restoredInner.queueBuild();
	assert.deepEqual(statuses[statuses.length - 1], { state: 'error', reason: HELD_MESSAGE });
	assert.deepEqual(held.events, [], 'no registry read for a held builder');
	restored.dispose();
	held.hidden.dispose();

	// step: Auto shows no card: the build resolves after the approval, writes the lock file as approved, and a later approval asks nothing
	const auto = await lockSettling(t, 'auto-no-card', async () => 'approve', { mode: 'auto' });
	await auto.inner.queueBuild();
	await auto.confirm();
	assert.deepEqual(auto.events, ['registry'], 'no card, one registry read');
	assert.match(String(await auto.ws.view.read('apps/daybook-ui/rr-lock.json')), /"left-pad": "1\.3\.0"/);
	assert.deepEqual(settledDeps(auto.hidden), ['left-pad']);
	auto.hidden.dispose();
});

test("a first build that settles a dependency asks the folder's boot approval once: the lock file it writes after the approval is part of what was approved, so neither its next pass nor a later check asks again", async (t) => {
	const { cards, hidden, inner, confirm, ws } = await lockSettling(t, 'one-card', async () => 'approve');
	await inner.queueBuild();
	assert.equal(cards.length, 1, 'one card for the build and the versions it settled');
	assert.deepEqual(settledDeps(hidden), ['left-pad']);
	assert.match(String(await ws.view.read('apps/daybook-ui/rr-lock.json')), /"left-pad": "1\.3\.0"/, 'the settled version was saved after the approval');
	await confirm();
	assert.equal(cards.length, 1, 'a later approval of the folder sees the lock write as approved');
	hidden.dispose();
});

test("a user's own save between the dependency resolve and the boot approval still asks again: two cards, none for the lock file written after the approval", async (t) => {
	const { cards, hidden, inner, confirm } = await lockSettling(t, 'save-during-card', async (card, ws) => {
		if (card === 1) await ws.view.write('apps/daybook-ui/src/List.tsx', 'export default 2;\n', 'editor');
		return 'approve';
	});
	await inner.queueBuild();
	await confirm();
	assert.equal(cards.length, 2, "the user's save asked again; the lock file did not");
	assert.deepEqual(settledDeps(hidden), ['left-pad']);
	hidden.dispose();
});

/** A lock map the agent writes: left-pad's range settled to a version of its choosing. */
const AGENT_LOCK = `${JSON.stringify({ 'left-pad': '9.9.9', 'left-pad#range': '^1' }, null, '\t')}\n`;

test("the agent's write to the lock file after the build's own write asks the boot approval again", async (t) => {
	const { cards, hidden, inner, confirm, ws } = await lockSettling(t, 'agent-lock-after', async () => 'approve');
	await inner.queueBuild();
	assert.equal(cards.length, 1);
	await ws.view.write('apps/daybook-ui/rr-lock.json', AGENT_LOCK, AGENT_ORIGIN);
	await confirm();
	assert.equal(cards.length, 2, "the agent's lock write is not the build's");
	hidden.dispose();
});

test("the agent's write to the lock file between the resolve and the approval asks again, and the build writes nothing from the old resolve: it settles from the agent's lock map once that is approved", async (t) => {
	const { cards, hidden, inner, confirm, ws } = await lockSettling(t, 'agent-lock-during', async (card, view) => {
		if (card === 1) await view.view.write('apps/daybook-ui/rr-lock.json', AGENT_LOCK, AGENT_ORIGIN);
		return 'approve';
	});
	await inner.queueBuild();
	await confirm();
	assert.equal(cards.length, 2, "the agent's lock write asked again");
	assert.equal(String(await ws.view.read('apps/daybook-ui/rr-lock.json')), AGENT_LOCK, 'the old resolve wrote nothing over it');
	const entries = (hidden as unknown as { deps: { entries: ReadonlyMap<string, string> } }).deps.entries;
	assert.match(entries.get('left-pad') ?? '', /left-pad@9\.9\.9/, 'the approved lock map is what the build settled from');
	hidden.dispose();
});

test("the build's lock write is approved for its own app only: the agent's first lock write in another app, or in a folder that differs only in letter case, asks again", async (t) => {
	const { cards, hidden, inner, ws, approvals } = await lockSettling(t, 'lock-other-app', async () => 'approve');
	await inner.queueBuild();
	assert.equal(cards.length, 1);
	// step: the build made daybook-ui's lock file; each other folder is approved, then gets its first lock write from the agent
	for (const folder of ['apps/other-ui', 'apps/Daybook-ui']) {
		await ws.view.write(`${folder}/src/App.tsx`, 'export default 1;\n', 'editor');
		const before = cards.length;
		await approvals.confirmBoot('check_app', 'other', folder);
		assert.equal(cards.length, before + 1, `${folder} is asked for once`);
		await ws.view.write(`${folder}/rr-lock.json`, AGENT_LOCK, AGENT_ORIGIN);
		await approvals.confirmBoot('check_app', 'other', folder);
		assert.equal(cards.length, before + 2, `the agent's lock write in ${folder} asks again`);
	}
	hidden.dispose();
});

test("a folder's Monaco models are lent only within one workspace: another team's same-named folder waits until that team's session lets go", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const models = new Map<string, object>();
	const monaco = {
		Uri: { parse: (text: string) => ({ toString: () => text }) },
		editor: {
			getModel: (uri: { toString(): string }) => models.get(uri.toString()) ?? null,
			createModel: (text: string, _language: string, uri: { toString(): string }) => {
				const model = { uri, getValue: () => text, setValue: () => undefined, onDidChangeContent: () => ({ dispose: () => undefined }), dispose: () => void models.delete(uri.toString()) };
				models.set(uri.toString(), model);
				return model;
			},
		},
	};
	const wire = (session: WebDevSession): object => {
		(session as unknown as { monaco: unknown }).monaco = monaco;
		return (session as unknown as { wireModel(path: string, text: string): object }).wireModel('src/App.tsx', 'export default 1;');
	};
	await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'models-a' } });
	const teamA = new WebDevSession(client, 'daybook', 'daybook-ui', 'Daybook', { hidden: true, adoptExternalChanges: false });
	wire(teamA);
	await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'models-b' } });
	const teamB = new WebDevSession(client, 'daybook', 'daybook-ui', 'Daybook');
	assert.throws(() => wire(teamB), /still open in another team's preview/);
	teamA.dispose();
	assert.ok(wire(teamB), "once team A's session let go, team B wires its own model");
	teamB.dispose();
	assert.equal(models.size, 0);
});

test('Ctrl+S on an untitled pipeline opens the Save As of the canvas on screen, not that of a split behind another tab; with none on screen, the newest', () => {
	const opened: string[] = [];
	let backShown = false;
	const front = registerUntitledSave('Untitled-9.pipe', () => void opened.push('front'));
	const back = registerUntitledSave(
		'Untitled-9.pipe',
		() => void opened.push('back'),
		() => backShown
	);
	assert.equal(saveUntitledCanvas('Untitled-9.pipe'), true);
	backShown = true;
	saveUntitledCanvas('Untitled-9.pipe');
	assert.deepEqual(opened, ['front', 'back']);
	front();
	backShown = false;
	saveUntitledCanvas('Untitled-9.pipe');
	assert.deepEqual(opened, ['front', 'back', 'back'], 'no canvas on screen: the newest');
	back();
	assert.equal(saveUntitledCanvas('Untitled-9.pipe'), false);
});
