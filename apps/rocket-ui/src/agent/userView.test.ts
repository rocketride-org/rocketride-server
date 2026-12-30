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
//
// The builder session cases that wait up to 2 s for a build on the real clock run under
// rocket-ui:test-full, from userView.full.test.ts.

import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { ConnectionManager, Documents, type ChatAskAnswer, type ChatAskCard, type ChatAsking, type LayoutNode, type RocketRideClient } from 'shell';
import type { WatchStatus } from 'shared/tools/appdev';
import { findAgentHost, grantsFrom, setAgentHost, type ApprovalPrefs, type BootApproval } from 'shared/modules/agent/host';
import { Approvals } from 'shared/modules/agent/toolkits/approval';
import { AGENT_ORIGIN, isBuildWrite } from 'shared/modules/agent/toolkits/filesystem';
import type { IWorkspaceFileSystem } from 'shared/modules/vfs/vfsTypes';
import { APPROVAL_SETTING_KEYS } from 'shared/tools/toolSettings';
import { registerUntitledSave, saveUntitledCanvas } from '../surfaces/pipelines/canvasDocument';
import { builderDocKey, parseBuilderDocKey, pickStoredApp, type StoredApp } from '../surfaces/preview/session/appStore';
import type { AtaEngine } from '../surfaces/preview/session/ata';
import { createDocs, destroyDocs } from '../docs';
import { setStage, stageOf } from '../surfaces/mode/stagePlace';
import { appModelUri, builderSession, findAgentOpenedSession, findDevSession, HELD_MESSAGE, holdAgentOpenedBuilder, WebDevSession } from '../surfaces/preview/session/devSession';
import { documentApprovalSlot, type ApprovalSlot, type SavedApproval } from '../surfaces/preview/session/savedApproval';
import { createWorkspace, storePathToVirtual, toScopedStorePath, type Workspace } from '../surfaces/workspace/vfs/workspace';
import { createRocketAgentHost, feedApprovalSettings } from './agentHost';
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

	// step: an app's own pipeline takes the canvas the Files explorer opens, on Builder's stage too
	const staged = chatAlone();
	setStage(true, staged.docs.getState().groups[staged.chatGroup]!.editorIds[0]);
	try {
		await showBeside(staged.docs, { kind: 'pipeline', path: 'apps/daybook-ui/pipelines/ask.pipe' }, 'c1');
		assert.equal(stageOf(staged.docs.getState()).beside?.uri, '../apps/daybook-ui/pipelines/ask.pipe');
	} finally {
		setStage(false, undefined);
	}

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
		return bootAnswer();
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
	assert.deepEqual(statuses[statuses.length - 1], { state: 'held', reason: HELD_MESSAGE });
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
	loadTree(): Promise<boolean>;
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
function mountForTypes(client: RocketRideClient, opts: { byFolder: boolean; saved?: ApprovalSlot }): { session: WebDevSession; inner: AtaInner; queued: Array<[string, string]>; spy: AtaSpy } {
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
	const release = holdAgentOpenedBuilder(ws.view, 'daybook-ui', async () => {
		asked.push('boot');
		return bootAnswer();
	});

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
	hidden.confirmNextBuild(async () => bootAnswer());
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
	hidden.confirmNextBuild(async () => bootAnswer());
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
async function lockSettling(t: TestContext, teamId: string, answer: (card: number, ws: Awaited<ReturnType<typeof createWorkspace>>) => Promise<'approve'>, opts: { noChat?: boolean; mode?: ApprovalPrefs['mode']; registry?: (signal: AbortSignal | undefined) => Promise<Response> } = {}): Promise<{ cards: string[]; events: string[]; hidden: WebDevSession; inner: ChangeInner; confirm: () => Promise<BootApproval>; ws: Awaited<ReturnType<typeof createWorkspace>>; approvals: Approvals }> {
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
	const confirm = (): Promise<BootApproval> => approvals.confirmBoot('check_app', 'daybook', 'apps/daybook-ui');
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
	assert.deepEqual(statuses[statuses.length - 1], { state: 'held', reason: HELD_MESSAGE });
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

/** What the folder's boot approval answers once the turn that opened the builder has ended (run.ts SHOWN_BUILDER_ENDED). */
const TURN_ENDED = 'The turn that opened this App Builder has ended, so it runs no newer code of the app.';

/** What a build from the files that read this folder (it has no descriptor) ends with. */
const NO_DESCRIPTOR = /has no src\/AppDescriptor\.ts/;

/** One session of the agent's builder of daybook-ui, with Monaco and the preview shell stood in. */
interface MountedBuilder {
	session: WebDevSession;
	inner: ChangeInner;
	last(): WatchStatus;
}

/** The page's approval mode as setApprovalMode last set it; Ask until a test sets it. */
let approvalMode: ApprovalPrefs['mode'] = 'ask';

/** Sets the page's approval settings to Auto or Ask, as the chat's switch sets them for every chat. */
function setApprovalMode(mode: ApprovalPrefs['mode']): void {
	approvalMode = mode;
	feedApprovalSettings(mode === 'auto' ? { [APPROVAL_SETTING_KEYS.mode]: 'auto' } : {}, () => undefined);
}

/**
 * What a stand-in for the folder's boot approval (Approvals.confirmBoot) answers when it approves, as the real
 * one would: in Auto the settings let it through with no card, in Ask the user answered its card.
 */
function bootAnswer(): BootApproval {
	return approvalMode === 'auto' ? 'settings' : 'asked';
}

/**
 * The agent's builder of daybook-ui (src/App.tsx written by the agent), held by a show_view whose boot approval
 * records each ask in `asked`, answers while `turn.live` and refuses with TURN_ENDED once the turn ended. The
 * approval settings start in `mode` (Auto or Ask, as the chat's switch sets them for every chat) and go back to
 * Ask when the test ends. mount() makes a session of the builder; reads() counts every session's reads of the files.
 */
async function agentsBuilder(t: TestContext, teamId: string, mode: ApprovalPrefs['mode']): Promise<{ ws: Workspace; turn: { live: boolean }; asked: string[]; release: () => void; mount(): MountedBuilder; reads(): number; setMode(mode: ApprovalPrefs['mode']): void }> {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId } });
	// step: the view's first walk of the stand-in store would drop what the view listed before it, so it walks first
	await ws.view.stat('apps');
	await ws.view.write('apps/daybook-ui/src/App.tsx', 'export default 1;\n', AGENT_ORIGIN);
	setAgentHost(createRocketAgentHost(client, ws, () => {}));
	setApprovalMode(mode);
	t.after(() => setApprovalMode('ask'));
	const turn = { live: true };
	const asked: string[] = [];
	const release = holdAgentOpenedBuilder(ws.view, 'daybook-ui', async () => {
		asked.push('boot');
		if (!turn.live) throw new Error(TURN_ENDED);
		return bootAnswer();
	});
	let reads = 0;
	const mount = (): MountedBuilder => {
		const session = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', { byFolder: true });
		const statuses: WatchStatus[] = [];
		session.subscribeWatch((status) => void statuses.push(status));
		const inner = session as unknown as ChangeInner;
		inner.monaco = {};
		inner.readSources = async () => {
			reads += 1;
			return new Map();
		};
		return { session, inner, last: () => statuses[statuses.length - 1]! };
	};
	return { ws, turn, asked, release, mount, reads: () => reads, setMode: setApprovalMode };
}

