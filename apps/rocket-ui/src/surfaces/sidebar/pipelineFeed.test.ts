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

// The Pipelines pane lists every .pipe in the workspace, as VS Code does: the
// shared discovery over the staged workspace view, reached through this host's
// own fs ops (createWorkspaceFs over the root bus, as the sidebar runs it).

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ConnectionManager, createWorkspaceFs, globToRegExp } from 'shell';
import type { Documents, RocketRideClient, WorkspaceFs } from 'shell';
import type { ProjectEntry } from 'shared/tools/pipelines/sidebar/types';
import { createDocs, destroyDocs } from '../../docs';
import { registerRocketFsOps } from '../../ops/fsOps';
import { ensurePipeReadme, scaffoldPipe } from '../pipelines/scaffoldPipe';
import { packPipe } from '../pipelines/packBundle';
import { createDocumentsVfs, createProjectVfs, defaultPipelineDir, pipelineDocUri, pipelineViewPath } from '../workspace/projectVfs';
import { discardPipelineDocuments, openWorkspaceFile, renameWithTabs } from '../workspace/vfs/openWorkspaceFile';
import { createWorkspace } from '../workspace/vfs/workspace';
import { deleteInWorkspace, deleteScope, folderStepOfRename, foldersUnder, isPipelineBundle, keptRows, pipeOfNonBundle, placeNewEntry, rowsKeyOf, startPipelineFeed } from './pipelineFeed';
import type { IBoundWorkspace, IListedEntry, IPipeRenameRecord } from './pipelineFeed';

/** A pipeline file's text: an id, a name, and one source component. */
function pipeText(id: string, name: string): string {
	return JSON.stringify({ project_id: id, name, components: [{ id: 'chat_1', provider: 'rocketride.chat', config: { mode: 'Source' } }] });
}

/**
 * An in-memory store behind the file calls the workspace and its staging make (the workspace test's store,
 * unversioned), seeded with committed files by their physical store paths.
 *
 * @param seed - Store path to text.
 */
function storeClient(seed: Record<string, string> = {}): RocketRideClient {
	const files = new Map<string, string>(Object.entries(seed));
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
		fsReadJsonVersioned: async (path: string) => ({ value: JSON.parse(read(path)) }),
		fsWriteJsonVersioned: async (path: string, value: unknown) => void files.set(path, JSON.stringify(value)),
		fsReadMany: async (paths: string[]) => paths.map((path) => (files.has(path) ? { ok: true, data: new TextEncoder().encode(files.get(path)) } : { ok: false })),
		fsWriteString: async (path: string, text: string) => void files.set(path, text),
		fsWriteJson: async (path: string, value: unknown) => void files.set(path, JSON.stringify(value)),
		fsDelete: async (path: string) => void files.delete(path),
		// A folder is the files below it, so an empty one holds the mkdir sentinel the workspace hides
		fsMkdir: async (path: string) => void files.set(`${path}/.dirmarker`, ''),
		fsStat: async (path: string) => (files.has(path) ? { exists: true, type: 'file' } : [...files.keys()].some((p) => p.startsWith(`${path}/`)) ? { exists: true, type: 'dir' } : { exists: false }),
		fsRename: async (from: string, to: string) => {
			for (const path of [...files.keys()]) {
				if (path !== from && !path.startsWith(`${from}/`)) continue;
				files.set(to + path.slice(from.length), files.get(path)!);
				files.delete(path);
			}
		},
		fsRmdir: async (dir: string) => {
			for (const path of [...files.keys()]) if (path.startsWith(`${dir}/`)) files.delete(path);
		},
	};
	return client as unknown as RocketRideClient;
}

/** Resolves with the first entry list the feed delivers that `ready` accepts. */
function entriesWhen(fs: WorkspaceFs, ready: (entries: ProjectEntry[]) => boolean, folders: () => ProjectEntry[] = () => []): { entries: Promise<ProjectEntry[]>; stop: () => void } {
	let stop = (): void => undefined;
	const entries = new Promise<ProjectEntry[]>((resolve) => {
		const feed = startPipelineFeed(fs, { getServices: () => undefined, folders }, (list) => {
			if (ready(list)) resolve(list);
		});
		stop = () => feed.stop();
	});
	return { entries, stop };
}

