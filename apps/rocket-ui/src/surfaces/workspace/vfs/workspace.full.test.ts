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

// The staging cases whose verdict rides on real time: each measures how long a currency check took
// (Date.now) against its limit. They run under rocket-ui:test-full; the rest are in workspace.test.ts.

import assert from 'node:assert/strict';
import { beforeEach, mock, test } from 'node:test';
import type { TestContext } from 'node:test';
import { ConnectionManager } from 'shell';
import type { RocketRideClient } from 'shell';
import { StagingConflictError, StagingStore } from 'shared/modules/vfs/staging';
import { createWorkspace, STAGING_CHECK_TIMEOUT_MS, stagingScopeKey } from './workspace';
import type { WorkspaceScope } from './workspace';
import type { Layer } from 'shared/modules/vfs/stagedFileSystem';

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

/**
 * Each case starts with the workspace on a scope none of them uses, as it did in workspace.test.ts, where the
 * cases between them switched scopes: a switch to the scope already open returns that workspace as it is, so
 * the second server's run would otherwise reopen the first one's.
 */
beforeEach(async () => {
	const neutral = mock.method(ConnectionManager.getInstance(), 'getClient', () => storeClient());
	try {
		await createWorkspace({ hostAppId: 'test.app', autoCommit: false, scope: { kind: 'team', teamId: 'full-neutral' } });
	} finally {
		neutral.mock.restore();
	}
});

/** The two servers every staging test below runs against: one from before versions, and one that has them. */
for (const [server, versioned] of [['old server', false], ['versioned server', true]] as const) {
	/** One staging test against this server, its title prefixed with the server's kind. */
	const testOn = (name: string, fn: (t: TestContext) => Promise<void>) => test(`${server}: ${name}`, fn);

	testOn('a scope switch whose currency check gets no answer in time reopens the kept workspace with its layers, and its store writes only over what it last saw (R450)', async (t) => {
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
	
	testOn("a currency check's time limit runs from the call: a write still in the store's queue cannot delay the answer (R450)", async (t) => {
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
}