/** Writes a file of apps/daybook-ui as `origin`, announces it to the session as the bus does, and lets what follows the announcement run. */
async function writeAnnounced(ws: Workspace, mounted: MountedBuilder, path: string, text: string, origin: string): Promise<void> {
	await ws.view.write(`apps/daybook-ui/${path}`, text, origin);
	mounted.inner.onFsChange(daybookStorePath(path), origin);
	for (let i = 0; i < 20; i++) await new Promise((resolve) => setTimeout(resolve, 1));
}

test("A: a re-scan's new session of the agent's builder whose files are exactly those of the folder's approved build links that build at its next build from the files, with nothing asked, after the turn ended too; one file changed asks as before", async (t) => {
	const b = await agentsBuilder(t, 'remount-same', 'ask');
	const first = b.mount();
	await first.session.attachPreview(fakePreview().win);
	assert.deepEqual([b.asked.length, b.reads()], [1, 1], 'the first build asked, then read the files');
	first.session.dispose();
	b.turn.live = false;

	// step: the new session's attach links the approved build; its next build from the files (a requeued pass, show_view's rebuild) finds nothing new
	const same = b.mount();
	await same.session.attachPreview(fakePreview().win);
	await same.session.rebuild();
	assert.deepEqual([b.asked.length, b.reads()], [1, 1], 'nothing asked and nothing read: the approved build was linked');
	assert.match(JSON.stringify(same.last()), NO_DESCRIPTOR);
	assert.equal(same.session.awaitingApproval, false);
	same.session.dispose();

	// step: one file changed since the approved build: the build asks, the ended turn refuses, nothing is read
	await b.ws.view.write('apps/daybook-ui/src/App.tsx', 'export default 2;\n', AGENT_ORIGIN);
	const changed = b.mount();
	await changed.session.attachPreview(fakePreview().win);
	await changed.session.rebuild();
	assert.deepEqual([b.asked.length, b.reads()], [2, 1]);
	assert.deepEqual(changed.last(), { state: 'error', reason: TURN_ENDED });
	assert.equal(changed.session.agentOpened, true);
	changed.session.dispose();
	b.release();
});

test('an idle preview is unloaded only while nothing needs it; a change made meanwhile waits, and the next preview gets the approved build with nothing asked', async (t) => {
	const b = await agentsBuilder(t, 'unload', 'ask');
	const { session, inner } = b.mount();
	const { win } = fakePreview();
	await session.attachPreview(win);
	// step: the app is up: node links no app, so the end of its build is stood in
	const up = session as unknown as { loadedDocument: unknown; watchStatus: WatchStatus };
	assert.equal(session.unloadPreview(win), false, 'no build of it is shown');
	up.loadedDocument = win.document;
	up.watchStatus = { state: 'building' };
	assert.equal(session.unloadPreview(win), false, 'a build runs');
	up.watchStatus = { state: 'ok' };
	const release = session.borrowPreview();
	assert.equal(session.unloadPreview(win), false, 'a check has it');
	release();
	assert.equal(session.unloadPreview(fakePreview().win), false, 'the debug tab has the app');
	assert.equal(session.unloadPreview(win), true);
	assert.equal(session.previewAttached, false, 'a check boots its own');

	await writeAnnounced(b.ws, { session, inner, last: () => session.watch }, 'src/App.tsx', 'export default 2;\n', AGENT_ORIGIN);
	assert.equal(session.hasUnbuiltChanges, true);
	const again = fakePreview().win;
	await session.attachPreview(again);
	assert.deepEqual([b.asked.length, b.reads(), session.hasUnbuiltChanges], [1, 1, true]);
	up.loadedDocument = again.document;
	up.watchStatus = { state: 'ok' };
	assert.equal(session.unloadPreview(again), false, 'changes wait for an approval');
	session.dispose();
	b.release();
});

