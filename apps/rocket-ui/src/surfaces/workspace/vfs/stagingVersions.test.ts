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

// =============================================================================
// Staging's manifest writes and sweep are conditioned on the manifest's version
// =============================================================================

/**
 * StagingStore against a store that implements `ifVersion` exactly as the
 * server's rrext_store does (fs_get_json `withVersion`, fs_put_json and
 * fs_delete `ifVersion`, the STORE_VERSION_MISMATCH refusal): a writer that
 * lands between the store's read and its write is refused, never overwritten,
 * whether the store is verified or not. And the pairs: a server without
 * versions (no `version` in its answers) keeps the re-read before an
 * unverified store's write; a client without the versioned calls does too.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ConnectionManager } from 'shell';
import type { RocketRideClient } from 'shell';
import { StagingConflictError, StagingStore } from 'shared/modules/vfs/staging';
import type { Layer } from 'shared/modules/vfs/stagedFileSystem';

/** The server's refusal of a conditional write or delete, as the SDK throws it (a CommandException carrying the code). */
function mismatch(path: string): Error {
	return Object.assign(new Error(`${path} was not written: it changed since it was read`), { code: 'STORE_VERSION_MISMATCH' });
}

/**
 * An in-memory store with versions, applying `ifVersion` as the server does: a string writes or deletes only while
 * the file is at that version (absent is a mismatch), null writes only while there is none, no key is unconditional.
 * Every write moves the path's version on (a counter that survives deletes). `between` runs once, inside the next
 * manifest write, before it is checked: the other tab's write that lands in the window. `loseNextAnswer` stores the next
 * manifest write and then fails it in transit (a lost answer); `failNextDelete` fails the next manifest delete in transit,
 * deleting nothing; `loseNextDeleteAnswer` deletes and then fails in transit. `afterNextManifestRead` runs work (another
 * tab's) after the next manifest read has taken its answer, before the caller acts on it. A conditional delete of a file
 * gone is a mismatch, as the server answers it.
 */
function versionedStore(): {
	client: RocketRideClient;
	between: (write: () => void) => void;
	put: (path: string, value: unknown) => void;
	manifestReads: () => number;
	manifestWrites: () => number;
	exists: (path: string) => boolean;
	failReads: (on: boolean) => void;
	unreadableCreates: (on: boolean) => void;
	loseNextAnswer: () => void;
	failNextDelete: () => void;
	loseNextDeleteAnswer: () => void;
	afterNextManifestRead: (work: () => Promise<void>) => void;
} {
	const files = new Map<string, string>();
	const versions = new Map<string, number>();
	let pending: (() => void) | undefined;
	let failing = false;
	let createsUnreadable = false;
	let answerLost = false;
	let deleteFails = false;
	let deleteAnswerLost = false;
	let afterRead: (() => Promise<void>) | undefined;
	let reads = 0;
	let writes = 0;
	const put = (path: string, text: string): string => {
		files.set(path, text);
		const next = (versions.get(path) ?? 0) + 1;
		versions.set(path, next);
		return `v${next}`;
	};
	const read = (path: string): string => {
		if (failing && path.endsWith('manifest.json')) throw new Error('connection lost');
		const text = files.get(path);
		if (text === undefined) throw new Error(`File not found: ${path}`);
		return text;
	};
	const current = (path: string): string | null => (files.has(path) ? `v${versions.get(path)}` : null);
	const writeJson = async (path: string, value: unknown, options?: { ifVersion?: string | null }): Promise<string | null> => {
		if (path.endsWith('manifest.json')) {
			writes += 1;
			const land = pending;
			pending = undefined;
			land?.();
		}
		const ifVersion = options?.ifVersion;
		if (ifVersion !== undefined && current(path) !== ifVersion) throw mismatch(path);
		const version = put(path, JSON.stringify(value));
		if (answerLost && path.endsWith('manifest.json')) {
			answerLost = false;
			throw new Error('connection lost');
		}
		// step: as the server answers: null for an unconditional write, and for a create it could not read back
		if (ifVersion === undefined || (ifVersion === null && createsUnreadable)) return null;
		return version;
	};
	const client = {
		fsReadJson: async (path: string) => {
			if (path.endsWith('manifest.json')) reads += 1;
			return JSON.parse(read(path));
		},
		fsReadJsonVersioned: async (path: string) => {
			if (!path.endsWith('manifest.json')) return { value: JSON.parse(read(path)), version: current(path)! };
			reads += 1;
			// step: the answer is taken now; the other tab's work lands after it, before the caller acts on it
			const work = afterRead;
			afterRead = undefined;
			let answer: { value: unknown; version: string } | undefined;
			let failure: unknown;
			try {
				answer = { value: JSON.parse(read(path)), version: current(path)! };
			} catch (err) {
				failure = err;
			}
			if (work) await work();
			if (answer === undefined) throw failure;
			return answer;
		},
		fsWriteJsonVersioned: writeJson,
		fsWriteJson: async (path: string, value: unknown, options?: { ifVersion?: string | null }) => void (await writeJson(path, value, options)),
		fsDelete: async (path: string, options?: { ifVersion?: string }) => {
			if (deleteFails && path.endsWith('manifest.json')) {
				deleteFails = false;
				throw new Error('connection lost');
			}
			// step: as the server: conditional, a file gone is not the version read; unconditional, not found
			if (options?.ifVersion !== undefined) {
				if (current(path) !== options.ifVersion) throw mismatch(path);
			} else read(path);
			files.delete(path);
			if (deleteAnswerLost && path.endsWith('manifest.json')) {
				deleteAnswerLost = false;
				throw new Error('connection lost');
			}
		},
		fsReadMany: async (paths: string[]) => paths.map((path) => (files.has(path) ? { ok: true, data: new TextEncoder().encode(files.get(path)) } : { ok: false })),
		fsWriteString: async (path: string, text: string) => void put(path, text),
		fsListDir: async (dir: string) => ({
			entries: [...files.keys()].filter((path) => path.startsWith(`${dir}/`) && !path.slice(dir.length + 1).includes('/')).map((path) => ({ name: path.slice(dir.length + 1), type: 'file' })),
		}),
		fsRmdir: async (dir: string) => {
			for (const path of [...files.keys()]) if (path.startsWith(`${dir}/`)) files.delete(path);
		},
	};
	return {
		client: client as unknown as RocketRideClient,
		between: (write) => void (pending = write),
		put: (path, value) => void put(path, JSON.stringify(value)),
		manifestReads: () => reads,
		manifestWrites: () => writes,
		exists: (path) => files.has(path),
		failReads: (on) => void (failing = on),
		unreadableCreates: (on) => void (createsUnreadable = on),
		loseNextAnswer: () => void (answerLost = true),
		failNextDelete: () => void (deleteFails = true),
		loseNextDeleteAnswer: () => void (deleteAnswerLost = true),
		afterNextManifestRead: (work) => void (afterRead = work),
	};
}

