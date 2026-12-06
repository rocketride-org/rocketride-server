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

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ConnectionManager, Documents } from 'shell';
import type { RocketRideClient, WorkspaceBinding } from 'shell';
import { StagingStore } from 'shared/modules/vfs/staging';
import { createDocs, destroyDocs } from '../../../docs';
import { fileDocument } from '../fileDocument';
import { openWorkspaceFile } from './openWorkspaceFile';
import { createWorkspace, documentsBinding, isWritable, stagingScopeKey } from './workspace';
import type { Workspace, WorkspaceScope } from './workspace';

const TEAM_A: WorkspaceScope = { kind: 'team', teamId: 'a' };
const TEAM_B: WorkspaceScope = { kind: 'team', teamId: 'b' };
const USER: WorkspaceScope = { kind: 'user' };

/** An in-memory store behind the file calls the workspace and its staging make; a missing file fails as the server's does. */
function storeClient(): RocketRideClient {
	const files = new Map<string, string>();
	const read = (path: string): string => {
		const text = files.get(path);
		if (text === undefined) throw new Error(`File not found: ${path}`);
		return text;
	};
	const client = {
		fsListDir: async (dir: string) => {
			const names = new Map<string, 'file' | 'dir'>();
			for (const path of files.keys()) {
				if (!path.startsWith(`${dir}/`)) continue;
				const [name, ...below] = path.slice(dir.length + 1).split('/');
				names.set(name!, below.length > 0 ? 'dir' : 'file');
			}
			return { entries: [...names].map(([name, type]) => ({ name, type })) };
		},
		fsReadString: async (path: string) => read(path),
		fsReadJson: async (path: string) => JSON.parse(read(path)),
		fsReadMany: async (paths: string[]) => paths.map((path) => (files.has(path) ? { ok: true, data: new TextEncoder().encode(files.get(path)) } : { ok: false })),
		fsWriteString: async (path: string, text: string) => void files.set(path, text),
		fsWriteJson: async (path: string, value: unknown) => void files.set(path, JSON.stringify(value)),
		fsDelete: async (path: string) => void files.delete(path),
		fsRmdir: async (dir: string) => {
			for (const path of [...files.keys()]) if (path.startsWith(`${dir}/`)) files.delete(path);
		},
	};
	return client as unknown as RocketRideClient;
}

test("a team switch keeps each team's tabs in that team: another team opens without them, the team gets its unsaved pipeline back, and the user scope keeps the tabs it saved before", async () => {
	// step: the shell's appState, which every team shares
	let appState: Record<string, unknown> = {};
	const updateAppState: WorkspaceBinding['updateAppState'] = (update) => {
		appState = update(appState);
	};
	const open = (scope: WorkspaceScope): Documents => new Documents(null, documentsBinding(scope, { appState, updateAppState }));
	const PIPE = 'chat.pipe';
	const moved = { components: [{ id: 'moved' }] };

	const user = open(USER);
	await user.openDocument('saved-before.pipe');
	user.destroy();

	const a = open(TEAM_A);
	await a.openDocument(PIPE);
	a.updateContent(PIPE, moved);
	a.destroy();

	const b = open(TEAM_B);
	assert.equal(b.getDocument(PIPE), undefined, "team B does not show team A's pipeline");
	assert.equal(b.getDocument('saved-before.pipe'), undefined, "team B does not show the user scope's tabs");
	b.destroy();

	const back = open(TEAM_A);
	assert.deepEqual({ dirty: back.getDocument(PIPE)?.dirty, content: back.getDocument(PIPE)?.content }, { dirty: true, content: moved }, 'team A gets its unsaved pipeline back');
	back.destroy();

	assert.notEqual(open(USER).getDocument('saved-before.pipe'), undefined, 'the user scope keeps its tabs');
});

test("a '.' or '..' name is refused at any depth, as the Explorer's rename and create can type one", () => {
	assert.equal(isWritable('pipelines/foo/..'), false);
	assert.equal(isWritable('pipelines/foo/.'), false);
	assert.equal(isWritable('pipelines/foo/a.pipe'), true);
});

test('unsaved typing in a text tab comes back after a team switch as a pending change, with no "changed outside this editor", and survives a reload', async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const switchTo = (scope: WorkspaceScope) => createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope });
	const PATH = 'apps/demo/a.ts';
	const openTab = async (ws: Workspace) => {
		const tab = fileDocument(ws.view, PATH);
		const close = tab.open();
		await tab.load();
		close();
		return { text: tab.text, dirty: tab.dirty, stale: tab.stale, pending: ws.view.changedPaths().has(PATH) };
	};

	const a = await switchTo(TEAM_A);
	await a.view.write(PATH, 'stored');
	const tab = fileDocument(a.view, PATH);
	const close = tab.open();
	await tab.load();
	tab.type('typed');
	close();

	await switchTo(TEAM_B);
	const back = await switchTo(TEAM_A);
	assert.deepEqual(await openTab(back), { text: 'typed', dirty: false, stale: false, pending: true }, 'back in team A, the typing is a pending change and the tab shows no banner');

	await switchTo(TEAM_B);
	// step: another tab rewrites team A's staging, so the return builds team A's workspace afresh from staging, as a reload does
	const otherTab = new StagingStore('test.app', stagingScopeKey(TEAM_A));
	await otherTab.persist((await otherTab.load()) ?? []);
	const reloaded = await switchTo(TEAM_A);
	assert.notEqual(reloaded.view, back.view, 'a fresh workspace');
	assert.deepEqual(await openTab(reloaded), { text: 'typed', dirty: false, stale: false, pending: true }, 'after a reload the typing is still a pending change');
});

test("a card's .rrapp link opens the builder of its folder by the manifest id's slug, as the Apps list's scan does, so a prefix holding a '/' does not refuse it; a slug holding one, and an open by id holding one, open nothing", async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'rrapp-link' } });
	const app = (folder: string, id: string) => ws.view.write(`apps/${folder}/package.json`, JSON.stringify({ name: folder, appManifest: { id, name: 'Daybook' } }));
	await app('legacy-ui', 'legacy/team.daybook');
	await app('bad-ui', 'team.day/book');
	const docs = createDocs(null as never);
	try {
		assert.equal(await openWorkspaceFile('apps/legacy-ui/legacy-ui.rrapp', { appByFolder: true }), true);
		assert.ok(docs.getState().documents['tool:apps/daybook/legacy-ui'], 'the folder opened under its slug');
		assert.equal(await openWorkspaceFile('apps/legacy-ui/legacy-ui.rrapp'), false, "an open by id keys on the id, whose '/' would read as a folder");
		assert.equal(await openWorkspaceFile('apps/bad-ui/bad-ui.rrapp', { appByFolder: true }), false, "a slug holding a '/'");
	} finally {
		destroyDocs();
	}
});