/** The agent's builder in Auto: the first build is approved by the turn, then the agent writes src/App.tsx again while the turn is live. */
async function autoLateWrite(t: TestContext, teamId: string): Promise<{ b: Awaited<ReturnType<typeof agentsBuilder>>; s: MountedBuilder }> {
	const b = await agentsBuilder(t, teamId, 'auto');
	const s = b.mount();
	await s.session.attachPreview(fakePreview().win);
	assert.deepEqual([b.asked.length, b.reads()], [1, 1]);
	await writeAnnounced(b.ws, s, 'src/App.tsx', 'export default 2;\n', AGENT_ORIGIN);
	return { b, s };
}

test("B: in Auto, the agent's late write of the same turn is built after the turn ended, with nothing asked, while its builder stays open and the chat stays in Auto", async (t) => {
	const { b, s } = await autoLateWrite(t, 'auto-late-write');
	b.turn.live = false;
	await s.session.rebuild();
	assert.equal(b.reads(), 2, 'the build read the files');
	assert.match(JSON.stringify(s.last()), NO_DESCRIPTOR);
	assert.equal(s.session.awaitingApproval, false);
	s.session.dispose();
	b.release();
});

test('B: once the chat left Auto, the late write is held as before: the build asks, the ended turn refuses, nothing is read', async (t) => {
	const { b, s } = await autoLateWrite(t, 'auto-then-ask');
	b.turn.live = false;
	b.setMode('ask');
	await s.session.rebuild();
	assert.equal(b.reads(), 1);
	assert.deepEqual(s.last(), { state: 'error', reason: TURN_ENDED });
	s.session.dispose();
	b.release();
});

test("B: Ask with the appUse grant on ends the standing approval too: the grant never covers the agent's code, so the build asks, the ended turn refuses, nothing is read", async (t) => {
	const { b, s } = await autoLateWrite(t, 'auto-then-ask-appuse');
	b.turn.live = false;
	const asked = b.asked.length;
	feedApprovalSettings({ [APPROVAL_SETTING_KEYS.appUse]: true }, () => undefined);
	await s.session.rebuild();
	assert.equal(b.asked.length, asked + 1, 'the build asked the boot approval again');
	assert.equal(b.reads(), 1, 'nothing was read');
	assert.deepEqual(s.last(), { state: 'error', reason: TURN_ENDED });
	s.session.dispose();
	b.release();
});

test("B: a change another writer made (the user's save) is not covered, even with the agent's write after it in the same turn: held as before", async (t) => {
	const b = await agentsBuilder(t, 'auto-other-origin', 'auto');
	const s = b.mount();
	await s.session.attachPreview(fakePreview().win);
	await writeAnnounced(b.ws, s, 'src/App.tsx', 'export default 2;\n', 'editor');
	await writeAnnounced(b.ws, s, 'src/util.ts', 'export const x = 1;\n', AGENT_ORIGIN);
	b.turn.live = false;
	await s.session.rebuild();
	assert.equal(b.reads(), 1, 'nothing was read');
	assert.deepEqual(s.last(), { state: 'error', reason: TURN_ENDED });
	s.session.dispose();
	b.release();
});

test("B: once the chat left Auto, the build Auto let run is not linked again with nothing asked: a split's new session and a preview reload ask, the ended turn refuses; back in Auto it is linked again", async (t) => {
	const b = await agentsBuilder(t, 'auto-relink-ask', 'auto');
	const first = b.mount();
	await first.session.attachPreview(fakePreview().win);
	assert.deepEqual([b.asked.length, b.reads()], [1, 1], 'Auto let the first build read the files');
	b.setMode('ask');
	b.turn.live = false;
	// step: a split's new session of the folder, files unchanged
	const split = b.mount();
	await split.session.attachPreview(fakePreview().win);
	assert.deepEqual([b.asked.length, b.reads()], [2, 1], "the split asked instead of linking Auto's build; nothing read");
	assert.deepEqual(split.last(), { state: 'error', reason: TURN_ENDED });
	split.session.dispose();
	// step: the first session's preview reloads
	await first.session.attachPreview(fakePreview().win);
	assert.deepEqual([b.asked.length, b.reads()], [3, 1], 'the preview reload asked too; nothing read');
	assert.deepEqual(first.last(), { state: 'error', reason: TURN_ENDED });
	first.session.dispose();
	// step: back in Auto, a new session links the same approved build with nothing asked
	b.setMode('auto');
	const again = b.mount();
	await again.session.attachPreview(fakePreview().win);
	assert.deepEqual([b.asked.length, b.reads()], [3, 1], 'linked with nothing asked or read');
	assert.match(JSON.stringify(again.last()), NO_DESCRIPTOR);
	again.session.dispose();
	b.release();
});