/** One staged layer writing `content` to `path`. */
function layer(id: string, path: string, content: string): Layer {
	return { id, label: id, entries: new Map([[path, { kind: 'write', content, before: null, baseHash: null, stamp: 1 }]]) };
}

/** The ids of the layers stored for a scope, as a fresh tab loads them. */
async function storedIds(scope: string): Promise<string[] | undefined> {
	return (await new StagingStore('test.app', scope).load())?.map((l) => l.id);
}

/** Whether an error is the staging refusal with the sentences a person reads. */
const refusedWithReload = (err: unknown): boolean => err instanceof StagingConflictError && /changed in another tab or window since this one last read them/.test(err.message) && /Reload to take those changes/.test(err.message);

test("a writer that lands between an unverified store's re-read and its write is refused, never overwritten (the window the rev re-read left open)", async (t) => {
	const store = versionedStore();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	const mine = new StagingStore('test.app', 'versions-reread');
	// step: its load fails, so it holds no version: its persist re-reads first, and proves the manifest absent
	store.failReads(true);
	await assert.rejects(mine.load());
	store.failReads(false);
	const reads = store.manifestReads();

	// step: another tab creates the manifest after that re-read, before the write lands
	store.between(() => store.put('.staging/test.app/versions-reread/manifest.json', { version: 1, rev: 'other-rev', layers: [] }));
	await assert.rejects(mine.persist([layer('mine', 'a.ts', 'one')]), refusedWithReload);
	assert.equal(store.manifestReads(), reads + 1, 'it did re-read before writing');
	assert.equal((await store.client.fsReadJson<{ rev: string }>('.staging/test.app/versions-reread/manifest.json')).rev, 'other-rev', "the other tab's manifest stands");
});

test("a writer that lands between a store's last write and its next is refused by the store, never overwritten", async (t) => {
	const store = versionedStore();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	const mine = new StagingStore('test.app', 'versions-window');
	await mine.load();
	await mine.persist([layer('mine', 'a.ts', 'one')]);
	mine.markUnverified();

	// step: the store's write is conditioned on the manifest it last saw; another tab writes inside the window
	store.between(() => store.put('.staging/test.app/versions-window/manifest.json', { version: 1, rev: 'other-rev', layers: [] }));
	await assert.rejects(mine.persist([layer('mine', 'a.ts', 'two')]), refusedWithReload);
	assert.deepEqual(await storedIds('versions-window'), undefined, "the other tab's manifest stands (it holds no layers)");
});

