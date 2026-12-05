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
import { test } from 'node:test';
import { ConnectionManager, Documents, type LayoutNode, type RocketRideClient } from 'shell';
import type { WatchStatus } from 'shared/tools/appdev';
import { builderDocKey, parseBuilderDocKey, pickStoredApp, type StoredApp } from '../surfaces/preview/session/appStore';
import { appModelUri, builderSession, findAgentOpenedSession, findDevSession, HELD_MESSAGE, holdAgentOpenedBuilder, WebDevSession } from '../surfaces/preview/session/devSession';
import { createWorkspace } from '../surfaces/workspace/vfs/workspace';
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
	const client = { fsListDir: async () => ({ entries: [] }), getAccountInfo: () => null } as unknown as RocketRideClient;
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
	const client = { fsListDir: async () => ({ entries: [] }), getAccountInfo: () => null } as unknown as RocketRideClient;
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
	const client = { fsListDir: async () => ({ entries: [] }), getAccountInfo: () => null } as unknown as RocketRideClient;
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
	const client = { fsListDir: async () => ({ entries: [] }), getAccountInfo: () => null } as unknown as RocketRideClient;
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
	const client = { fsListDir: async () => ({ entries: [] }), getAccountInfo: () => null } as unknown as RocketRideClient;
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