test('B: once the builder document the agent opened has closed, the late write is held as before: with no approval to ask it waits for Reload preview', async (t) => {
	const { b, s } = await autoLateWrite(t, 'auto-closed');
	b.turn.live = false;
	b.release();
	await s.session.rebuild();
	assert.equal(b.reads(), 1, 'nothing was read');
	assert.deepEqual(s.last(), { state: 'held', reason: HELD_MESSAGE });
	s.session.dispose();
});

for (const mode of ['ask', 'auto'] as const) {
	test(`${mode}: an early open is refused off the stage; on it the app opens held with nothing asked, a check that starts before its preview is up waits for that preview, and only its approval builds the app`, async (t) => {
		const client = storeClient();
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
		const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: `early-${mode}` } });
		await ws.view.stat('apps');
		await ws.view.write('apps/daybook-ui/src/App.tsx', 'export default 1;\n', AGENT_ORIGIN);
		const host = createRocketAgentHost(client, ws, () => {});
		setAgentHost(host);
		setApprovalMode(mode);
		const docs = createDocs(null as never);
		t.after(() => (setApprovalMode('ask'), setStage(false, undefined), destroyDocs()));
		docs.openStaticDocument(CHAT, 'Chat');
		const asked = new Set<string>();
		const answer = (who: string) => async (): Promise<BootApproval> => (asked.add(who), bootAnswer());
		const early = { conversationId: 'c1', early: true, confirmBuild: answer('open') };
		await assert.rejects(host.showView!(DAYBOOK, early), /no room beside the chat/);
		assert.equal(docs.getState().documents[BUILDER], undefined);

		setStage(true, docs.getState().groups[docs.getState().activeGroupId]!.editorIds[0]);
		const opened = host.showView!(DAYBOOK, early);
		await new Promise((resolve) => setTimeout(resolve, 0));
		const leasing = host.leasePreview(DAYBOOK.app);
		const session = builderSession(client, 'daybook', 'daybook-ui', 'Daybook', { byFolder: true });
		const inner = session as unknown as ChangeInner;
		inner.monaco = {};
		let reads = 0;
		inner.readSources = async () => ((reads += 1), new Map());
		await session.attachPreview(fakePreview().win);
		await opened;
		assert.deepEqual([[...asked], reads, session.watch.state], [[], 0, 'held']);

		const lease = await leasing;
		assert.ok(lease.ok, 'the check got the preview the user watches');
		await lease.session.rebuild(answer('check'));
		await session.settled({ limitMs: 2_000 });
		assert.deepEqual([[...asked], reads], [['check'], 1]);
		lease.release();
		session.dispose();
	});
}

test("C: a builder waiting for the person's Reload preview reports the watch state 'held', not an error; a refused approval and a failed build still report 'error'", async (t) => {
	const b = await agentsBuilder(t, 'held-state', 'ask');
	b.release();
	// step: no approval to ask (the hold is gone, as after a page reload): it waits for Reload preview
	const waiting = b.mount();
	await waiting.session.attachPreview(fakePreview().win);
	assert.deepEqual(waiting.last(), { state: 'held', reason: HELD_MESSAGE });
	assert.equal(waiting.session.awaitingApproval, true, 'the preview area keeps the message and Reload preview');
	waiting.session.dispose();

	// step: a refused approval
	const refuse = holdAgentOpenedBuilder(b.ws.view, 'daybook-ui', async () => {
		throw new Error('The user declined');
	});
	const refused = b.mount();
	await refused.session.attachPreview(fakePreview().win);
	assert.deepEqual(refused.last(), { state: 'error', reason: 'The user declined' });
	refused.session.dispose();
	refuse();

	// step: an approved build that fails (this folder has no descriptor)
	const approve = holdAgentOpenedBuilder(b.ws.view, 'daybook-ui', async () => bootAnswer());
	const failed = b.mount();
	await failed.session.attachPreview(fakePreview().win);
	assert.equal(failed.last().state, 'error');
	assert.match(JSON.stringify(failed.last()), NO_DESCRIPTOR);
	failed.session.dispose();
	approve();
});

/** One session of the agent's builder of daybook-ui over a page's Documents, with its approval slot, Monaco and the preview shell stood in. */
interface SavedMount {
	session: WebDevSession;
	inner: AtaInner;
	/** Resolves with the approval kept, at the slot's next write. */
	written(): Promise<SavedApproval | null>;
	last(): WatchStatus;
}

/**
 * The agent's builder of daybook-ui (src/App.tsx, package.json and README.md) with its document in a page's
 * Documents whose workspace state outlives the page: reload() writes it, tears the page down and makes a new
 * Documents from it, as a page reload restores the tabs. mount() makes a session of the builder over the page
 * now, with the folder's files read into its models as open() reads them; reads() counts its reads of the files.
 * With `mode`, the page has an agent host whose approval settings start in it and go back to Ask when the test ends.
 */