/** The path, project id and source ids of each listed entry. */
function summary(entries: ProjectEntry[]): Array<{ path: string; projectId?: string; sources?: string[]; type?: string }> {
	return entries.map((e) => ({ path: e.path, ...(e.projectId ? { projectId: e.projectId } : {}), ...(e.sources ? { sources: e.sources.map((s) => s.id) } : {}), ...(e.type ? { type: e.type } : {}) }));
}

const APP_PIPE = 'apps/stockresearch-ui/pipelines/company_research.pipe';

test("the pane lists an app's own pipeline by its workspace path beside one under pipelines/, a staged (uncommitted) pipe too, and follows a staged write", async (t) => {
	const client = storeClient({
		'=team/feed-list/.projects/chat.pipe': pipeText('chat', 'Chat'),
		'=team/feed-list/.projects/.appdev/stockresearch-ui/pipelines/company_research.pipe': pipeText('company_research', 'Company research'),
		'=team/feed-list/.projects/.appdev/stockresearch-ui/package.json': '{}',
	});
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	// Manual commit mode: a write stages, the store keeps the committed files
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: false, scope: { kind: 'team', teamId: 'feed-list' } });
	const offOps = registerRocketFsOps();
	const fs = createWorkspaceFs(ConnectionManager.getInstance());
	t.after(offOps);
	await ws.view.write('apps/stockresearch-ui/pipelines/draft.pipe', pipeText('draft', 'Draft'));
	assert.equal(ws.view.changedPaths().has('apps/stockresearch-ui/pipelines/draft.pipe'), true, 'the draft is staged, not in the store');

	const first = entriesWhen(fs, (list) => list.length >= 3);
	try {
		assert.deepEqual(summary(await first.entries), [
			{ path: 'apps/stockresearch-ui/pipelines/company_research.pipe', projectId: 'company_research', sources: ['chat_1'] },
			{ path: 'apps/stockresearch-ui/pipelines/draft.pipe', projectId: 'draft', sources: ['chat_1'] },
			{ path: 'pipelines/chat.pipe', projectId: 'chat', sources: ['chat_1'] },
		]);
	} finally {
		first.stop();
	}

	// step: a pipe the agent writes later is listed once the view announces it (the debounced rescan)
	const later = entriesWhen(fs, (list) => list.some((e) => e.path === 'nodes/tool/test.pipe'));
	try {
		await new Promise((resolve) => setTimeout(resolve, 50));
		await ws.view.write('nodes/tool/test.pipe', pipeText('node_test', 'Node test'));
		assert.deepEqual(summary(await later.entries).map((e) => e.path), ['apps/stockresearch-ui/pipelines/company_research.pipe', 'apps/stockresearch-ui/pipelines/draft.pipe', 'nodes/tool/test.pipe', 'pipelines/chat.pipe']);
	} finally {
		later.stop();
	}
});

test('node_modules and the root dot-directories are never searched or read: .rocketride/ is the reference, not pipeline content', async () => {
	const files: Record<string, string> = {
		'pipelines/ok.pipe': pipeText('ok', 'Ok'),
		'.rocketride/examples/sample.pipe': pipeText('sample', 'Sample'),
		'.appdev/copy/stale.pipe': pipeText('stale', 'Stale'),
		'apps/a/node_modules/pkg/vendored.pipe': pipeText('vendored', 'Vendored'),
		'apps/a/.hidden/kept.pipe': pipeText('kept', 'Kept'),
	};
	const reads: string[] = [];
	const fake = {
		findFiles: async (include: string, exclude?: string) => {
			const inc = globToRegExp(include);
			const exc = exclude ? globToRegExp(exclude) : null;
			return Object.keys(files).filter((p) => inc.test(p) && !exc?.test(p));
		},
		workspaceRoots: async () => [],
		readTextFile: async (path: string) => {
			reads.push(path);
			return files[path]!;
		},
		watch: () => () => undefined,
	} as unknown as WorkspaceFs;

	const feed = entriesWhen(fake, () => true);
	try {
		assert.deepEqual(summary(await feed.entries).map((e) => e.path), ['apps/a/.hidden/kept.pipe', 'pipelines/ok.pipe'], 'only a dot-directory at the ROOT is another surface\'s tree');
		assert.deepEqual(reads.sort(), ['apps/a/.hidden/kept.pipe', 'pipelines/ok.pipe'], 'nothing excluded was read');
	} finally {
		feed.stop();
	}
});

