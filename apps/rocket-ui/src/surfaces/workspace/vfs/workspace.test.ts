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
import type { TestContext } from 'node:test';
import { ConnectionManager, Documents } from 'shell';
import type { RocketRideClient, WorkspaceBinding } from 'shell';
import { StagingConflictError, StagingStore } from 'shared/modules/vfs/staging';
import { createDocs, destroyDocs } from '../../../docs';
import { fileDocument } from '../fileDocument';
import { openWorkspaceFile } from './openWorkspaceFile';
import { createWorkspace, dismissScopeSwitchLoss, documentsBinding, isWritable, lossAfterDismiss, mergeScopeSwitchLoss, peekScopeSwitchLoss, scopeSwitchLossMessage, STAGING_CHECK_TIMEOUT_MS, stagingScopeKey, toScopedStorePath } from './workspace';
import type { Workspace, WorkspaceScope } from './workspace';
import type { Layer } from 'shared/modules/vfs/stagedFileSystem';

const TEAM_A: WorkspaceScope = { kind: 'team', teamId: 'a' };
const TEAM_B: WorkspaceScope = { kind: 'team', teamId: 'b' };
const USER: WorkspaceScope = { kind: 'user' };

/**
 * An in-memory store behind the file calls the workspace and its staging make; a missing file fails as the server's does.
 *
 * `versioned` false (the default) is a server from before versions: a versioned read answers no `version` key and
 * `ifVersion` is ignored (the write is unconditional). `versioned` true applies `ifVersion` as the server's
 * rrext_store does: a version string writes or deletes only while the file is at it (absent is a mismatch), null
 * writes only while there is none, and a refusal throws the coded STORE_VERSION_MISMATCH; every answer carries the
 * `version` key (null for an unconditional write). Every write moves a path's version on, deletes included.
 *
 * @param versioned - Whether the server has versions.
 */
function storeClient(versioned = false): RocketRideClient {
	const files = new Map<string, string>();
	const versions = new Map<string, number>();
	const read = (path: string): string => {
		const text = files.get(path);
		if (text === undefined) throw new Error(`File not found: ${path}`);
		return text;
	};
	const current = (path: string): string | null => (files.has(path) ? `v${versions.get(path)}` : null);
	const store = (path: string, text: string): string => {
		files.set(path, text);
		versions.set(path, (versions.get(path) ?? 0) + 1);
		return current(path)!;
	};
	const refuse = (path: string, ifVersion: string | null | undefined): void => {
		if (versioned && ifVersion !== undefined && current(path) !== ifVersion) {
			throw Object.assign(new Error(`${path} was not written: it changed since it was read`), { code: 'STORE_VERSION_MISMATCH' });
		}
	};
	const writeJson = async (path: string, value: unknown, options?: { ifVersion?: string | null }): Promise<string | null | undefined> => {
		refuse(path, options?.ifVersion);
		const version = store(path, JSON.stringify(value));
		if (!versioned) return undefined;
		return options?.ifVersion === undefined ? null : version;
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
		fsReadJsonVersioned: async (path: string) => {
			const value = JSON.parse(read(path));
			return versioned ? { value, version: current(path) } : { value };
		},
		fsWriteJsonVersioned: writeJson,
		fsReadMany: async (paths: string[]) => paths.map((path) => (files.has(path) ? { ok: true, data: new TextEncoder().encode(files.get(path)) } : { ok: false })),
		fsWriteString: async (path: string, text: string) => void store(path, text),
		fsWriteJson: async (path: string, value: unknown, options?: { ifVersion?: string | null }) => void (await writeJson(path, value, options)),
		fsDelete: async (path: string, options?: { ifVersion?: string }) => {
			refuse(path, options?.ifVersion);
			files.delete(path);
		},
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
	const moved = { schema: 2, components: [{ id: 'moved' }] };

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

/** Dismisses whatever loss is pending, so a test starts clean. */
function clearPendingLoss(): void {
	const pending = peekScopeSwitchLoss();
	if (pending) dismissScopeSwitchLoss(pending);
}

test('a scope switch that can neither save nor stage an unsaved buffer reports it, and the report stays until dismissed (a remount or the developer-id gate finds it again); a clean switch reports nothing (F62)', async (t) => {
	const client = storeClient();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const switchTo = (scope: WorkspaceScope) => createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope });
	const PATH = 'apps/demo/lost.ts';
	clearPendingLoss();

	const a = await switchTo({ kind: 'team', teamId: 'f62-a' });
	await a.view.write(PATH, 'stored');
	const tab = fileDocument(a.view, PATH);
	const close = tab.open();
	await tab.load();
	tab.type('typed');
	close();
	// step: the store refuses every write of that file: the editor's own save and the switch's staging
	// fallback both fail, so the buffer cannot be kept
	const write = a.view.write.bind(a.view);
	t.mock.method(a.view, 'write', async (path: string, content: string, origin?: string) => {
		if (path === PATH) throw new Error('store refused');
		return write(path, content, origin);
	});

	await switchTo({ kind: 'team', teamId: 'f62-b' });
	// step: a clean switch before the notice is dismissed leaves the loss in place, never writes it over
	await switchTo({ kind: 'team', teamId: 'f62-c' });
	const shown = peekScopeSwitchLoss();
	assert.deepEqual(shown, { paths: [PATH], parkFailed: false }, 'the lost buffer is still named after a clean switch');
	assert.deepEqual(peekScopeSwitchLoss(), shown, 'reading it does not take it: a host that cannot show it yet, or unmounts, finds it again');
	dismissScopeSwitchLoss(shown!);
	assert.equal(peekScopeSwitchLoss(), null, 'gone once dismissed');

	// step: a switch with nothing unsaved reports nothing
	await switchTo({ kind: 'team', teamId: 'f62-d' });
	assert.equal(peekScopeSwitchLoss(), null);
});