async function savedBuilder(t: TestContext, teamId: string, mode?: ApprovalPrefs['mode']): Promise<{ ws: Workspace; mount(): Promise<SavedMount>; reload(): void; docs(): Documents; reads(): number }> {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId } });
	if (mode !== undefined) {
		setAgentHost(createRocketAgentHost(client, ws, () => {}));
		setApprovalMode(mode);
		t.after(() => setApprovalMode('ask'));
	}
	// step: the view's first walk of the stand-in store would drop what the view listed before it, so it walks first
	await ws.view.stat('apps');
	await ws.view.write('apps/daybook-ui/src/App.tsx', 'export default 1;\n', AGENT_ORIGIN);
	await ws.view.write('apps/daybook-ui/package.json', '{ "name": "daybook" }\n', AGENT_ORIGIN);
	await ws.view.write('apps/daybook-ui/README.md', '# Daybook\n', AGENT_ORIGIN);
	let appState: Record<string, unknown> = {};
	const binding = { get appState() { return appState; }, updateAppState: (update: (prev: Record<string, unknown>) => Record<string, unknown>) => void (appState = update(appState)) };
	let page = new Documents(null, binding);
	page.openStaticDocument(BUILDER, 'Daybook');
	let reads = 0;
	const mount = async (): Promise<SavedMount> => {
		const kept = documentApprovalSlot(page, BUILDER);
		let wake: (() => void) | null = null;
		const saved: ApprovalSlot = {
			read: () => kept.read(),
			write: (approval) => {
				kept.write(approval);
				wake?.();
			},
		};
		const { session, inner } = mountForTypes(client, { byFolder: true, saved });
		const statuses: WatchStatus[] = [];
		session.subscribeWatch((status) => void statuses.push(status));
		inner.previewWindow = fakePreview().win;
		inner.readSources = async () => {
			reads += 1;
			return new Map();
		};
		for (const path of ['src/App.tsx', 'package.json', 'README.md']) inner.wireModel(path, String(await ws.view.read(`apps/daybook-ui/${path}`)));
		return { session, inner, written: () => new Promise((resolve) => void (wake = () => resolve(kept.read()))), last: () => statuses[statuses.length - 1]! };
	};
	const reload = (): void => {
		page.flushPersistence();
		page.destroy();
		page = new Documents(null, binding);
	};
	return { ws, mount, reload, docs: () => page, reads: () => reads };
}

/** A builder the user approved with Approve and run, whose approval was kept with its document, then the page reloaded; with `mode` as savedBuilder takes it. */
async function userApprovedThenReloaded(t: TestContext, teamId: string, mode?: ApprovalPrefs['mode']): Promise<{ b: Awaited<ReturnType<typeof savedBuilder>> }> {
	const b = await savedBuilder(t, teamId, mode);
	const first = await b.mount();
	await first.inner.queueBuild();
	assert.deepEqual(first.last(), { state: 'held', reason: HELD_MESSAGE }, 'never approved: held, nothing read');
	assert.equal(b.reads(), 0);
	const kept = first.written();
	first.session.approveByUser();
	await first.inner.queueBuild();
	assert.equal(b.reads(), 1, "the user's approval built the files");
	assert.equal((await kept)?.by, 'user', 'and kept them as the user approved them');
	first.session.dispose();
	b.reload();
	return { b };
}

test("a builder the user approved is restored running after a page reload: its first build reads the files with nothing asked, and it is the user's builder again, holding only the agent's next write", async (t) => {
	const { b } = await userApprovedThenReloaded(t, 'saved-user');
	const restored = await b.mount();
	await restored.inner.queueBuild();
	assert.equal(b.reads(), 2, 'the restored builder built the files');
	assert.match(JSON.stringify(restored.last()), NO_DESCRIPTOR);
	assert.deepEqual([restored.session.agentOpened, restored.session.adoptsExternalChanges, restored.session.awaitingApproval], [false, true, false]);
	// step: as after the user's approval in memory: the agent's next write is held for the user's Approve and run
	await writeAndAdopt(b.ws, restored.inner, 'src/App.tsx', 'export default 2;\n', AGENT_ORIGIN);
	assert.equal(restored.session.holdsAgentChanges, true);
	restored.session.dispose();
	b.docs().destroy();
});

test("a builder a live turn's boot approval let build is restored running after a page reload with no hold in memory: nothing is asked, it stays the agent's held builder, and the agent's next write waits for a new approval", async (t) => {
	const b = await savedBuilder(t, 'saved-chat');
	const asked: string[] = [];
	const release = holdAgentOpenedBuilder(b.ws.view, 'daybook-ui', async () => {
		asked.push('boot');
		return bootAnswer();
	});
	const first = await b.mount();
	const kept = first.written();
	await first.inner.queueBuild();
	assert.deepEqual([asked.length, b.reads()], [1, 1], "the turn's approval was asked, then the files read");
	assert.equal((await kept)?.by, 'chat');
	first.session.dispose();
	// step: the page reloads: the memory-only hold is gone, the document and its kept approval come back
	release();
	b.reload();
	const restored = await b.mount();
	await restored.inner.queueBuild();
	assert.deepEqual([asked.length, b.reads()], [1, 2], 'nothing asked, the files read');
	assert.deepEqual([restored.session.agentOpened, restored.session.awaitingApproval], [true, false]);
	// step: the agent writes again: with no live turn to ask, the next build waits for the user
	await writeAndAdopt(b.ws, restored.inner, 'src/App.tsx', 'export default 2;\n', AGENT_ORIGIN);
	await restored.session.rebuild();
	assert.equal(b.reads(), 2, 'nothing read');
	assert.deepEqual(restored.last(), { state: 'held', reason: HELD_MESSAGE });
	restored.session.dispose();
	b.docs().destroy();
});

/**
 * A builder whose first build a live turn's boot approval let read the files, with the settings in `mode`: in Auto
 * they let it through with no card, in Ask the user answered its card. Then the editor area goes (the turn's hold
 * with it, as at a page reload or a team switch) and the page reloads. `by` is how the approval was kept.
 */