test('folders under the new-pipeline folder are listed, empty ones included, so a folder the pane creates shows; folders elsewhere come only from the pipes in them', async () => {
	const inventory = [
		{ path: 'pipelines', type: 'dir' as const },
		{ path: 'pipelines/drafts', type: 'dir' as const },
		{ path: 'pipelines/chat.pipe', type: 'file' as const },
		{ path: 'apps/x', type: 'dir' as const },
	];
	assert.deepEqual(foldersUnder(inventory, 'pipelines'), [{ path: 'pipelines/drafts', type: 'dir' }]);
	const fake = {
		findFiles: async () => ['pipelines/chat.pipe'],
		workspaceRoots: async () => [],
		readTextFile: async () => pipeText('chat', 'Chat'),
		watch: () => () => undefined,
	} as unknown as WorkspaceFs;
	const feed = entriesWhen(fake, () => true, () => foldersUnder(inventory, 'pipelines'));
	try {
		assert.deepEqual(summary(await feed.entries).map((e) => `${e.type ?? 'file'} ${e.path}`), ['file pipelines/chat.pipe', 'dir pipelines/drafts']);
	} finally {
		feed.stop();
	}
});

test('a new pipeline or folder typed with no folder chosen goes in the defaultPipelinePath folder (pipelines/ when unset), one typed in a folder stays there', () => {
	assert.equal(defaultPipelineDir(undefined), 'pipelines');
	assert.equal(defaultPipelineDir(''), 'pipelines');
	assert.equal(defaultPipelineDir('${workspaceFolder}/pipelines'), 'pipelines', "VS Code's default spelling");
	assert.equal(defaultPipelineDir('apps/x/pipelines/'), 'apps/x/pipelines');
	assert.equal(defaultPipelineDir('../outside'), 'pipelines', 'a value leaving the workspace');
	assert.equal(defaultPipelineDir('drafts'), 'pipelines/drafts', 'a bare name stays under pipelines/, where this host put it');
	assert.equal(placeNewEntry('chat.pipe', 'pipelines'), 'pipelines/chat.pipe');
	assert.equal(placeNewEntry('apps/x/pipelines/chat.pipe', 'pipelines'), 'apps/x/pipelines/chat.pipe');
});

test('a defaultPipelinePath the workspace cannot write under pipelines/ falls back to pipelines/ itself, never to a folder every create is refused in', () => {
	// '.pipelines' is not a root, and pipelines/.pipelines is refused: no name directly under a root may start with '.'
	assert.equal(defaultPipelineDir('.pipelines'), 'pipelines');
	assert.equal(defaultPipelineDir('${workspaceFolder}/.drafts'), 'pipelines');
	// valid destinations are kept
	assert.equal(defaultPipelineDir('drafts'), 'pipelines/drafts');
	assert.equal(defaultPipelineDir('pipelines/drafts'), 'pipelines/drafts');
	assert.equal(defaultPipelineDir('apps/x/pipelines'), 'apps/x/pipelines');
});

/**
 * A folder lister over a fixed listing per folder; a folder not in it fails to list.
 *
 * @param folders - Folder path to its own entries.
 */
function lister(folders: Record<string, IListedEntry[]>): (dir: string) => Promise<IListedEntry[]> {
	return async (dir) => {
		const listing = folders[dir];
		if (!listing) throw new Error(`cannot list ${dir}`);
		return listing;
	};
}