test('a second loss before the notice is dismissed is merged into it, and dismissing what was shown keeps a loss reported after it was shown (F62)', () => {
	const first = { paths: ['a.ts'], parkFailed: false };
	const later = { paths: ['b.ts'], parkFailed: true };
	// step: the shown notice is the merged loss, A and B together
	assert.deepEqual(mergeScopeSwitchLoss(first, later), { paths: ['a.ts', 'b.ts'], parkFailed: true });
	// step: dismiss after A only was shown leaves B (and the park failure) pending for the next notice
	const pending = mergeScopeSwitchLoss(first, later);
	const after = lossAfterDismiss(pending, first);
	assert.deepEqual(after, { paths: ['b.ts'], parkFailed: true });
	assert.equal(lossAfterDismiss(after, after!), null, 'dismissing what is shown clears it');
	assert.equal(lossAfterDismiss(null, first), null);
});

test('losses from switches not dismissed yet add up: each path once, parkFailed if either failed, a clean switch changes nothing (F62)', () => {
	const first = { paths: ['a.ts', 'b.ts'], parkFailed: false };
	assert.deepEqual(mergeScopeSwitchLoss(first, { paths: ['b.ts', 'c.ts'], parkFailed: true }), { paths: ['a.ts', 'b.ts', 'c.ts'], parkFailed: true });
	assert.equal(mergeScopeSwitchLoss(first, null), first);
	assert.deepEqual(mergeScopeSwitchLoss(null, first), first);
	assert.equal(mergeScopeSwitchLoss(null, null), null);
});