async function turnApprovedThenReloaded(t: TestContext, teamId: string, mode: ApprovalPrefs['mode']): Promise<{ b: Awaited<ReturnType<typeof savedBuilder>>; by: SavedApproval['by'] | undefined }> {
	const b = await savedBuilder(t, teamId, mode);
	const release = holdAgentOpenedBuilder(b.ws.view, 'daybook-ui', async () => bootAnswer());
	const first = await b.mount();
	const kept = first.written();
	await first.inner.queueBuild();
	assert.equal(b.reads(), 1, "the turn's approval let the first build read the files");
	const by = (await kept)?.by;
	first.session.dispose();
	release();
	b.reload();
	return { b, by };
}

/** A live turn's show_view holding the folder again, whose card records each ask in `asked` and is declined. */
function declinedTurn(b: Awaited<ReturnType<typeof savedBuilder>>): { asked: string[]; release: () => void } {
	const asked: string[] = [];
	const release = holdAgentOpenedBuilder(b.ws.view, 'daybook-ui', async () => {
		asked.push('boot');
		throw new Error('The user declined');
	});
	return { asked, release };
}

/** Mounts a session of the builder and runs its first build. */
async function mountAndBuild(b: Awaited<ReturnType<typeof savedBuilder>>): Promise<SavedMount> {
	const mounted = await b.mount();
	await mounted.inner.queueBuild();
	return mounted;
}

test("an approval Auto let through is not replayed after a reload in Ask: with no live turn the builder waits for the user, a live turn's card is asked, and nothing is read; the approval is ignored, not dropped", async (t) => {
	const { b, by } = await turnApprovedThenReloaded(t, 'saved-auto-ask', 'auto');
	setApprovalMode('ask');
	const waiting = await mountAndBuild(b);
	assert.equal(b.reads(), 1, 'nothing read');
	assert.deepEqual(waiting.last(), { state: 'held', reason: HELD_MESSAGE });
	assert.equal(waiting.session.awaitingApproval, true, 'the preview area offers Approve and run');
	waiting.session.dispose();
	// step: a live turn's show_view holds the folder again: its card is asked, and declined
	const turn = declinedTurn(b);
	const asking = await mountAndBuild(b);
	assert.deepEqual([turn.asked.length, b.reads()], [1, 1], 'the card was asked, nothing read');
	assert.deepEqual(asking.last(), { state: 'error', reason: 'The user declined' });
	asking.session.dispose();
	turn.release();
	assert.equal(by, 'auto', "the approval was kept as Auto's");
	assert.equal(documentApprovalSlot(b.docs(), BUILDER).read()?.by, 'auto', 'and it is still kept');
	b.docs().destroy();
});

test('an approval Auto let through is replayed after a reload while the settings are still Auto: the files are read with nothing asked, and the builder stays the agent\'s held one', async (t) => {
	const { b, by } = await turnApprovedThenReloaded(t, 'saved-auto-auto', 'auto');
	const restored = await mountAndBuild(b);
	assert.equal(b.reads(), 2, 'the restored builder built the files');
	assert.match(JSON.stringify(restored.last()), NO_DESCRIPTOR);
	assert.deepEqual([restored.session.agentOpened, restored.session.awaitingApproval], [true, false]);
	assert.equal(by, 'auto');
	restored.session.dispose();
	b.docs().destroy();
});

test("an approval the user gave by hand is replayed after a reload in Ask: a card they answered, and their own Approve and run", async (t) => {
	const { b, by } = await turnApprovedThenReloaded(t, 'saved-card-ask', 'ask');
	assert.equal(by, 'chat', "kept as the card's answer");
	const card = await mountAndBuild(b);
	assert.equal(b.reads(), 2, 'the card the user answered still counts');
	assert.deepEqual([card.session.agentOpened, card.session.awaitingApproval], [true, false]);
	card.session.dispose();
	b.docs().destroy();

	const { b: user } = await userApprovedThenReloaded(t, 'saved-user-ask', 'ask');
	const mine = await mountAndBuild(user);
	assert.equal(user.reads(), 2, 'their Approve and run still counts');
	assert.equal(mine.session.agentOpened, false, "and it is the user's builder again");
	mine.session.dispose();
	user.docs().destroy();
});

test('a switch from Auto to Ask in a live page ends the approval Auto let through: the next session that would replay it (the editor area back after a team switch) asks, and a switch back to Auto lets the same files run again', async (t) => {
	const b = await savedBuilder(t, 'saved-auto-switch', 'auto');
	const release = holdAgentOpenedBuilder(b.ws.view, 'daybook-ui', async () => bootAnswer());
	const first = await b.mount();
	const kept = first.written();
	await first.inner.queueBuild();
	assert.equal(b.reads(), 1);
	const by = (await kept)?.by;
	// step: the switch; then the editor area goes and comes back (a team switch and back): the hold goes, the document stays
	setApprovalMode('ask');
	first.session.dispose();
	release();
	const turn = declinedTurn(b);
	const asking = await mountAndBuild(b);
	assert.deepEqual([turn.asked.length, b.reads()], [1, 1], 'the card was asked, nothing read');
	asking.session.dispose();
	turn.release();
	// step: back to Auto: the files are still exactly what Auto let run
	setApprovalMode('auto');
	const again = await mountAndBuild(b);
	assert.equal(b.reads(), 2, 'the same files ran again with nothing asked');
	assert.equal(by, 'auto', "the approval was kept as Auto's");
	again.session.dispose();
	b.docs().destroy();
});