test("a collapsed folder is renamed or deleted whole only when it is proven its pipeline's bundle: named for the pipe, holding only what the scaffold writes; where it sits proves nothing", async () => {
	const shown: ProjectEntry[] = [
		{ path: 'apps/x/pipelines', type: 'file', file: 'apps/x/pipelines/research.pipe' },
		{ path: 'pipelines/chat', type: 'file', file: 'pipelines/chat/chat.pipe' },
		{ path: 'pipelines/shared', type: 'file', file: 'pipelines/shared/summary.pipe' },
		{ path: 'pipelines/notes', type: 'file', file: 'pipelines/notes/notes.pipe' },
		{ path: 'pipelines/loose.pipe', type: 'file' },
	];
	const list = lister({
		// an app's pipelines folder, the new-pipeline folder in this setting: one pipe, the app's other files beside it
		'apps/x/pipelines': [
			{ name: 'research.pipe', type: 'file' },
			{ name: 'README.md', type: 'file' },
			{ name: 'prompts', type: 'dir' },
		],
		'pipelines/chat': [
			{ name: 'chat.pipe', type: 'file' },
			{ name: 'README.md', type: 'file' },
			{ name: 'assets', type: 'dir' },
		],
		// one pipe, not named for the folder
		'pipelines/shared': [{ name: 'summary.pipe', type: 'file' }],
		// named for the pipe, but holding a file the scaffold never writes
		'pipelines/notes': [
			{ name: 'notes.pipe', type: 'file' },
			{ name: 'todo.txt', type: 'file' },
		],
	});
	assert.equal(await pipeOfNonBundle(shown, 'apps/x/pipelines', list), 'apps/x/pipelines/research.pipe', "an app's folder is never the pipeline, even as the new-pipeline folder");
	assert.equal(await pipeOfNonBundle(shown, 'pipelines/chat', list), null, 'the scaffold\'s bundle is the folder');
	assert.equal(await pipeOfNonBundle(shown, 'pipelines/shared', list), 'pipelines/shared/summary.pipe', 'a folder not named for its pipe');
	assert.equal(await pipeOfNonBundle(shown, 'pipelines/notes', list), 'pipelines/notes/notes.pipe', 'a folder holding more than the scaffold writes');
	assert.equal(await pipeOfNonBundle(shown, 'pipelines/loose.pipe', list), null, 'a pipe is acted on as itself');
	assert.equal(await pipeOfNonBundle([{ path: 'pipelines/gone', type: 'file', file: 'pipelines/gone/gone.pipe' }], 'pipelines/gone', list), 'pipelines/gone/gone.pipe', 'a listing that fails proves nothing');
	assert.equal(isPipelineBundle('pipelines', 'pipelines/pipelines.pipe', [{ name: 'pipelines.pipe', type: 'file' }]), false, 'a root is never a bundle');
	assert.equal(isPipelineBundle('apps/chat', 'apps/chat/chat.pipe', [{ name: 'chat.pipe', type: 'file' }, { name: 'package.json', type: 'file' }]), false, 'an app folder named for its pipe');
});

test("the scaffold's folder is proven a bundle in the workspace, and a delete of an app's collapsed pipelines folder takes the pipe alone, the app's files kept", async (t) => {
	const client = storeClient({
		'=team/feed-bundle/.projects/.appdev/x/pipelines/research.pipe': pipeText('research', 'Research'),
		'=team/feed-bundle/.projects/.appdev/x/pipelines/helper.ts': 'export {};',
	});
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'feed-bundle' } });
	const made = await scaffoldPipe('apps/x/pipelines', 'chat', 'Chat', {});
	const list = (dir: string) => ws.view.list(dir);
	assert.equal(isPipelineBundle(made.folder, made.pipePath, await ws.view.list(made.folder)), true, 'what the scaffold writes is a bundle');

	const shown: ProjectEntry[] = [{ path: 'apps/x/pipelines', type: 'file', file: 'apps/x/pipelines/research.pipe' }];
	const target = (await pipeOfNonBundle(shown, 'apps/x/pipelines', list)) ?? 'apps/x/pipelines';
	assert.equal(await deleteInWorkspace({ view: ws.view, docs: null }, target, async () => true, () => ({ view: ws.view, docs: null })), true);
	assert.equal(await ws.view.stat('apps/x/pipelines/research.pipe'), null, 'the pipe is gone');
	assert.equal(await ws.view.stat('apps/x/pipelines/helper.ts'), 'file', "the app's other file is kept");
	assert.equal(await ws.view.stat(made.pipePath), 'file', 'and so is the bundle beside it');
});