test('the loss notice names the files, at most five, and says when more may be lost (F62)', () => {
	assert.equal(scopeSwitchLossMessage({ paths: ['a.ts'], parkFailed: false }), '1 unsaved file could not be kept when the workspace switched and its changes are lost: a.ts.');
	assert.equal(
		scopeSwitchLossMessage({ paths: ['1.ts', '2.ts', '3.ts', '4.ts', '5.ts', '6.ts', '7.ts'], parkFailed: true }),
		'7 unsaved files could not be kept when the workspace switched and their changes are lost: 1.ts, 2.ts, 3.ts, 4.ts, 5.ts and 2 more. Other unsaved changes may have been lost too.'
	);
	assert.equal(scopeSwitchLossMessage({ paths: [], parkFailed: true }), 'Unsaved changes may have been lost when the workspace switched: they could not be kept.');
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

// =============================================================================
// R450: staging never writes over pending changes it could not read or check
// =============================================================================

/**
 * The in-memory store with its manifest reads made to fail or hang on demand, counting manifest reads and writes
 * (a write counts once it is stored: a conditional write the server refused is an attempt only).
 *
 * @param versioned - Whether the server behind it has versions (storeClient).
 */
function flakyStore(versioned = false): {
	client: RocketRideClient;
	set: (mode: 'ok' | 'fail' | 'hang' | 'hang-all') => void;
	hangWrites: (on: boolean) => void;
	gateManifestReads: () => () => void;
	gateListings: () => () => void;
	manifestReads: () => number;
	manifestWrites: () => number;
	manifestWriteAttempts: () => number;
} {
	const base = storeClient(versioned) as unknown as Record<string, (...args: unknown[]) => Promise<unknown>>;
	// 'hang' stops answering manifest reads; 'hang-all' also directory listings
	let mode: 'ok' | 'fail' | 'hang' | 'hang-all' = 'ok';
	let writesHang = false;
	// a gate holds the calls until its release is called, then they answer as usual
	let readGate: Promise<void> | null = null;
	let listGate: Promise<void> | null = null;
	const gate = (set: (g: Promise<void>) => void): (() => void) => {
		let release = (): void => {};
		set(new Promise<void>((resolve) => (release = resolve)));
		return () => release();
	};
	let reads = 0;
	let writes = 0;
	let attempts = 0;
	// step: the manifest's reads and writes, plain or versioned, fail, hang and count alike
	const reading = (call: string) => async (path: string) => {
		if (path.endsWith('manifest.json')) {
			reads += 1;
			if (mode === 'fail') throw new Error('connection lost');
			if (mode === 'hang' || mode === 'hang-all') return new Promise(() => {});
			if (readGate) await readGate;
		}
		return base[call]!(path);
	};
	const writing = (call: string) => async (path: string, value: unknown, options?: unknown) => {
		if (!path.endsWith('manifest.json')) return base[call]!(path, value, options);
		attempts += 1;
		if (writesHang) return new Promise(() => {});
		const answer = await base[call]!(path, value, options);
		writes += 1;
		return answer;
	};
	const client = {
		...base,
		fsReadJson: reading('fsReadJson'),
		fsReadJsonVersioned: reading('fsReadJsonVersioned'),
		fsListDir: async (dir: string) => {
			if (mode === 'hang-all') return new Promise(() => {});
			if (listGate) await listGate;
			return base.fsListDir(dir);
		},
		fsWriteJson: writing('fsWriteJson'),
		fsWriteJsonVersioned: writing('fsWriteJsonVersioned'),
	};
	return {
		client: client as unknown as RocketRideClient,
		set: (next) => void (mode = next),
		hangWrites: (on) => void (writesHang = on),
		gateManifestReads: () => gate((g) => (readGate = g)),
		gateListings: () => gate((g) => (listGate = g)),
		manifestReads: () => reads,
		manifestWrites: () => writes,
		manifestWriteAttempts: () => attempts,
	};
}

/** One staged layer writing `content` to `path`. */
function layer(id: string, path: string, content: string): Layer {
	return { id, label: id, entries: new Map([[path, { kind: 'write', content, before: null, baseHash: null, stamp: 1 }]]) };
}

/** The two servers the staging tests below run against: one from before versions, and one that has them. */
for (const [server, versioned] of [['old server', false], ['versioned server', true]] as const) {
	/** One staging test against this server, its title prefixed with the server's kind. */
	const testOn = (name: string, fn: (t: TestContext) => Promise<void>) => test(`${server}: ${name}`, fn);
	/**
	 * A staging test whose path does not depend on the server having versions (the manifest read or write fails or
	 * hangs the same way on both, and the timing and reopen logic is the client's), so it runs on the old server only.
	 */
	const testOnOldServer = (name: string, fn: (t: TestContext) => Promise<void>) => {
		if (!versioned) testOn(name, fn);
	};

	testOn('load() with the server unreachable throws, and nothing is written afterwards; a manifest proven absent loads as an empty store, as before (R450)', async (t) => {
		const store = flakyStore(versioned);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
		const first = new StagingStore('test.app', 'r450-load');
		assert.equal(await first.load(), null, 'proven absent: nothing staged');
		await first.persist([layer('kept', 'a.ts', 'pending')]);
		const written = store.manifestWrites();
	
		// step: a second tab opens while the server does not answer: the load fails, never reads as empty
		const second = new StagingStore('test.app', 'r450-load');
		store.set('fail');
		await assert.rejects(second.load(), /could not be read from the server/);
		await assert.rejects(second.persist([]), StagingConflictError, 'still unreachable: not checked, not written');
		// step: the server answers again: the stored changes are not the ones this store saw (it saw none), so no overwrite
		store.set('ok');
		await assert.rejects(second.persist([]), /another tab or window/);
		assert.equal(store.manifestWrites(), written, 'nothing was written after the failed load');
		assert.deepEqual((await new StagingStore('test.app', 'r450-load').load())?.map((l) => l.id), ['kept'], 'the pending changes are intact');
	});
	
	testOn('an unverified store writes only over the manifest it last saw: a changed rev refuses with the reload sentence and writes nothing; an unchanged rev writes and the store is verified again (R450)', async (t) => {
		const store = flakyStore(versioned);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
		const mine = new StagingStore('test.app', 'r450-rev');
		await mine.load();
		await mine.persist([layer('mine', 'a.ts', 'one')]);
		mine.markUnverified();
		// step: another tab writes its own changes meanwhile
		const other = new StagingStore('test.app', 'r450-rev');
		await other.load();
		await other.persist([layer('other', 'b.ts', 'two')]);
		const written = store.manifestWrites();
		await assert.rejects(mine.persist([layer('mine', 'a.ts', 'three')]), (err: Error) => err instanceof StagingConflictError && /Reload to take those changes/.test(err.message));
		assert.equal(store.manifestWrites(), written, 'nothing written');
		assert.deepEqual((await new StagingStore('test.app', 'r450-rev').load())?.map((l) => l.id), ['other'], "the other tab's changes stand");
	
		// step: unchanged rev: the write goes through, and the store is verified again (no re-read before the next write)
		other.markUnverified();
		await other.persist([layer('other', 'b.ts', 'four')]);
		const reads = store.manifestReads();
		await other.persist([layer('other', 'b.ts', 'five')]);
		assert.equal(store.manifestReads(), reads, 'verified again: the next persist does not re-read the stored rev');
	});
	
	testOn('an unverified store and a manifest now absent: writable when it also saw none or never read one, refused when another tab committed or discarded what it saw (R450)', async (t) => {
		const store = flakyStore(versioned);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	
		// step: it last saw none (seenRev null): nothing to write over
		const saw = new StagingStore('test.app', 'r450-absent-none');
		await saw.load();
		saw.markUnverified();
		await saw.persist([layer('mine', 'a.ts', 'one')]);
		assert.deepEqual((await new StagingStore('test.app', 'r450-absent-none').load())?.map((l) => l.id), ['mine']);
	
		// step: it never read one (its load failed), and the manifest is proven absent now: nothing to write over
		const failed = new StagingStore('test.app', 'r450-absent-failed');
		store.set('fail');
		await assert.rejects(failed.load());
		store.set('ok');
		await failed.persist([layer('mine', 'a.ts', 'two')]);
		assert.deepEqual((await new StagingStore('test.app', 'r450-absent-failed').load())?.map((l) => l.id), ['mine']);
	
		// step: it last saw a rev, and another tab has since discarded those changes (the manifest is gone)
		const stale = new StagingStore('test.app', 'r450-absent-stale');
		await stale.load();
		await stale.persist([layer('stale', 'a.ts', 'three')]);
		stale.markUnverified();
		const discarder = new StagingStore('test.app', 'r450-absent-stale');
		await discarder.load();
		await discarder.sweep();
		const written = store.manifestWrites();
		await assert.rejects(stale.persist([layer('stale', 'a.ts', 'four')]), (err: Error) => err instanceof StagingConflictError && /another tab or window/.test(err.message));
		assert.equal(store.manifestWrites(), written, 'the stale layers are not brought back');
		assert.equal(await new StagingStore('test.app', 'r450-absent-stale').load(), null);
	});
	
	testOnOldServer('a scope switch whose currency check gets no answer in time reopens the kept workspace with its layers, and its store writes only over what it last saw (R450)', async (t) => {
		const store = flakyStore(versioned);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
		const A: WorkspaceScope = { kind: 'team', teamId: 'r450-a' };
		const B: WorkspaceScope = { kind: 'team', teamId: 'r450-b' };
		const switchTo = (scope: WorkspaceScope) => createWorkspace({ hostAppId: 'test.app', autoCommit: false, scope });
		const a = await switchTo(A);
		await a.view.write('apps/demo/r450.ts', 'staged');
		await switchTo(B);
	
		// step: the server stops answering the manifest read AND the directory listings: the switch back waits
		// its check limit, then the re-walk up to the same limit, and reopens what it kept with its tree
		store.set('hang-all');
		const started = Date.now();
		const back = await switchTo(A);
		const took = Date.now() - started;
		assert.ok(took >= STAGING_CHECK_TIMEOUT_MS - 50, 'it waited for the check limit');
		assert.ok(took < 2 * STAGING_CHECK_TIMEOUT_MS + 2_000, 'and returned although the listings never answered');
		assert.equal(back.view, a.view, 'the kept workspace, not a rebuild');
		assert.equal(back.view.changedPaths().has('apps/demo/r450.ts'), true, 'with its staged change');
	
		// step: meanwhile another tab wrote team A's staging: the kept store, now unverified, does not write over it
		store.set('ok');
		const otherTab = new StagingStore('test.app', stagingScopeKey(A));
		await otherTab.load();
		await otherTab.persist([layer('other', 'apps/demo/other.ts', 'theirs')]);
		await assert.rejects(back.view.write('apps/demo/r450.ts', 'more'), StagingConflictError);
		assert.deepEqual((await new StagingStore('test.app', stagingScopeKey(A)).load())?.map((l) => l.id), ['other']);
	});
	
	testOnOldServer("a currency check's time limit runs from the call: a write still in the store's queue cannot delay the answer (R450)", async (t) => {
		const store = flakyStore(versioned);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
		const staging = new StagingStore('test.app', 'r450-deadline');
		await staging.load();
		store.hangWrites(true);
		void staging.persist([layer('stuck', 'a.ts', 'x')]).catch(() => undefined);
		const started = Date.now();
		assert.equal(await staging.checkCurrent(200), 'unknown');
		assert.ok(Date.now() - started < 2_000, 'answered within its limit although the write ahead of it never finished');
	});
	
	testOn('discard on an unverified store whose stored changes another tab replaced refuses, keeps every layer here and deletes nothing; a commit that spends every layer does not delete them either (R450)', async (t) => {
		const store = flakyStore(versioned);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
		const scope: WorkspaceScope = { kind: 'team', teamId: 'r450-discard' };
		const switchTo = (to: WorkspaceScope) => createWorkspace({ hostAppId: 'test.app', autoCommit: false, scope: to });
		await (await switchTo(scope)).view.write('apps/demo/mine.ts', 'mine');
		// step: away and back while the manifest read fails: the check cannot tell, so the kept workspace reopens unverified
		await switchTo({ kind: 'team', teamId: 'r450-discard-away' });
		store.set('fail');
		const ws = await switchTo(scope);
		store.set('ok');
		// step: another tab replaces the stored pending changes
		const otherTab = new StagingStore('test.app', stagingScopeKey(scope));
		await otherTab.load();
		await otherTab.persist([layer('other', 'apps/demo/other.ts', 'theirs')]);
	
		await assert.rejects(ws.view.discard(), StagingConflictError);
		assert.equal(ws.view.changedPaths().has('apps/demo/mine.ts'), true, 'the layers stay here');
		assert.deepEqual((await new StagingStore('test.app', stagingScopeKey(scope)).load())?.map((l) => l.id), ['other'], "the other tab's changes stay stored");
	
		// step: commit all spends every layer; the files are written, the other tab's stored changes are not deleted
		const result = await ws.policy.commitAll();
		assert.equal(result.conflicts.length, 0);
		assert.deepEqual((await new StagingStore('test.app', stagingScopeKey(scope)).load())?.map((l) => l.id), ['other']);
	});
	
	testOnOldServer('a check that times out behind a persist in progress stops waiting, but a later save still waits for that persist: it never overtakes it (R450)', async (t) => {
		const store = flakyStore(versioned);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
		const staging = new StagingStore('test.app', 'r450-order');
		await staging.load();
		store.hangWrites(true);
		void staging.persist([layer('first', 'a.ts', 'one')]).catch(() => undefined);
		assert.equal(await staging.checkCurrent(100), 'unknown', 'the check stops waiting at its limit');
		const attempts = store.manifestWriteAttempts();
		void staging.persist([layer('second', 'a.ts', 'two')]).catch(() => undefined);
		await new Promise((resolve) => setTimeout(resolve, 400));
		assert.equal(store.manifestWriteAttempts(), attempts, 'the later save has not started: the first persist is still in progress');
	});
	
	testOn('discard takes its place in the order when it is called: on an unverified store a write called right after it survives, and a refusal puts every layer back (R450)', async (t) => {
		const store = flakyStore(versioned);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
		const scope: WorkspaceScope = { kind: 'team', teamId: 'r450-order-discard' };
		const switchTo = (to: WorkspaceScope) => createWorkspace({ hostAppId: 'test.app', autoCommit: false, scope: to });
		await (await switchTo(scope)).view.write('apps/demo/early.ts', 'early');
		await switchTo({ kind: 'team', teamId: 'r450-order-discard-away' });
		store.set('fail');
		const ws = await switchTo(scope);
		store.set('ok');
	
		// step: nothing else wrote the stored changes: the discard goes through, the write called after it stays
		const discarded = ws.view.discard();
		const written = ws.view.write('apps/demo/late.ts', 'late');
		await discarded;
		await written;
		assert.equal(ws.view.changedPaths().has('apps/demo/early.ts'), false, 'the discard took what was there before it');
		assert.equal(ws.view.changedPaths().has('apps/demo/late.ts'), true, 'the write called after it survives');
	});
	
	testOnOldServer('after a switch whose check could not tell, the re-walk that completes later drops the contents cached before the switch: the next read takes the server copy (R450)', async (t) => {
		const store = flakyStore(versioned);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
		const A: WorkspaceScope = { kind: 'team', teamId: 'r450-stale-a' };
		const switchTo = (to: WorkspaceScope) => createWorkspace({ hostAppId: 'test.app', autoCommit: false, scope: to });
		const PATH = 'apps/demo/c.ts';
		await store.client.fsWriteString(toScopedStorePath('.projects/.appdev/demo/c.ts', A), 'before');
		const a = await switchTo(A);
		assert.equal(await a.view.read(PATH), 'before', 'cached');
		await switchTo({ kind: 'team', teamId: 'r450-stale-b' });
		// step: a teammate changes the file while this workspace is away; the manifest read does not answer
		await store.client.fsWriteString(toScopedStorePath('.projects/.appdev/demo/c.ts', A), 'after');
		store.set('hang');
		// step: the listings are held too, so the re-walk is still running when the bounded switch returns
		const releaseListings = store.gateListings();
		const back = await switchTo(A);
		store.set('ok');
		// step: the walk completes only now, after the switch's deadline
		releaseListings();
		await new Promise((resolve) => setTimeout(resolve, 50));
		assert.equal(await back.view.read(PATH), 'after', 'the server copy, not the one cached before the switch');
	});
	
	testOn('during a discard on an unverified store the mode guard still sees the pending changes, and a refused discard keeps them pending (R450)', async (t) => {
		const store = flakyStore(versioned);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
		const scope: WorkspaceScope = { kind: 'team', teamId: 'r450-guard' };
		const switchTo = (to: WorkspaceScope) => createWorkspace({ hostAppId: 'test.app', autoCommit: false, scope: to });
		await (await switchTo(scope)).view.write('apps/demo/mine.ts', 'mine');
		await switchTo({ kind: 'team', teamId: 'r450-guard-away' });
		store.set('fail');
		const ws = await switchTo(scope);
		store.set('ok');
		// step: another tab replaces the stored changes, so this discard will be refused
		const otherTab = new StagingStore('test.app', stagingScopeKey(scope));
		await otherTab.load();
		await otherTab.persist([layer('other', 'apps/demo/other.ts', 'theirs')]);
	
		// step: hold the store's check, so the discard is in flight while the guard is asked
		const release = store.gateManifestReads();
		const discarded = ws.view.discard();
		await new Promise((resolve) => setTimeout(resolve, 50));
		assert.equal(ws.view.hasPendingChanges(), true, 'the guard still sees the pending changes while the discard waits on the store');
		await assert.rejects(ws.view.setWriteThrough(true), /uncommitted changes/, 'auto mode stays blocked');
		release();
		await assert.rejects(discarded, StagingConflictError);
		assert.equal(ws.view.hasPendingChanges(), true, 'refused: the changes are pending again');
	});
	
	testOnOldServer('after a successful discard that leaves committed history, a subscriber hears that nothing is pending (R450)', async (t) => {
		const store = flakyStore(versioned);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
		const ws = await createWorkspace({ hostAppId: 'test.app', autoCommit: false, scope: { kind: 'team', teamId: 'r450-notify' } });
		// step: committed history that a discard keeps (retained for Undo), then a pending change
		await ws.view.write('apps/demo/kept.ts', 'kept');
		await ws.view.commit({ retain: true });
		await ws.view.write('apps/demo/pending.ts', 'pending');
		let heard: boolean | undefined;
		const off = ws.view.subscribe(() => {
			heard = ws.view.hasPendingChanges();
		});
		await ws.view.discard();
		off();
		assert.equal(ws.view.hasPendingChanges(), false);
		assert.equal(heard, false, 'the last notification a subscriber heard says nothing is pending');
	});
	
	testOnOldServer("first boot with the server unreachable fails the workspace (the host's error state), never opens an empty one that then writes over the pending changes (R450)", async (t) => {
		const store = flakyStore(versioned);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
		const scope: WorkspaceScope = { kind: 'team', teamId: 'r450-boot' };
		const pending = new StagingStore('test.app', stagingScopeKey(scope));
		await pending.load();
		await pending.persist([layer('pending', 'apps/demo/p.ts', 'unsaved')]);
		const written = store.manifestWrites();
		store.set('fail');
		await assert.rejects(createWorkspace({ hostAppId: 'test.app', autoCommit: false, scope }), /could not be read from the server/);
		assert.equal(store.manifestWrites(), written, 'nothing written');
	});
}