test('two verified tabs: the second write over the first tab\'s newer manifest is refused, and the first tab keeps writing', async (t) => {
	const store = versionedStore();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	const a = new StagingStore('test.app', 'versions-tabs');
	const b = new StagingStore('test.app', 'versions-tabs');
	await a.load();
	await b.load();
	await a.persist([layer('a', 'a.ts', 'one')]);

	await assert.rejects(b.persist([layer('b', 'b.ts', 'two')]), refusedWithReload);
	assert.deepEqual(await storedIds('versions-tabs'), ['a']);
	await a.persist([layer('a', 'a.ts', 'three')]);
	assert.deepEqual(await storedIds('versions-tabs'), ['a'], 'the first tab still holds the version it wrote');
});

test('a store that saw no manifest is refused when another tab creates one before its first write', async (t) => {
	const store = versionedStore();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	const mine = new StagingStore('test.app', 'versions-create');
	assert.equal(await mine.load(), null);
	const other = new StagingStore('test.app', 'versions-create');
	await other.load();
	await other.persist([layer('other', 'b.ts', 'theirs')]);

	await assert.rejects(mine.persist([layer('mine', 'a.ts', 'mine')]), refusedWithReload);
	assert.deepEqual(await storedIds('versions-create'), ['other']);
});

test('an unverified store holding a version writes without re-reading, and still refuses a manifest that moved on', async (t) => {
	const store = versionedStore();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	const mine = new StagingStore('test.app', 'versions-noread');
	await mine.load();
	await mine.persist([layer('mine', 'a.ts', 'one')]);
	mine.markUnverified();
	const reads = store.manifestReads();
	await mine.persist([layer('mine', 'a.ts', 'two')]);
	assert.equal(store.manifestReads(), reads, 'the backend checks the version: no re-read');
	assert.equal(mine.isVerified(), true);

	const other = new StagingStore('test.app', 'versions-noread');
	await other.load();
	await other.persist([layer('other', 'b.ts', 'theirs')]);
	mine.markUnverified();
	await assert.rejects(mine.persist([layer('mine', 'a.ts', 'three')]), refusedWithReload);
	assert.deepEqual(await storedIds('versions-noread'), ['other']);
});

test("a verified store's sweep over a manifest another tab wrote since is refused and deletes nothing, blobs included", async (t) => {
	const store = versionedStore();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	const mine = new StagingStore('test.app', 'versions-sweep');
	await mine.load();
	await mine.persist([layer('mine', 'a.ts', 'one')]);
	const other = new StagingStore('test.app', 'versions-sweep');
	await other.load();
	await other.persist([layer('other', 'b.ts', 'theirs')]);

	await assert.rejects(mine.sweep(), refusedWithReload);
	assert.deepEqual(await storedIds('versions-sweep'), ['other'], "the other tab's layers load whole: their blobs are still there");

	// step: the tab that wrote last sweeps at its own version
	await other.sweep();
	assert.equal(store.exists('.staging/test.app/versions-sweep/manifest.json'), false);
});

// =============================================================================
// Old/new pairs
// =============================================================================

/** The versioned store as a server from before versions: no `version` in any answer, `ifVersion` ignored. */
function oldServer(): ReturnType<typeof versionedStore> {
	const store = versionedStore();
	const base = store.client as unknown as Record<string, (...args: unknown[]) => Promise<unknown>>;
	const client = {
		...base,
		fsReadJsonVersioned: async (path: string) => ({ value: await base.fsReadJson!(path) }),
		fsWriteJsonVersioned: async (path: string, value: unknown) => {
			await base.fsWriteJson!(path, value);
			return undefined;
		},
		fsWriteJson: async (path: string, value: unknown) => base.fsWriteJson!(path, value),
		fsDelete: async (path: string) => base.fsDelete!(path),
	};
	return { ...store, client: client as unknown as RocketRideClient };
}

