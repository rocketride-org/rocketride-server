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
import type { RocketRideClient, WorkspaceFs } from 'shell';
import type { ProjectEntry } from 'shared/tools/pipelines/sidebar/types';
import { createDocs, destroyDocs } from '../../docs';
import { registerRocketFsOps } from '../../ops/fsOps';
import { ensurePipeReadme } from '../pipelines/scaffoldPipe';
import { packPipe } from '../pipelines/packBundle';
import { createDocumentsVfs, createProjectVfs, defaultPipelineDir, pipelineDocUri, pipelineViewPath } from '../workspace/projectVfs';
import { discardPipelineDocuments, openWorkspaceFile, renameWithTabs } from '../workspace/vfs/openWorkspaceFile';
import { createWorkspace } from '../workspace/vfs/workspace';
import { foldersUnder, pipeOfNonBundle, placeNewEntry, startPipelineFeed } from './pipelineFeed';

/** A pipeline file's text: an id, a name, and one source component. */
function pipeText(id: string, name: string): string {
	return JSON.stringify({ project_id: id, name, components: [{ id: 'chat_1', provider: 'chat', config: { mode: 'Source' } }] });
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

test("a rename or delete of an app's collapsed pipelines folder acts on the pipe alone; a bundle in pipelines/ is still the folder", () => {
	const shown: ProjectEntry[] = [
		{ path: 'apps/x/pipelines', type: 'file', file: 'apps/x/pipelines/research.pipe' },
		{ path: 'pipelines/chat', type: 'file', file: 'pipelines/chat/chat.pipe' },
		{ path: 'pipelines/loose.pipe', type: 'file' },
	];
	assert.equal(pipeOfNonBundle(shown, 'apps/x/pipelines', 'pipelines'), 'apps/x/pipelines/research.pipe');
	assert.equal(pipeOfNonBundle(shown, 'pipelines/chat', 'pipelines'), null);
	assert.equal(pipeOfNonBundle(shown, 'pipelines/loose.pipe', 'pipelines'), null);
	assert.equal(pipeOfNonBundle([{ path: 'pipelines', type: 'file', file: 'pipelines/only.pipe' }], 'pipelines', 'pipelines'), 'pipelines/only.pipe', 'a root holding one pipe is not the pipeline');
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