/** A workspace view that records its deletes, and a Documents that records its discards, over one open pipe. */
function recordingWorkspace(openUri: string): { bound: IBoundWorkspace; deleted: string[]; discarded: string[] } {
	const deleted: string[] = [];
	const discarded: string[] = [];
	const view = { delete: async (path: string) => void deleted.push(path) } as unknown as IBoundWorkspace['view'];
	const docs = {
		getState: () => ({ documents: { [openUri]: { static: false } } }),
		discardDocument: (uri: string) => void discarded.push(uri),
	} as unknown as Documents;
	return { bound: { view, docs }, deleted, discarded };
}

test('a delete changes the workspace the user chose it in: a workspace switched while the question was open is refused, nothing deleted in either', async () => {
	const a = recordingWorkspace('chat.pipe');
	const b = recordingWorkspace('chat.pipe');
	let active: IBoundWorkspace | null = a.bound;
	// step: the team switches while the confirmation is open; the new team has an entry at the same path
	const confirm = async (): Promise<boolean> => {
		active = b.bound;
		return true;
	};
	await assert.rejects(deleteInWorkspace(a.bound, 'pipelines/chat.pipe', confirm, () => active), /workspace changed/);
	assert.deepEqual([a.deleted, b.deleted, a.discarded, b.discarded], [[], [], [], []]);
	// step: mid-switch (no workspace built yet) is refused as well
	await assert.rejects(deleteInWorkspace(a.bound, 'pipelines/chat.pipe', async () => true, () => null), /workspace changed/);
	assert.deepEqual(a.deleted, []);
	// step: declined, nothing happens
	assert.equal(await deleteInWorkspace(a.bound, 'pipelines/chat.pipe', async () => false, () => a.bound), false);
	assert.deepEqual(a.deleted, []);
});

test("a delete closes the deleted pipe's tabs in its own workspace's Documents, even when another workspace became active while it ran", async () => {
	const a = recordingWorkspace('chat.pipe');
	const b = recordingWorkspace('chat.pipe');
	let active: IBoundWorkspace | null = null;
	// step: the switch lands while the store delete is in flight
	const view = {
		delete: async (path: string) => {
			a.deleted.push(path);
			active = b.bound;
		},
	} as unknown as IBoundWorkspace['view'];
	const bound: IBoundWorkspace = { view, docs: a.bound.docs };
	active = bound;
	assert.equal(await deleteInWorkspace(bound, 'pipelines/chat.pipe', async () => true, () => active), true);
	assert.deepEqual(a.deleted, ['pipelines/chat.pipe']);
	assert.deepEqual(a.discarded, ['chat.pipe'], 'the deleted workspace\'s tab is closed');
	assert.deepEqual(b.discarded, [], "the new workspace's tab at the same URI is not");
});

/**
 * A workspace view over a mutable folder listing that records its deletes.
 *
 * @param folders - Folder path to its own entries; a folder not in it fails to list.
 */
function listingWorkspace(folders: Record<string, IListedEntry[]>): { bound: IBoundWorkspace; deleted: string[] } {
	const deleted: string[] = [];
	const view = {
		list: lister(folders),
		delete: async (path: string) => void deleted.push(path),
	} as unknown as IBoundWorkspace['view'];
	return { bound: { view, docs: null }, deleted };
}

test('a bundle folder confirmed for delete is proven again after the question: a file added meanwhile refuses the whole-folder delete, nothing deleted', async () => {
	const folders: Record<string, IListedEntry[]> = {
		'pipelines/chat': [
			{ name: 'chat.pipe', type: 'file' },
			{ name: 'README.md', type: 'file' },
		],
	};
	const ws = listingWorkspace(folders);
	const active = (): IBoundWorkspace => ws.bound;
	const yes = async (): Promise<boolean> => true;
	// step: another editor or the agent adds an unrelated file while the confirmation is open
	const confirm = async (): Promise<boolean> => {
		folders['pipelines/chat'] = [...folders['pipelines/chat']!, { name: 'notes.txt', type: 'file' }];
		return true;
	};
	await assert.rejects(deleteInWorkspace(ws.bound, 'pipelines/chat', confirm, active, 'pipelines/chat/chat.pipe'), /changed while the delete was waiting.*nothing was deleted/);
	assert.deepEqual(ws.deleted, [], 'neither the folder nor anything in it was deleted');

	// step: the folder is gone or cannot be listed: nothing is proven, nothing deleted
	await assert.rejects(deleteInWorkspace(ws.bound, 'pipelines/gone', yes, active, 'pipelines/gone/gone.pipe'), /nothing was deleted/);
	assert.deepEqual(ws.deleted, []);

	// step: a bundle that still holds only its pipeline's files is deleted whole
	folders['pipelines/chat'] = [
		{ name: 'chat.pipe', type: 'file' },
		{ name: 'assets', type: 'dir' },
	];
	assert.equal(await deleteInWorkspace(ws.bound, 'pipelines/chat', yes, active, 'pipelines/chat/chat.pipe'), true);
	assert.deepEqual(ws.deleted, ['pipelines/chat']);
});