test('new client, old server: an unverified store re-reads before every write and never writes over a changed manifest', async (t) => {
	const store = oldServer();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	const mine = new StagingStore('test.app', 'versions-old-server');
	await mine.load();
	await mine.persist([layer('mine', 'a.ts', 'one')]);

	// step: verified, against a server without versions: it writes as before, with no re-read
	const reads = store.manifestReads();
	await mine.persist([layer('mine', 'a.ts', 'two')]);
	assert.equal(store.manifestReads(), reads);

	// step: unverified: it re-reads first, and a changed manifest is refused with nothing written
	mine.markUnverified();
	const other = new StagingStore('test.app', 'versions-old-server');
	await other.load();
	await other.persist([layer('other', 'b.ts', 'theirs')]);
	const written = store.manifestWrites();
	await assert.rejects(mine.persist([layer('mine', 'a.ts', 'three')]), refusedWithReload);
	assert.equal(store.manifestWrites(), written, 'never an unconditional write on an unverified store');
	assert.ok(store.manifestReads() > reads, 're-read before the write');
	assert.deepEqual(await storedIds('versions-old-server'), ['other']);
});

test('a client without the versioned calls (a host older than this app) reads and writes as before, re-reading on an unverified store', async (t) => {
	const store = versionedStore();
	const { fsReadJsonVersioned: _read, fsWriteJsonVersioned: _write, ...older } = store.client as unknown as Record<string, unknown>;
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => older as unknown as RocketRideClient);
	const mine = new StagingStore('test.app', 'versions-old-client');
	await mine.load();
	await mine.persist([layer('mine', 'a.ts', 'one')]);
	mine.markUnverified();
	const other = new StagingStore('test.app', 'versions-old-client');
	await other.load();
	await other.persist([layer('other', 'b.ts', 'theirs')]);

	const written = store.manifestWrites();
	await assert.rejects(mine.persist([layer('mine', 'a.ts', 'two')]), refusedWithReload);
	assert.equal(store.manifestWrites(), written);
	assert.deepEqual(await storedIds('versions-old-client'), ['other']);
});

test('a create the server could not read back answers a null version: the store re-reads before its next write, and is never degraded to unconditional writes', async (t) => {
	const store = versionedStore();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	const mine = new StagingStore('test.app', 'versions-null-create');
	assert.equal(await mine.load(), null, 'no manifest: nothing yet says the server has versions');
	store.unreadableCreates(true);
	await mine.persist([layer('mine', 'a.ts', 'one')]);
	store.unreadableCreates(false);

	// step: its own manifest stands: the next write re-reads (rev unchanged), takes the version, and writes
	const reads = store.manifestReads();
	await mine.persist([layer('mine', 'a.ts', 'two')]);
	assert.equal(store.manifestReads(), reads + 1, 're-read once, since the create answered no version');

	// step: from then on its writes are conditional: another tab's write is never overwritten
	const other = new StagingStore('test.app', 'versions-null-create');
	await other.load();
	await other.persist([layer('other', 'b.ts', 'theirs')]);
	await assert.rejects(mine.persist([layer('mine', 'a.ts', 'three')]), refusedWithReload);
	assert.deepEqual(await storedIds('versions-null-create'), ['other']);
});

for (const [name, make] of [
	['server with versions', versionedStore],
	['server without versions', oldServer],
] as const) {
	test(`${name}: a store that saw no manifest deletes nothing on a sweep, so another tab's manifest and blobs stay`, async (t) => {
		const store = make();
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
		const scope = `versions-sweep-none-${name.replace(/ /g, '-')}`;
		const mine = new StagingStore('test.app', scope);
		assert.equal(await mine.load(), null);
		const other = new StagingStore('test.app', scope);
		await other.load();
		await other.persist([layer('other', 'b.ts', 'theirs')]);

		await mine.sweep();

		const stored = await new StagingStore('test.app', scope).load();
		assert.deepEqual(stored?.map((l) => l.id), ['other'], "the other tab's manifest stands");
		assert.equal(stored?.[0]?.entries.get('b.ts')?.kind, 'write', 'and its blobs: the staged write loads whole');
	});
}

// =============================================================================
// A failed delete keeps the blobs; a write whose answer was lost is settled by the next check
// =============================================================================

/** Whether an error is the retryable refusal of a change that could not be checked. */
const refusedUnchecked = (err: unknown): boolean => err instanceof StagingConflictError && /could not be reached/.test(err.message);

test('a sweep whose manifest delete fails in transit is refused before any blob goes, and a later sweep finishes it', async (t) => {
	const store = versionedStore();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	const mine = new StagingStore('test.app', 'versions-delete-fails');
	await mine.load();
	await mine.persist([layer('mine', 'a.ts', 'staged')]);

	store.failNextDelete();
	await assert.rejects(mine.sweep(), refusedUnchecked);
	assert.equal(mine.isVerified(), false, 'it checks again next time');
	const stored = await new StagingStore('test.app', 'versions-delete-fails').load();
	assert.deepEqual(stored?.map((l) => l.id), ['mine'], 'the manifest stands');
	const kept = stored?.[0]?.entries.get('a.ts');
	assert.equal(kept?.kind === 'write' ? kept.content : undefined, 'staged', 'and every blob it names: the staged write loads whole');

	await mine.sweep();
	assert.equal(store.exists('.staging/test.app/versions-delete-fails/manifest.json'), false);
});