test("an approval the user gave by hand survives a switch from Auto to Ask: Approve and run given in Auto, and a card answered in Ask with Auto on and off since, are replayed after a reload in Ask", async (t) => {
	const { b: user } = await userApprovedThenReloaded(t, 'saved-user-switch', 'auto');
	setApprovalMode('ask');
	const mine = await mountAndBuild(user);
	assert.equal(user.reads(), 2, 'Approve and run still counts');
	mine.session.dispose();
	user.docs().destroy();

	const { b, by } = await turnApprovedThenReloaded(t, 'saved-card-switch', 'ask');
	assert.equal(by, 'chat');
	setApprovalMode('auto');
	setApprovalMode('ask');
	const card = await mountAndBuild(b);
	assert.equal(b.reads(), 2, 'the card the user answered still counts');
	card.session.dispose();
	b.docs().destroy();
});

test('a kept approval whose giver this version does not know is no approval: after a reload the build asks, as for files nothing approved, and reads nothing', async (t) => {
	const { b, by } = await turnApprovedThenReloaded(t, 'saved-unknown-by', 'ask');
	assert.equal(by, 'chat');
	const kept = documentApprovalSlot(b.docs(), BUILDER).read();
	assert.ok(kept, 'a card answer was kept');
	// step: the same record with a giver this version has no rule for (a newer page wrote it)
	b.docs().updateContent(BUILDER, { approval: { ...kept, by: 'standing' } });
	const turn = declinedTurn(b);
	const asking = await mountAndBuild(b);
	assert.deepEqual([turn.asked.length, b.reads()], [1, 1], 'the card was asked, nothing read');
	asking.session.dispose();
	turn.release();
	b.docs().destroy();
});

test("an approval Auto gave in a live turn does not hold past a switch to Ask in that turn: the preview's reload shows the boot card, nothing runs until it is answered, a no keeps nothing as the user's, and their yes is kept as theirs", async (t) => {
	const b = await savedBuilder(t, 'saved-auto-cached', 'auto');
	const settings = findAgentHost()?.approvals?.run;
	assert.ok(settings, 'the page has approval settings');
	const cards: string[] = [];
	const answers: Array<(answer: ChatAskAnswer) => void> = [];
	let shown: () => void = () => undefined;
	// step: the turn's real boot approval over the page's settings, whose cards the test answers
	const approvals = new Approvals({
		client: () => null,
		vfs: b.ws.view,
		ask: (card: ChatAskCard): ChatAsking => {
			cards.push(card.title);
			shown();
			return { answer: new Promise<ChatAskAnswer>((resolve) => void answers.push(resolve)), approve: () => undefined };
		},
		settings,
		signal: new AbortController().signal,
	});
	const answer = (card: number, given: ChatAskAnswer): void => {
		const settle = answers[card];
		assert.ok(settle, `card ${card + 1} was asked`);
		settle(given);
	};
	const release = holdAgentOpenedBuilder(b.ws.view, 'daybook-ui', () => approvals.confirmBoot('show_view', 'daybook', 'apps/daybook-ui'));
	// step 1: in Auto the turn's approval lets the first build read the files with no card; it is kept as Auto's
	const s = await b.mount();
	const first = s.written();
	await s.inner.queueBuild();
	assert.deepEqual([cards.length, b.reads(), (await first)?.by], [0, 1, 'auto']);
	/** The preview reloads (step 3) and runs until its build shows a card or settles. */
	const reload = async (): Promise<{ done: Promise<void> }> => {
		const card = new Promise<void>((resolve) => (shown = resolve));
		const done = s.session.attachPreview(fakePreview().win);
		await Promise.race([card, done]);
		return { done };
	};
	// step 2: the switch to Ask; step 3: the preview reloads in the same turn
	setApprovalMode('ask');
	const declined = await reload();
	assert.deepEqual([cards.length, b.reads()], [1, 1], 'the boot card is asked, and nothing ran without it');
	answer(0, 'deny');
	await declined.done;
	assert.equal(b.reads(), 1, 'a no ran nothing');
	assert.equal(documentApprovalSlot(b.docs(), BUILDER).read()?.by, 'auto', "and kept nothing as the user's");
	// step 4: the next reload asks again, and the user approves
	const kept = s.written();
	const approved = await reload();
	assert.deepEqual([cards.length, b.reads()], [2, 1], 'asked again, nothing run yet');
	answer(1, 'approve');
	await approved.done;
	assert.equal(b.reads(), 2, 'their yes built the files');
	assert.equal((await kept)?.by, 'chat', 'and it was kept as their answer');
	s.session.dispose();
	release();
	b.docs().destroy();
});

test('a builder the agent opened that nothing approved is still held after a page reload: it reads nothing and waits for approval', async (t) => {
	const b = await savedBuilder(t, 'saved-none');
	b.reload();
	const restored = await b.mount();
	await restored.inner.queueBuild();
	assert.equal(b.reads(), 0);
	assert.deepEqual(restored.last(), { state: 'held', reason: HELD_MESSAGE });
	assert.deepEqual([restored.session.agentOpened, restored.session.awaitingApproval], [true, true]);
	restored.session.dispose();
	b.docs().destroy();
});