test("a delete's scope carries the bundle's pipe only for a collapsed folder proven a bundle; a non-bundle is its pipe alone, anything else itself", async () => {
	const shown: ProjectEntry[] = [
		{ path: 'pipelines/chat', type: 'file', file: 'pipelines/chat/chat.pipe' },
		{ path: 'apps/x/pipelines', type: 'file', file: 'apps/x/pipelines/research.pipe' },
		{ path: 'pipelines/loose.pipe', type: 'file' },
	];
	const list = lister({
		'pipelines/chat': [{ name: 'chat.pipe', type: 'file' }],
		'apps/x/pipelines': [
			{ name: 'research.pipe', type: 'file' },
			{ name: 'helper.ts', type: 'file' },
		],
	});
	assert.deepEqual(await deleteScope(shown, 'pipelines/chat', list), { target: 'pipelines/chat', bundleOf: 'pipelines/chat/chat.pipe' });
	assert.deepEqual(await deleteScope(shown, 'apps/x/pipelines', list), { target: 'apps/x/pipelines/research.pipe' });
	assert.deepEqual(await deleteScope(shown, 'pipelines/loose.pipe', list), { target: 'pipelines/loose.pipe' });
});

test("a collapsed rename's folder step runs only in the workspace its pipe step ran in: a team switch between the two steps refuses it, saying the pipe moved", () => {
	const a = listingWorkspace({}).bound;
	const b = listingWorkspace({}).bound;
	const record: IPipeRenameRecord = { folder: 'pipelines/chat', pipe: 'pipelines/chat/talk.pipe', bundle: true, bound: a };
	// step: the switch to B lands between the steps; B has a folder at the same path
	assert.throws(() => folderStepOfRename(record, 'pipelines/chat', b), /pipe was renamed to "pipelines\/chat\/talk\.pipe", but its folder "pipelines\/chat" was not: the workspace changed/);
	// step: mid-switch (no workspace built yet) is refused as well
	assert.throws(() => folderStepOfRename(record, 'pipelines/chat', null), /its folder "pipelines\/chat" was not/);
	// step: still in A: the folder is renamed in A, the workspace the pipe was renamed in
	assert.equal(folderStepOfRename(record, 'pipelines/chat', a), a);
	assert.equal(folderStepOfRename(record, 'pipelines/chat', { view: a.view, docs: a.docs }), a, 'the same view and Documents is the same workspace');
	// step: a folder that is not a bundle, or a pipe step that failed, keeps the folder's name
	assert.equal(folderStepOfRename({ ...record, bundle: false }, 'pipelines/chat', a), 'skip');
	assert.equal(folderStepOfRename({ ...record, pipe: null, bundle: false, bound: null }, 'pipelines/chat', a), 'skip');
	// step: a record for another folder, or none, is not this call's: the call is judged as itself
	assert.equal(folderStepOfRename(record, 'pipelines/other', a), null);
	assert.equal(folderStepOfRename(null, 'pipelines/chat', a), null);
});