test('a save whose answer was lost after the server stored it is followed by a save with no conflict', async (t) => {
	const store = versionedStore();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	const mine = new StagingStore('test.app', 'versions-lost-save');
	await mine.load();
	await mine.persist([layer('mine', 'a.ts', 'one')]);

	store.loseNextAnswer();
	await assert.rejects(mine.persist([layer('mine', 'a.ts', 'two')]), /connection lost/);
	await mine.persist([layer('mine', 'a.ts', 'three')]);

	const stored = (await new StagingStore('test.app', 'versions-lost-save').load())?.[0]?.entries.get('a.ts');
	assert.equal(stored?.kind === 'write' ? stored.content : undefined, 'three');
});

test('a lost answer followed by another tab writing the manifest still refuses this tab, save and discard alike', async (t) => {
	const store = versionedStore();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	const mine = new StagingStore('test.app', 'versions-lost-then-other');
	await mine.load();
	await mine.persist([layer('mine', 'a.ts', 'one')]);
	store.loseNextAnswer();
	await assert.rejects(mine.persist([layer('mine', 'a.ts', 'two')]), /connection lost/);

	const other = new StagingStore('test.app', 'versions-lost-then-other');
	await other.load();
	await other.persist([layer('other', 'b.ts', 'theirs')]);

	await assert.rejects(mine.persist([layer('mine', 'a.ts', 'three')]), refusedWithReload);
	assert.deepEqual(await storedIds('versions-lost-then-other'), ['other']);
});

test('a discard after a create whose answer was lost deletes that manifest; one after a create that never landed deletes nothing', async (t) => {
	const store = versionedStore();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);

	// step: the create landed and its answer was lost: the sweep finds this tab's own manifest and deletes it
	const landed = new StagingStore('test.app', 'versions-lost-create');
	assert.equal(await landed.load(), null);
	store.loseNextAnswer();
	await assert.rejects(landed.persist([layer('mine', 'a.ts', 'one')]), /connection lost/);
	assert.equal(store.exists('.staging/test.app/versions-lost-create/manifest.json'), true, 'stored, answer lost');
	await landed.sweep();
	assert.equal(store.exists('.staging/test.app/versions-lost-create/manifest.json'), false, 'the discard deleted it');
	assert.equal(await new StagingStore('test.app', 'versions-lost-create').load(), null, 'nothing comes back on reload');

	// step: the create's outcome was unknown, and another tab wrote the manifest since: refused, nothing deleted
	const lost = new StagingStore('test.app', 'versions-lost-create-other');
	assert.equal(await lost.load(), null);
	store.loseNextAnswer();
	await assert.rejects(lost.persist([layer('mine', 'a.ts', 'one')]), /connection lost/);
	const other = new StagingStore('test.app', 'versions-lost-create-other');
	await other.load();
	await other.persist([layer('other', 'b.ts', 'theirs')]);
	await assert.rejects(lost.sweep(), refusedWithReload);
	assert.deepEqual(await storedIds('versions-lost-create-other'), ['other']);
});

test('a sweep retried after its delete landed but lost the answer deletes nothing: a manifest and blob another tab created since its read stay', async (t) => {
	const store = versionedStore();
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store.client);
	const scope = 'versions-retried-sweep';
	const mine = new StagingStore('test.app', scope);
	await mine.load();
	await mine.persist([layer('mine', 'a.ts', 'mine')]);

	// step: the conditional delete lands, its answer is lost: the sweep is refused and must be retried
	store.loseNextDeleteAnswer();
	await assert.rejects(mine.sweep(), refusedUnchecked);
	assert.equal(store.exists(`.staging/test.app/${scope}/manifest.json`), false, 'the delete landed');

	// step: the retry reads the manifest absent; another tab creates its manifest and blob right after that read
	store.afterNextManifestRead(async () => {
		const other = new StagingStore('test.app', scope);
		await other.load();
		await other.persist([layer('other', 'b.ts', 'theirs')]);
	});
	await mine.sweep();

	const stored = await new StagingStore('test.app', scope).load();
	assert.deepEqual(stored?.map((l) => l.id), ['other'], "the other tab's manifest stands");
	const theirs = stored?.[0]?.entries.get('b.ts');
	assert.equal(theirs?.kind === 'write' ? theirs.content : undefined, 'theirs', 'and its blob: the staged file loads');
});