test('an approved builder whose build inputs changed while the page was closed is held after the reload; a change to a file no build reads is not', async (t) => {
	for (const [path, text, held] of [
		['src/App.tsx', 'export default 2;\n', true],
		['package.json', '{ "name": "daybook", "version": "2.0.0" }\n', true],
		['README.md', '# Daybook, changed\n', false],
	] as const) {
		const { b } = await userApprovedThenReloaded(t, `saved-changed-${path.replace(/\W/g, '-')}`);
		await b.ws.view.write(`apps/daybook-ui/${path}`, text, AGENT_ORIGIN);
		const restored = await b.mount();
		await restored.inner.queueBuild();
		assert.equal(b.reads(), held ? 1 : 2, path);
		assert.equal(restored.session.agentOpened, held, path);
		if (held) assert.deepEqual(restored.last(), { state: 'held', reason: HELD_MESSAGE }, path);
		restored.session.dispose();
		b.docs().destroy();
	}
});

test("a preview that is up before the editor has loaded still gets its first build: the build it asks for while open() loads the tree runs once the tree is in, and a failed load builds nothing after its error", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'open-race' } });
	for (const loads of [true, false]) {
		const { session, inner } = mountForTypes(client, { byFolder: false });
		let reads = 0;
		inner.readSources = async () => {
			reads += 1;
			return new Map();
		};
		let finish: (loaded: boolean) => void = () => undefined;
		inner.loadTree = () => new Promise<boolean>((resolve) => void (finish = resolve));
		const statuses: WatchStatus[] = [];
		const built = new Promise<WatchStatus>((resolve) =>
			session.subscribeWatch((status) => {
				statuses.push(status);
				if (status.state === 'error') resolve(status);
			})
		);
		const opening = session.open();
		// step: the preview shell is up and attaches while the editor and the tree still load
		await session.attachPreview(fakePreview().win);
		assert.equal(reads, 0, 'nothing could be read while the tree loads');
		assert.equal(statuses.some((status) => status.state === 'building'), false, 'and no build started');
		finish(loads);
		await opening;
		if (loads) {
			assert.match(JSON.stringify(await built), NO_DESCRIPTOR, 'the build ran once the tree was in');
			assert.equal(reads, 1);
		} else {
			// step: a build from the files starts by saying so on the watch, before anything is awaited
			assert.equal(statuses.some((status) => status.state === 'building'), false, 'after a failed load nothing builds over its error');
		}
		session.dispose();
	}
});

/**
 * Takes `crypto.subtle` away for the rest of the test, as a page outside a secure context (plain http by
 * address) has none. randomUUID stays, since every session takes its bus id from it.
 */
function withoutSubtle(t: TestContext): void {
	const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'crypto');
	const real = globalThis.crypto;
	Object.defineProperty(globalThis, 'crypto', { value: { randomUUID: () => real.randomUUID() }, configurable: true });
	t.after(() => {
		if (descriptor) Object.defineProperty(globalThis, 'crypto', descriptor);
		else Reflect.deleteProperty(globalThis, 'crypto');
	});
}

test('where the page cannot hash (no secure context, no crypto.subtle) a reload keeps an approved builder held, and approving builds but keeps nothing, with nothing thrown', async (t) => {
	// step: an approval kept while the page could hash; then the page can no longer hash it
	const { b } = await userApprovedThenReloaded(t, 'saved-no-hash');
	withoutSubtle(t);
	const logged: string[] = [];
	t.mock.method(console, 'log', (...args: unknown[]) => void logged.push(args.map(String).join(' ')));
	const restored = await b.mount();
	await restored.inner.queueBuild();
	assert.equal(b.reads(), 1, 'nothing read: the kept approval cannot be matched');
	assert.deepEqual(restored.last(), { state: 'held', reason: HELD_MESSAGE });
	assert.deepEqual([restored.session.agentOpened, restored.session.awaitingApproval], [true, true]);
	assert.equal(logged.filter((line) => line.includes('not remembered')).length, 1, 'said once, as a log line');
	restored.session.dispose();
	b.docs().destroy();

	// step: a builder approved on such a page builds, and nothing is kept with its document
	const fresh = await savedBuilder(t, 'saved-no-hash-fresh');
	const approved = await fresh.mount();
	approved.session.approveByUser();
	await approved.inner.queueBuild();
	assert.equal(fresh.reads(), 1, 'the approval built the files');
	assert.match(JSON.stringify(approved.last()), NO_DESCRIPTOR);
	assert.equal(documentApprovalSlot(fresh.docs(), BUILDER).read(), null, 'nothing was kept');
	assert.equal(logged.filter((line) => line.includes('not remembered')).length, 1, 'and nothing more was said');
	approved.session.dispose();
	fresh.docs().destroy();
});

test('closing the builder tab drops the approval kept with it: the folder reopened by the agent starts held', async (t) => {
	const { b } = await userApprovedThenReloaded(t, 'saved-closed');
	const page = b.docs();
	const editorId = Object.values(page.getState().editors).find((editor) => editor.documentUri === BUILDER)!.id;
	page.closeEditor(editorId);
	page.openStaticDocument(BUILDER, 'Daybook');
	const reopened = await b.mount();
	await reopened.inner.queueBuild();
	assert.equal(b.reads(), 1, 'nothing read');
	assert.deepEqual(reopened.last(), { state: 'held', reason: HELD_MESSAGE });
	reopened.session.dispose();
	page.destroy();
});