test("opening a listed pipeline gives the document the Files explorer gives it: one URI, the pipe's content, and pipelines/ keeps the URI it had", async (t) => {
	const client = storeClient({
		'=team/feed-open/.projects/chat.pipe': pipeText('chat', 'Chat'),
		'=team/feed-open/.projects/.appdev/stockresearch-ui/pipelines/company_research.pipe': pipeText('company_research', 'Company research'),
	});
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'feed-open' } });
	const docs = createDocs(createDocumentsVfs(client));
	try {
		// step: the Files explorer's open, then the pane's (its entry path is the same workspace path)
		assert.equal(await openWorkspaceFile(APP_PIPE), true);
		assert.equal(await openWorkspaceFile(APP_PIPE), true);
		const uri = pipelineDocUri(APP_PIPE);
		assert.equal(uri, '../apps/stockresearch-ui/pipelines/company_research.pipe');
		const doc = docs.getState().documents[uri];
		assert.ok(doc, 'the canvas document is open under its one URI');
		assert.equal(doc.static, undefined, 'a canvas, not the read-only file viewer');
		assert.equal((doc.content as { project_id?: string }).project_id, 'company_research', 'its content is the app pipe');
		assert.equal(Object.values(docs.getState().editors).filter((e) => e.documentUri === uri).length, 1, 'opened twice, one tab');
		assert.equal(docs.getState().documents[`file:${APP_PIPE}`], undefined, 'no text tab beside it');
		assert.equal(pipelineViewPath(uri), APP_PIPE);

		assert.equal(await openWorkspaceFile('pipelines/chat.pipe'), true);
		assert.ok(docs.getState().documents['chat.pipe'], 'a pipe under pipelines/ keeps its URI');
		assert.equal(pipelineDocUri('pipelines/chat.pipe'), 'chat.pipe');
	} finally {
		destroyDocs();
	}
});

test("the pane's actions on an app's pipe act where it is: the run reads it, its README goes beside it, the pack reads the app's store folder, a rename moves its open tab, a delete closes it", async (t) => {
	const client = storeClient({
		'=team/feed-act/.projects/.appdev/stockresearch-ui/pipelines/company_research.pipe': pipeText('company_research', 'Company research'),
	});
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'feed-act' } });
	const projectVfs = createProjectVfs(client);
	const docs = createDocs(createDocumentsVfs(client));
	try {
		// step: Run reads the pipe through the adapter, by the pipe's document URI
		assert.equal(((await projectVfs.read(pipelineDocUri(APP_PIPE))) as { project_id?: string }).project_id, 'company_research');
		// step: the starter README the pane's create writes goes beside the pipe
		assert.equal(await ensurePipeReadme(APP_PIPE, 'Company research'), 'apps/stockresearch-ui/pipelines/README.md');
		assert.equal(await ws.view.stat('apps/stockresearch-ui/pipelines/README.md'), 'file');
		// step: Publish packs the pipe from the app's own store folder
		const packed = await packPipe(client, APP_PIPE);
		assert.equal(packed.files[0], 'company_research.pipe');
		assert.equal(packed.pipeline.project_id, 'company_research');

		// step: a rename moves the open canvas to the new path's URI
		await openWorkspaceFile(APP_PIPE);
		const renamed = 'apps/stockresearch-ui/pipelines/research.pipe';
		await renameWithTabs(ws.view, docs, APP_PIPE, renamed);
		assert.equal(docs.getState().documents[pipelineDocUri(APP_PIPE)], undefined, 'the old URI is closed');
		assert.ok(docs.getState().documents[pipelineDocUri(renamed)], 'the tab reopened at the new URI');

		// step: a delete closes it
		await ws.view.delete(renamed);
		discardPipelineDocuments(docs, renamed);
		assert.equal(docs.getState().documents[pipelineDocUri(renamed)], undefined);
	} finally {
		destroyDocs();
	}
});

test('rows kept across a mode switch never show under another team, organization or person', () => {
	const kept = keptRows<string[]>();
	const account = { userId: 'u1', organization: { id: 'o1' } };
	kept.keep(rowsKeyOf(account, 'team-a'), ['a.pipe']);
	assert.deepEqual(kept.read(rowsKeyOf({ ...account }, 'team-a')), ['a.pipe']);
	assert.equal(kept.read(rowsKeyOf(account, 'team-b')), null);
	assert.equal(kept.read(rowsKeyOf({ ...account, organization: { id: 'o2' } }, 'team-a')), null);
	assert.equal(kept.read(rowsKeyOf({ ...account, userId: 'u2' }, 'team-a')), null);
	// step: with no account nothing is kept or answered
	assert.equal(rowsKeyOf(undefined, 'team-a'), null);
	kept.keep(null, ['x.pipe']);
	assert.equal(kept.read(null), null);
});
