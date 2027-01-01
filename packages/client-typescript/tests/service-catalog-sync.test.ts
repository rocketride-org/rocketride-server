/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * The workspace node catalog as a cache of what the server serves
 * (client-common `syncServiceCatalog`). The schema files are each node's
 * full definition, fetched one node at a time and only where the node has
 * no file, no record, a different digest or list version, or no digest at
 * all; `.rocketride/services-sync.json` records what each file holds. The
 * sync never works through a link, writes every file whole, and runs one at
 * a time per workspace. The Python twin's tests
 * (`packages/client-python/tests/test_service_catalog_sync.py`) hold the
 * same cases. Cases that need a file symlink are skipped where the platform
 * refuses one (Windows without the privilege); Linux and macOS CI run them.
 */

import { afterEach, beforeEach, describe, expect, it } from '@jest/globals';
import * as crypto from 'crypto';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { syncServiceCatalog } from '../../client-common/typescript/src/provision';

// The module object itself: the sync's `import * as fs` reads its members from it at each call
const nodeFs = require('fs') as typeof fs;

let ws: string;

beforeEach(() => {
	ws = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-catalog-sync-'));
});

afterEach(() => {
	jest.restoreAllMocks();
	fs.rmSync(ws, { recursive: true, force: true });
});

/** Serves full definitions one node at a time, and records what it was asked. */
class FakeServer {
	asked: string[] = [];
	inFlight = 0;
	mostInFlight = 0;

	constructor(public definitions: Record<string, Record<string, unknown> | Error | undefined>) {}

	/** One node's full definition, after a short wait so concurrent fetches overlap. */
	getService = async (name: string): Promise<Record<string, unknown> | undefined> => {
		this.asked.push(name);
		this.inFlight++;
		this.mostInFlight = Math.max(this.mostInFlight, this.inFlight);
		try {
			await new Promise((resolve) => setTimeout(resolve, 10));
			const answer = this.definitions[name];
			if (answer instanceof Error) throw answer;
			return answer;
		} finally {
			this.inFlight--;
		}
	};
}

type Fetch = (name: string) => Promise<Record<string, unknown> | undefined>;

/** Run the sync as its callers do: the list, a fetcher, a progress sink and the list's version. */
function sync(root: string, services: Record<string, unknown>, fetch: Fetch, lines: string[] = [], version = 7): Promise<unknown> {
	// A sync that throws before its first await is a rejection here too
	return new Promise((resolve) => resolve(syncServiceCatalog(root, services, fetch, (line) => lines.push(line), { engineVersion: version })));
}

/** The sync's error, or null when it finished. */
function syncError(root: string, services: Record<string, unknown>, fetch: Fetch, lines: string[] = [], version = 7): Promise<unknown> {
	return sync(root, services, fetch, lines, version).then(
		() => null,
		(err: unknown) => err
	);
}

/** A service list: name -> summary carrying the given digest (null for a node the list gives no digest). */
function listing(digests: Record<string, string | null>): Record<string, Record<string, unknown>> {
	const services: Record<string, Record<string, unknown>> = {};
	for (const [name, digest] of Object.entries(digests)) {
		const entry: Record<string, unknown> = { title: name, classType: ['filter'], description: `The ${name} node. More.`, lanes: {} };
		if (digest !== null) entry.sha256 = digest;
		services[name] = entry;
	}
	return services;
}

/** A full definition, settings included. */
const definition = (name: string, marker = 'v1'): Record<string, unknown> => ({ title: name, properties: [{ name: 'setting', path: 'setting', marker }] });

const cachePath = (root: string, ...parts: string[]): string => path.join(root, '.rocketride', ...parts);
const schema = (root: string, name: string): unknown => JSON.parse(fs.readFileSync(cachePath(root, 'schema', `${name}.json`), 'utf-8'));
/** The sync record, or an empty one when the sync wrote none. */
const sidecar = (root: string): { format?: unknown; version: unknown; nodes: Record<string, Record<string, unknown>> } => (fs.existsSync(cachePath(root, 'services-sync.json')) ? JSON.parse(fs.readFileSync(cachePath(root, 'services-sync.json'), 'utf-8')) : { version: null, nodes: {} });
/** Each node's record as name -> `{sha256, version}`, the hash of its file left out. */
const records = (root: string): Record<string, Record<string, unknown>> => Object.fromEntries(Object.entries(sidecar(root).nodes).map(([name, record]) => [name, Object.fromEntries(Object.entries(record).filter(([key]) => key !== 'fileSha256'))]));
/** A sidecar of the current format whose records match the schema files on disk, each with its bytes' hash. */
function seedRecords(root: string, nodes: Record<string, Record<string, unknown>>, version = 7): void {
	const withHashes = Object.fromEntries(
		Object.entries(nodes).map(([name, record]) => [
			name,
			{
				...record,
				fileSha256: crypto
					.createHash('sha256')
					.update(fs.readFileSync(cachePath(root, 'schema', `${name}.json`)))
					.digest('hex'),
			},
		])
	);
	fs.writeFileSync(cachePath(root, 'services-sync.json'), JSON.stringify({ format: 2, version, nodes: withHashes }));
}
const catalog = (root: string): Record<string, Record<string, unknown>> => Object.fromEntries((JSON.parse(fs.readFileSync(cachePath(root, 'services-catalog.json'), 'utf-8')) as Array<Record<string, unknown>>).map((entry) => [entry.name as string, entry]));
const schemaListing = (root: string): string[] => fs.readdirSync(cachePath(root, 'schema')).sort();

/** Writes a workspace-relative file, creating its folders. */
function seed(root: string, rel: string, content = 'old'): void {
	fs.mkdirSync(path.dirname(path.join(root, rel)), { recursive: true });
	fs.writeFileSync(path.join(root, rel), content);
}

const read = (root: string, rel: string): string => fs.readFileSync(path.join(root, rel), 'utf-8');

/** Whether this platform lets the test create a link of `type` (a file symlink needs a privilege on Windows). */
function canLink(type: 'file' | 'junction'): boolean {
	const probe = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-link-probe-'));
	try {
		const target = path.join(probe, type === 'file' ? 'target.txt' : 'target');
		if (type === 'file') fs.writeFileSync(target, 'x');
		else fs.mkdirSync(target);
		fs.symlinkSync(target, path.join(probe, 'link'), type);
		return true;
	} catch {
		return false;
	} finally {
		fs.rmSync(probe, { recursive: true, force: true });
	}
}

const FILE_LINKS = canLink('file');
const DIR_LINKS = canLink('junction');

/** The platform's refusal stood in for: each named `fs` call on a path ending in `fileName` fails. */
function refuse(fileName: string, ...calls: Array<'unlinkSync' | 'rmSync' | 'rmdirSync'>): void {
	for (const call of calls) {
		const real = nodeFs[call] as (...args: unknown[]) => unknown;
		jest.spyOn(nodeFs, call).mockImplementation(((target: unknown, ...rest: unknown[]) => {
			if (String(target).endsWith(fileName)) throw new Error('EPERM: operation not permitted');
			return real.call(nodeFs, target, ...rest);
		}) as never);
	}
}

const FULL_NAMES = { 'rocketride.webhook': 'hw', 'rocketride.chat': 'hc' };
const fullServer = (): FakeServer => new FakeServer({ 'rocketride.webhook': definition('rocketride.webhook'), 'rocketride.chat': definition('rocketride.chat') });

describe('syncServiceCatalog: the index', () => {
	it('holds what a chooser reads and the digest, and nothing else', async () => {
		const services = listing({ a: 'ha', bare: null });
		Object.assign(services.a, { description: '<b>Reads</b> a store. Then more.', invoke: { llm: { min: 1, max: 1 } }, capabilities: 5, sourceKind: 'scan', icon: '3' });

		await sync(ws, services, new FakeServer({ a: definition('a'), bare: definition('bare') }).getService);

		expect(catalog(ws).a).toEqual({ name: 'a', classType: ['filter'], description: 'Reads a store.', lanes: {}, invoke: { llm: { min: 1, max: 1 } }, sha256: 'ha' });
		expect(catalog(ws).bare).toEqual({ name: 'bare', classType: ['filter'], description: 'The bare node.', lanes: {} });
	});
});

describe('syncServiceCatalog: the cache', () => {
	it('the first sync fetches every node, writes its definition and records each', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		const lines: string[] = [];

		const result = await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService, lines);

		expect([...server.asked].sort()).toEqual(['a', 'b']);
		// The definition as served, settings included: the list carries none
		expect(schema(ws, 'a')).toEqual(definition('a'));
		expect([sidecar(ws).format, sidecar(ws).version]).toEqual([2, 7]);
		expect(records(ws)).toEqual({ a: { sha256: 'ha', version: 7 }, b: { sha256: 'hb', version: 7 } });
		// Each record carries the hash of the very bytes written to its file
		expect(sidecar(ws).nodes.a?.fileSha256).toBe(
			crypto
				.createHash('sha256')
				.update(fs.readFileSync(cachePath(ws, 'schema', 'a.json')))
				.digest('hex')
		);
		expect(lines[lines.length - 1]).toBe('Service catalog synced (2 components): 2 fetched, 0 kept, 0 removed, 0 failed.');
		expect(result).toEqual({ fetched: 2, kept: 0, removed: 0, failed: [], skipped: [], notRemoved: [] });
	});

	it('a second sync with unchanged digests fetches nothing and rewrites no schema file', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService);
		// A file the sync rewrote would be a new file
		const before = fs.statSync(cachePath(ws, 'schema', 'a.json'), { bigint: true });
		server.asked = [];
		const lines: string[] = [];

		const result = await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService, lines);

		expect(server.asked).toEqual([]);
		const after = fs.statSync(cachePath(ws, 'schema', 'a.json'), { bigint: true });
		expect([after.ino, after.mtimeNs]).toEqual([before.ino, before.mtimeNs]);
		expect(lines[lines.length - 1]).toBe('Service catalog synced (2 components): 0 fetched, 2 kept, 0 removed, 0 failed.');
		expect(result).toEqual({ fetched: 0, kept: 2, removed: 0, failed: [], skipped: [], notRemoved: [] });
	});

	it('one changed digest fetches exactly that node', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService);
		server.asked = [];
		server.definitions.b = definition('b', 'v2');

		await sync(ws, listing({ a: 'ha', b: 'hb2' }), server.getService);

		expect(server.asked).toEqual(['b']);
		expect(schema(ws, 'b')).toEqual(definition('b', 'v2'));
		expect(records(ws).b).toEqual({ sha256: 'hb2', version: 7 });
	});

	it('a node dropped from the list loses its file and its record', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService);
		const lines: string[] = [];

		await sync(ws, listing({ a: 'ha' }), server.getService, lines);

		expect(schemaListing(ws)).toEqual(['a.json']);
		expect(records(ws)).toEqual({ a: { sha256: 'ha', version: 7 } });
		expect(lines[lines.length - 1]).toBe('Service catalog synced (1 components): 0 fetched, 1 kept, 1 removed, 0 failed.');
	});

	it('a failed fetch keeps the old file, is named, and is retried next time', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService);
		server.definitions.b = new Error('connection lost');
		server.definitions.c = undefined;
		server.asked = [];
		const lines: string[] = [];

		const result = await sync(ws, listing({ a: 'ha', b: 'hb2', c: 'hc' }), server.getService, lines);

		expect([...server.asked].sort()).toEqual(['b', 'c']);
		expect(schema(ws, 'b')).toEqual(definition('b'));
		expect(fs.existsSync(cachePath(ws, 'schema', 'c.json'))).toBe(false);
		// b keeps the record of the file it still has; the top-level version stays until no node fails
		expect(records(ws)).toEqual({ a: { sha256: 'ha', version: 7 }, b: { sha256: 'hb', version: 7 } });
		expect(lines).toContain('Could not fetch the definition of b (connection lost); kept its previous schema file.');
		expect(lines).toContain('Could not fetch the definition of c (the server returned no definition); it has no schema file.');
		expect(lines[lines.length - 1]).toBe('Service catalog synced (3 components): 0 fetched, 1 kept, 0 removed, 2 failed.');
		expect(result).toEqual({ fetched: 0, kept: 1, removed: 0, failed: ['b', 'c'], skipped: [], notRemoved: [] });

		server.definitions.b = definition('b', 'v2');
		server.definitions.c = definition('c');
		server.asked = [];

		await sync(ws, listing({ a: 'ha', b: 'hb2', c: 'hc' }), server.getService);

		expect([...server.asked].sort()).toEqual(['b', 'c']);
		expect(schema(ws, 'b')).toEqual(definition('b', 'v2'));
		expect(Object.keys(sidecar(ws).nodes).sort()).toEqual(['a', 'b', 'c']);
	});

	it('a node the list gives no digest is fetched every time', async () => {
		const server = new FakeServer({ a: definition('a'), bare: definition('bare') });
		await sync(ws, listing({ a: 'ha', bare: null }), server.getService);
		server.asked = [];

		await sync(ws, listing({ a: 'ha', bare: null }), server.getService);

		expect(server.asked).toEqual(['bare']);
		expect('bare' in sidecar(ws).nodes).toBe(false);
	});

	it('a node fetched under another list version is fetched again, and only it', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService, [], 8);
		// a was fetched under version 7, b under 8: the version is kept per node
		seedRecords(ws, { a: { sha256: 'ha', version: 7 }, b: { sha256: 'hb', version: 8 } });
		server.asked = [];

		await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService, [], 8);

		expect(server.asked).toEqual(['a']);
		expect(sidecar(ws).version).toBe(8);
		expect(records(ws)).toEqual({ a: { sha256: 'ha', version: 8 }, b: { sha256: 'hb', version: 8 } });
	});

	it('a failed fetch after a version change is retried next time', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService, [], 7);
		server.definitions.b = new Error('connection lost');

		await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService, [], 8);

		// The digest did not change: b's record still names the version its file was fetched under
		expect(records(ws).b).toEqual({ sha256: 'hb', version: 7 });
		expect(sidecar(ws).version).toBe(7);
		server.definitions.b = definition('b', 'v2');
		server.asked = [];

		await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService, [], 8);

		expect(server.asked).toEqual(['b']);
		expect(schema(ws, 'b')).toEqual(definition('b', 'v2'));
		expect(sidecar(ws).version).toBe(8);
	});

	it('records the digest the server served and does not write it into the file', async () => {
		// The list was read before a publish; the single-node answer is the newer version, and says so
		const server = new FakeServer({ a: { ...definition('a', 'v2'), sha256: 'ha2' } });

		await sync(ws, listing({ a: 'ha' }), server.getService);

		expect(schema(ws, 'a')).toEqual(definition('a', 'v2'));
		expect(records(ws).a).toEqual({ sha256: 'ha2', version: 7 });
	});

	it('no more than four fetches are in flight', async () => {
		const digests = Object.fromEntries(Array.from({ length: 10 }, (_, i) => [`n${i}`, `h${i}`]));
		const server = new FakeServer(Object.fromEntries(Object.keys(digests).map((name) => [name, definition(name)])));

		await sync(ws, listing(digests), server.getService);

		expect(server.asked).toHaveLength(10);
		expect(server.mostInFlight).toBe(4);
	});
});

describe('syncServiceCatalog: the schema folder holds exactly what the server serves', () => {
	it('removes older files and folders after a rename to full names', async () => {
		seed(ws, '.rocketride/schema/webhook.json', JSON.stringify(definition('webhook')));
		seed(ws, '.rocketride/services-sync.json', JSON.stringify({ version: 7, nodes: { webhook: { sha256: 'h' } } }));
		seed(ws, '.rocketride/schema/webhook/services.json');
		seed(ws, '.rocketride/schema/deep/one/two/x.json');
		seed(ws, '.rocketride/schema/notes.txt');
		const lines: string[] = [];

		const error = await syncError(ws, listing(FULL_NAMES), fullServer().getService, lines);

		expect(error).toBeNull();
		expect(schemaListing(ws)).toEqual(['rocketride.chat.json', 'rocketride.webhook.json']);
		expect(Object.keys(sidecar(ws).nodes).sort()).toEqual(['rocketride.chat', 'rocketride.webhook']);
		expect(Object.keys(catalog(ws)).sort()).toEqual(['rocketride.chat', 'rocketride.webhook']);
		// Each top-level entry removed counts once: webhook.json, webhook/, deep/ and notes.txt
		expect(lines[lines.length - 1]).toBe('Service catalog synced (2 components): 2 fetched, 0 kept, 4 removed, 0 failed.');
	});

	it('touches nothing outside the schema folder', async () => {
		seed(ws, '.rocketride/schema/webhook/services.json');
		seed(ws, '.rocketride/docs/x.md', 'docs');
		seed(ws, '.rocketride/client/rocketride.tgz', 'tgz');
		seed(ws, '.rocketride/keep.txt', 'keep');
		seed(ws, 'beside.txt', 'beside');

		const error = await syncError(ws, listing(FULL_NAMES), fullServer().getService);

		expect(error).toBeNull();
		expect(read(ws, '.rocketride/docs/x.md')).toBe('docs');
		expect(read(ws, '.rocketride/client/rocketride.tgz')).toBe('tgz');
		expect(read(ws, '.rocketride/keep.txt')).toBe('keep');
		expect(read(ws, 'beside.txt')).toBe('beside');
		expect(fs.readdirSync(cachePath(ws)).sort()).toEqual(['client', 'docs', 'keep.txt', 'schema', 'services-catalog.json', 'services-sync.json']);
	});

	it('replaces an expected name present as a folder with the file', async () => {
		seed(ws, '.rocketride/schema/rocketride.chat.json/inside.json');
		// A record matching the list: a folder must not pass for a current schema file
		seed(ws, '.rocketride/services-sync.json', JSON.stringify({ version: 7, nodes: { 'rocketride.chat': { sha256: 'hc' } } }));

		const error = await syncError(ws, listing(FULL_NAMES), fullServer().getService);

		expect(error).toBeNull();
		expect(fs.statSync(cachePath(ws, 'schema', 'rocketride.chat.json')).isFile()).toBe(true);
		expect(schema(ws, 'rocketride.chat')).toEqual(definition('rocketride.chat'));
	});

	// Creating a file symlink needs a privilege on Windows: skipped where the platform refuses one
	(FILE_LINKS ? it : it.skip)('unlinks a symlink to a file outside the folder and leaves its target', async () => {
		seed(ws, 'outside.json', 'target');
		fs.mkdirSync(cachePath(ws, 'schema'), { recursive: true });
		fs.symlinkSync(path.join(ws, 'outside.json'), cachePath(ws, 'schema', 'link.json'), 'file');

		const error = await syncError(ws, listing(FULL_NAMES), fullServer().getService);

		expect(error).toBeNull();
		expect(schemaListing(ws)).toEqual(['rocketride.chat.json', 'rocketride.webhook.json']);
		expect(read(ws, 'outside.json')).toBe('target');
	});

	(DIR_LINKS ? it : it.skip)('unlinks a link to a folder outside without deleting what it points at', async () => {
		seed(ws, 'outside/kept.txt', 'kept');
		fs.mkdirSync(cachePath(ws, 'schema'), { recursive: true });
		fs.symlinkSync(path.join(ws, 'outside'), cachePath(ws, 'schema', 'linked'), 'junction');

		const error = await syncError(ws, listing(FULL_NAMES), fullServer().getService);

		expect(error).toBeNull();
		expect(schemaListing(ws)).toEqual(['rocketride.chat.json', 'rocketride.webhook.json']);
		expect(read(ws, 'outside/kept.txt')).toBe('kept');
	});

	it('names an entry it cannot remove and goes on', async () => {
		seed(ws, '.rocketride/schema/notes.txt');
		const lines: string[] = [];
		refuse('notes.txt', 'unlinkSync', 'rmSync');

		const error = await syncError(ws, listing(FULL_NAMES), fullServer().getService, lines);

		expect(error).toBeNull();
		expect(lines).toContain('Could not remove notes.txt from .rocketride/schema (EPERM: operation not permitted).');
		expect(lines[lines.length - 1]).toBe('Service catalog synced (2 components): 2 fetched, 0 kept, 0 removed, 0 failed.');
	});
});

/**
 * The cache boundary: the sync never works through a link. Each case puts a
 * sentinel tree OUTSIDE the workspace (beside it, in the temp folder) and
 * asserts it is byte-identical after the sync.
 */
describe('syncServiceCatalog: the cache boundary', () => {
	let outside: string;
	let workspace: string;

	beforeEach(() => {
		// ws (the suite's temp folder) holds both: the workspace, and the tree outside it
		workspace = path.join(ws, 'ws');
		outside = path.join(ws, 'outside');
		fs.mkdirSync(workspace);
		for (const [rel, text] of [
			['sentinel.txt', 'S1'],
			['Documents/doc1.txt', 'D1'],
			['Documents/deep/doc2.txt', 'D2'],
			['rocketride.chat.json', 'OUTSIDE-CHAT'],
			['services-catalog.json', 'OUTSIDE-CATALOG'],
			['services-sync.json', 'OUTSIDE-SIDECAR'],
			['schema/precious/doc.txt', 'P'],
		]) {
			fs.mkdirSync(path.dirname(path.join(outside, rel)), { recursive: true });
			fs.writeFileSync(path.join(outside, rel), text);
		}
	});

	/** Every path under `folder` with its bytes (null for a folder), links not followed. */
	function tree(folder: string): Record<string, string | null> {
		const found: Record<string, string | null> = {};
		const walk = (dir: string): void => {
			for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
				const full = path.join(dir, entry.name);
				const rel = path.relative(folder, full);
				if (entry.isDirectory()) {
					found[rel] = null;
					walk(full);
				} else {
					found[rel] = fs.readFileSync(full).toString('base64');
				}
			}
		};
		walk(folder);
		return found;
	}

	for (const linked of ['.rocketride', '.rocketride/schema']) {
		(DIR_LINKS ? it : it.skip)(`refuses a linked ${linked} before anything is touched`, async () => {
			if (linked === '.rocketride/schema') fs.mkdirSync(path.join(workspace, '.rocketride'));
			const folder = path.join(workspace, ...linked.split('/'));
			fs.symlinkSync(outside, folder, 'junction');
			const before = tree(outside);
			const server = fullServer();
			const lines: string[] = [];

			const error = await syncError(workspace, listing(FULL_NAMES), server.getService, lines);

			expect(tree(outside)).toEqual(before);
			expect(server.asked).toEqual([]);
			const message = `${folder} is a link; the service catalog is not synced through a link.`;
			expect(lines).toEqual([message]);
			// By its name: the case runs on a sync that has no such error too
			expect((error as Error | null)?.name).toBe('ServiceCatalogSyncRefused');
			expect((error as Error | null)?.message).toBe(message);
		});
	}

	it('refuses a schema folder that is a file, and keeps it', async () => {
		seed(workspace, '.rocketride/schema', 'a file');
		const lines: string[] = [];

		const error = await syncError(workspace, listing(FULL_NAMES), fullServer().getService, lines);

		const message = `${cachePath(workspace, 'schema')} is not a folder; the service catalog is not synced.`;
		expect(lines).toEqual([message]);
		expect((error as Error | null)?.name).toBe('ServiceCatalogSyncRefused');
		expect((error as Error | null)?.message).toBe(message);
		expect(read(workspace, '.rocketride/schema')).toBe('a file');
		expect(fs.readdirSync(cachePath(workspace))).toEqual(['schema']);
	});

	for (const name of ['...', '. ', 'd ']) {
		(DIR_LINKS ? it : it.skip)(`names a link called ${JSON.stringify(name)} and leaves it alone`, async () => {
			const schemaDir = cachePath(workspace, 'schema');
			fs.mkdirSync(schemaDir, { recursive: true });
			fs.symlinkSync(outside, path.join(schemaDir, name), 'junction');
			const before = tree(outside);
			const lines: string[] = [];

			const error = await syncError(workspace, listing(FULL_NAMES), fullServer().getService, lines);

			expect(error).toBeNull();
			expect(tree(outside)).toEqual(before);
			expect(fs.readdirSync(schemaDir)).toContain(name);
			expect(lines).toContain(`Skipped '${name}' in .rocketride/schema: a name that ends in a dot or a space cannot be removed safely on Windows; remove it by hand.`);
		});
	}

	(DIR_LINKS ? it : it.skip)('fails a node whose name is held by a link it cannot remove, and writes nothing to it', async () => {
		const schemaDir = cachePath(workspace, 'schema');
		fs.mkdirSync(schemaDir, { recursive: true });
		fs.symlinkSync(outside, path.join(schemaDir, 'rocketride.chat.json'), 'junction');
		const before = tree(outside);
		const server = fullServer();
		const lines: string[] = [];
		refuse('rocketride.chat.json', 'unlinkSync', 'rmSync', 'rmdirSync');

		const error = await syncError(workspace, listing(FULL_NAMES), server.getService, lines);

		expect(error).toBeNull();
		// The definition was fetched before the removals, and nothing is written through what holds its name
		expect([...server.asked].sort()).toEqual(['rocketride.chat', 'rocketride.webhook']);
		expect(lines).toContain('Could not write the schema file of rocketride.chat: what holds its name could not be removed.');
		expect(lines[lines.length - 1]).toBe('Service catalog synced (2 components): 1 fetched, 0 kept, 0 removed, 1 failed.');
		expect(tree(outside)).toEqual(before);
	});

	// Creating a file symlink needs a privilege on Windows: skipped where the platform refuses one
	(FILE_LINKS ? it : it.skip)('never writes through a file symlink at a node name it cannot remove', async () => {
		const schemaDir = cachePath(workspace, 'schema');
		fs.mkdirSync(schemaDir, { recursive: true });
		fs.symlinkSync(path.join(outside, 'rocketride.chat.json'), path.join(schemaDir, 'rocketride.chat.json'), 'file');
		const before = tree(outside);
		refuse('rocketride.chat.json', 'unlinkSync', 'rmSync');

		expect(await syncError(workspace, listing(FULL_NAMES), fullServer().getService)).toBeNull();
		expect(tree(outside)).toEqual(before);
	});

	(DIR_LINKS ? it : it.skip)('unlinks a link deep inside a stray folder without following it', async () => {
		const deep = cachePath(workspace, 'schema', 'old', 'deep');
		fs.mkdirSync(deep, { recursive: true });
		fs.writeFileSync(path.join(deep, 'f.txt'), 'x');
		fs.symlinkSync(outside, path.join(deep, 'link'), 'junction');
		const before = tree(outside);

		expect(await syncError(workspace, listing(FULL_NAMES), fullServer().getService)).toBeNull();
		expect(schemaListing(workspace)).toEqual(['rocketride.chat.json', 'rocketride.webhook.json']);
		expect(tree(outside)).toEqual(before);
	});

	it('replaces a hard link at an expected name and never writes through it', async () => {
		fs.mkdirSync(cachePath(workspace, 'schema'), { recursive: true });
		fs.linkSync(path.join(outside, 'rocketride.chat.json'), cachePath(workspace, 'schema', 'rocketride.chat.json'));
		// A record that matches in every other way: the list's digest and version, and the hash of the very bytes
		// the file holds. Only that the file shares its bytes with a name outside makes the sync fetch it
		seedRecords(workspace, { 'rocketride.chat': { sha256: 'hc', version: 7 } });
		const before = tree(outside);
		const server = fullServer();

		const error = await syncError(workspace, listing(FULL_NAMES), server.getService);

		expect(error).toBeNull();
		expect(tree(outside)).toEqual(before);
		expect([...server.asked].sort()).toEqual(['rocketride.chat', 'rocketride.webhook']);
		expect(schema(workspace, 'rocketride.chat')).toEqual(definition('rocketride.chat'));
		expect(fs.lstatSync(cachePath(workspace, 'schema', 'rocketride.chat.json')).nlink).toBe(1);
	});

	it('replaces a hard-linked catalog and sync record and never writes through them', async () => {
		fs.mkdirSync(cachePath(workspace), { recursive: true });
		fs.linkSync(path.join(outside, 'services-catalog.json'), cachePath(workspace, 'services-catalog.json'));
		fs.linkSync(path.join(outside, 'services-sync.json'), cachePath(workspace, 'services-sync.json'));
		const before = tree(outside);

		const error = await syncError(workspace, listing(FULL_NAMES), fullServer().getService);

		expect(error).toBeNull();
		expect(tree(outside)).toEqual(before);
		expect(Object.keys(catalog(workspace)).sort()).toEqual(['rocketride.chat', 'rocketride.webhook']);
		expect(Object.keys(sidecar(workspace).nodes).sort()).toEqual(['rocketride.chat', 'rocketride.webhook']);
		expect(fs.lstatSync(cachePath(workspace, 'services-catalog.json')).nlink).toBe(1);
		expect(fs.lstatSync(cachePath(workspace, 'services-sync.json')).nlink).toBe(1);
	});
});

describe('syncServiceCatalog: every file is written whole', () => {
	it('a failed write leaves the old file whole and no temporary file', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService);
		const old = read(ws, '.rocketride/schema/b.json');
		server.definitions.b = definition('b', 'v2');
		const realRename = nodeFs.renameSync;
		const realWrite = nodeFs.writeFileSync;
		// The disk refuses the file's last step (full, a lock): the target is never reached
		jest.spyOn(nodeFs, 'renameSync').mockImplementation(((source: fs.PathLike, target: fs.PathLike) => {
			if (String(target).endsWith('b.json')) throw new Error('ENOSPC: no space left on device');
			realRename(source, target);
		}) as never);
		// A sync that writes in place truncates the file first and then fails mid-write
		jest.spyOn(nodeFs, 'writeFileSync').mockImplementation(((target: fs.PathOrFileDescriptor, data: string | NodeJS.ArrayBufferView, options?: fs.WriteFileOptions) => {
			if (String(target).endsWith('b.json')) {
				realWrite(target, '');
				throw new Error('ENOSPC: no space left on device');
			}
			realWrite(target, data, options);
		}) as never);
		const lines: string[] = [];

		const error = await syncError(ws, listing({ a: 'ha', b: 'hb2' }), server.getService, lines);

		jest.restoreAllMocks();
		expect(error).toBeNull();
		expect(read(ws, '.rocketride/schema/b.json')).toBe(old);
		expect(schemaListing(ws)).toEqual(['a.json', 'b.json']);
		expect(lines).toContain('Could not fetch the definition of b (ENOSPC: no space left on device); kept its previous schema file.');
		// b keeps its old record, so the next sync fetches it again
		expect(records(ws).b).toEqual({ sha256: 'hb', version: 7 });
	});

	it('cleans up only the temporary files the sync makes', async () => {
		seed(ws, '.rocketride/.services-catalog.json.123-abcd1234.rr-sync-tmp', 'half');
		seed(ws, '.rocketride/.services-sync.json.123-0badf00d.rr-sync-tmp', 'half');
		// Not a name the sync gives a temporary file: someone else's, and it stays
		seed(ws, '.rocketride/notes.rr-sync-tmp', 'mine');
		seed(ws, '.rocketride/schema/.a.json.123-abcd1234.rr-sync-tmp', 'half');

		const error = await syncError(ws, listing({ a: 'ha' }), new FakeServer({ a: definition('a') }).getService);

		expect(error).toBeNull();
		expect(fs.readdirSync(cachePath(ws)).sort()).toEqual(['notes.rr-sync-tmp', 'schema', 'services-catalog.json', 'services-sync.json']);
		expect(read(ws, '.rocketride/notes.rr-sync-tmp')).toBe('mine');
		expect(schemaListing(ws)).toEqual(['a.json']);
	});

	it('writes a cache file whole when the platform takes only part of a write at a time', async () => {
		const realWrite = nodeFs.writeSync;
		// The platform takes at most 16 bytes per call (a file-size limit, a full disk): the rest must still go
		jest.spyOn(nodeFs, 'writeSync').mockImplementation(((fd: number, buffer: Buffer, offset?: number, length?: number) => {
			const start = offset ?? 0;
			const count = Math.min(16, length ?? buffer.length - start);
			return realWrite(fd, buffer, start, count);
		}) as never);

		await sync(ws, listing({ a: 'ha' }), new FakeServer({ a: definition('a') }).getService);

		jest.restoreAllMocks();
		expect(schema(ws, 'a')).toEqual(definition('a'));
		expect(records(ws)).toEqual({ a: { sha256: 'ha', version: 7 } });
	});
});

describe('syncServiceCatalog: a file is current only when it holds the bytes its record was written for', () => {
	it('fetches a schema file edited by hand again', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService);
		seed(ws, '.rocketride/schema/a.json', 'edited');
		server.asked = [];

		await sync(ws, listing({ a: 'ha', b: 'hb' }), server.getService);

		// The folder holds what the server serves
		expect(server.asked).toEqual(['a']);
		expect(schema(ws, 'a')).toEqual(definition('a'));
	});

	for (const [id, text] of [
		['no-format', JSON.stringify({ version: 7, nodes: { a: { sha256: 'ha', version: 7 } } })],
		['no-file-hash', JSON.stringify({ format: 2, version: 7, nodes: { a: { sha256: 'ha', version: 7 } } })],
		['other-format', JSON.stringify({ format: 3, version: 7, nodes: { a: { sha256: 'ha', version: 7, fileSha256: 'x' } } })],
		['a-list', JSON.stringify(['not', 'a', 'record'])],
		['not-json', 'not json at all'],
	]) {
		it(`reads a sidecar it does not recognise (${id}) as fetch again, never as an error`, async () => {
			const server = new FakeServer({ a: definition('a') });
			await sync(ws, listing({ a: 'ha' }), server.getService);
			fs.writeFileSync(cachePath(ws, 'services-sync.json'), text);
			server.asked = [];

			const error = await syncError(ws, listing({ a: 'ha' }), server.getService);

			expect(error).toBeNull();
			expect(server.asked).toEqual(['a']);
			expect(sidecar(ws).format).toBe(2);
		});
	}

	it('leaves no file trusted under a record it does not match when two syncs write at once', async () => {
		const older = Buffer.from(JSON.stringify(definition('a', 'v1'), null, 2), 'utf-8');
		const realRename = nodeFs.renameSync;
		jest.spyOn(nodeFs, 'renameSync').mockImplementation(((source: fs.PathLike, target: fs.PathLike) => {
			realRename(source, target);
			if (String(target).endsWith('a.json')) {
				// Another process's sync, which read the list before a publish, renames its own a.json over this one
				// after this sync wrote the file and before it writes the record: the writes of two syncs interleave
				fs.writeFileSync(target, older);
			}
		}) as never);
		await sync(ws, listing({ a: 'h2' }), new FakeServer({ a: definition('a', 'v2') }).getService);
		jest.restoreAllMocks();
		const later = new FakeServer({ a: definition('a', 'v2') });

		await sync(ws, listing({ a: 'h2' }), later.getService);

		// The file and the record came from different syncs: the file is fetched again, never kept under h2
		expect(later.asked).toEqual(['a']);
		expect(schema(ws, 'a')).toEqual(definition('a', 'v2'));
	});

	it('leaves a file replaced by a sync that stopped before its record to be fetched again', async () => {
		const server = new FakeServer({ a: definition('a', 'v1') });
		await sync(ws, listing({ a: 'h1' }), server.getService);
		server.definitions.a = definition('a', 'v2');
		const realRename = nodeFs.renameSync;
		jest.spyOn(nodeFs, 'renameSync').mockImplementation(((source: fs.PathLike, target: fs.PathLike) => {
			// The sync stops after the schema file is replaced and before its record is written
			if (String(target).endsWith('services-sync.json')) throw new Error('the sync stopped here');
			realRename(source, target);
		}) as never);
		await syncError(ws, listing({ a: 'h2' }), server.getService);
		jest.restoreAllMocks();
		expect(schema(ws, 'a')).toEqual(definition('a', 'v2'));
		server.definitions.a = definition('a', 'v1');
		server.asked = [];

		// The list names h1 again (the version was withdrawn): the old record must not vouch for the new file
		await sync(ws, listing({ a: 'h1' }), server.getService);

		expect(server.asked).toEqual(['a']);
		expect(schema(ws, 'a')).toEqual(definition('a', 'v1'));
	});
});

describe('syncServiceCatalog: nothing outlives the sync', () => {
	it('stops on an error that escapes a fetch, and no fetch outlives it', async () => {
		let slowEnded = false;
		const fetch: Fetch = async (name) => {
			if (name === 'bad') throw new Error('refused');
			try {
				await new Promise((resolve) => setTimeout(resolve, 200));
				return definition(name);
			} finally {
				slowEnded = true;
			}
		};
		// A progress sink that fails: the error is not one node's, it ends the sync
		const progress = (line: string): void => {
			if (line.startsWith('Could not fetch')) throw new Error('the sink failed');
		};

		const error = await new Promise((resolve) => resolve(syncServiceCatalog(ws, listing({ bad: 'hx', slow: 'hs' }), fetch, progress, { engineVersion: 7 }))).then(
			() => null,
			(err: unknown) => err
		);
		const endedWhenTheSyncReturned = slowEnded;
		await new Promise((resolve) => setTimeout(resolve, 400));

		expect((error as Error | null)?.message).toBe('the sink failed');
		expect(endedWhenTheSyncReturned).toBe(true);
		expect(fs.existsSync(cachePath(ws, 'schema', 'slow.json'))).toBe(false);
	});

	it('a cancelled sync still ends cancelled and writes nothing', async () => {
		// A stray the cleanup would remove: a cancelled sync removes nothing either
		seed(ws, '.rocketride/schema/old.json');
		const controller = new AbortController();
		const lines: string[] = [];
		// The sync is cancelled while the definition is fetched (an editor whose connection changed)
		const fetch: Fetch = async (name) => {
			controller.abort(new Error('cancelled'));
			await new Promise((resolve) => setTimeout(resolve, 10));
			return definition(name);
		};

		const error = await new Promise((resolve) => resolve(syncServiceCatalog(ws, listing({ a: 'ha' }), fetch, (line) => lines.push(line), { engineVersion: 7, signal: controller.signal }))).then(
			() => null,
			(err: unknown) => err
		);

		expect((error as Error | null)?.message).toBe('cancelled');
		expect(schemaListing(ws)).toEqual(['old.json']);
		expect(fs.existsSync(cachePath(ws, 'services-sync.json'))).toBe(false);
		expect(fs.existsSync(cachePath(ws, 'services-catalog.json'))).toBe(false);
		expect(lines).toEqual([]);
	});
});

describe('syncServiceCatalog: an entry that vanished, a pipe in place of a file', () => {
	it('takes an entry gone before its removal as removed, and does not report it', async () => {
		seed(ws, '.rocketride/schema/gone.txt');
		const realUnlink = nodeFs.unlinkSync;
		jest.spyOn(nodeFs, 'unlinkSync').mockImplementation(((target: fs.PathLike) => {
			// Another process removed it between the listing and the removal
			if (String(target).endsWith('gone.txt')) {
				realUnlink(target);
				throw Object.assign(new Error('ENOENT: no such file or directory'), { code: 'ENOENT' });
			}
			realUnlink(target);
		}) as never);
		const lines: string[] = [];

		const error = await syncError(ws, listing({ a: 'ha' }), new FakeServer({ a: definition('a') }).getService, lines);

		expect(error).toBeNull();
		expect(lines.some((line) => line.includes('gone.txt'))).toBe(false);
		expect(schemaListing(ws)).toEqual(['a.json']);
	});

	// A named pipe exists on Linux and macOS only: skipped on Windows, which has none
	(process.platform === 'win32' ? it.skip : it)('does not read a pipe in place of the sync record, nor wait on it', async () => {
		const { execFileSync, spawn } = await import('child_process');
		fs.mkdirSync(cachePath(ws, 'schema'), { recursive: true });
		const pipe = cachePath(ws, 'services-sync.json');
		execFileSync('mkfifo', [pipe]);
		// Opens the pipe's other end only once the sync opened it for reading, and then waits 5 s: a sync
		// that reads the pipe takes at least that long. The limit below is 3 s, not 1: on a loaded runner a
		// sync that never touched the pipe took 1.1 s (macOS, CI run 50233674424), and 2 s still part the two
		const writer = spawn(process.execPath, ['-e', `const fs=require('fs');const end=Date.now()+10000;(function poll(){try{const fd=fs.openSync(${JSON.stringify(pipe)},fs.constants.O_WRONLY|fs.constants.O_NONBLOCK);process.stdout.write('opened');setTimeout(()=>{fs.writeSync(fd,'{}');fs.closeSync(fd);},5000);}catch{if(Date.now()<end)setTimeout(poll,50);}})();`], { stdio: ['ignore', 'pipe', 'ignore'] });
		let said = '';
		writer.stdout.on('data', (chunk) => (said += String(chunk)));
		try {
			const error = await syncError(ws, listing({ a: 'ha' }), new FakeServer({ a: definition('a') }).getService);

			// A sync that opened the pipe to read it would have let the writer in, which then says so: it never did
			expect(said).toBe('');
			expect(error).toBeNull();
		} finally {
			writer.kill();
		}
	});
});

describe('syncServiceCatalog: a folder swapped for a link while the definitions are fetched', () => {
	(DIR_LINKS ? it : it.skip)('refuses the sync, and nothing lands outside the workspace', async () => {
		const workspace = path.join(ws, 'ws');
		const outside = path.join(ws, 'outside');
		fs.mkdirSync(workspace);
		fs.mkdirSync(path.join(outside, 'Documents'), { recursive: true });
		fs.writeFileSync(path.join(outside, 'sentinel.txt'), 'S1');
		fs.writeFileSync(path.join(outside, 'Documents', 'doc1.txt'), 'D1');
		const before = fs.readdirSync(outside).sort();
		const schemaDir = cachePath(workspace, 'schema');
		let swapped = false;
		const fetch: Fetch = async (name) => {
			if (!swapped) {
				// Another local process swaps the checked folder for a link while the sync waits on the server
				fs.rmdirSync(schemaDir);
				fs.symlinkSync(outside, schemaDir, 'junction');
				swapped = true;
			}
			return definition(name);
		};
		const lines: string[] = [];

		const error = await syncError(workspace, listing(FULL_NAMES), fetch, lines);

		expect(fs.readdirSync(outside).sort()).toEqual(before);
		expect(fs.readFileSync(path.join(outside, 'sentinel.txt'), 'utf-8')).toBe('S1');
		const message = `${schemaDir} is a link; the service catalog is not synced through a link.`;
		expect((error as Error | null)?.name).toBe('ServiceCatalogSyncRefused');
		expect((error as Error | null)?.message).toBe(message);
		expect(lines[lines.length - 1]).toBe(message);
	});
});

describe('syncServiceCatalog: what the record, the cleanup and the writes must not get wrong', () => {
	it('reads a sync record nested deeper than the parser goes as fetch again', async () => {
		const server = new FakeServer({ a: definition('a') });
		await sync(ws, listing({ a: 'ha' }), server.getService);
		fs.writeFileSync(cachePath(ws, 'services-sync.json'), '['.repeat(100_000) + ']'.repeat(100_000));
		server.asked = [];

		const error = await syncError(ws, listing({ a: 'ha' }), server.getService);

		expect(error).toBeNull();
		expect(server.asked).toEqual(['a']);
		expect(sidecar(ws).format).toBe(2);
	});

	/**
	 * Whether a new folder beside the tests' workspaces takes two names that
	 * differ only in case for one file. The probe runs in a folder of its own,
	 * removed after, so no file of anyone else's is touched.
	 */
	function ignoresCase(): boolean {
		const probe = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-case-probe-'));
		try {
			fs.writeFileSync(path.join(probe, 'case-probe'), 'x');
			return fs.existsSync(path.join(probe, 'CASE-PROBE'));
		} finally {
			fs.rmSync(probe, { recursive: true, force: true });
		}
	}

	const IGNORES_CASE = ignoresCase();

	// Runs where the folder ignores case (Windows and macOS by default): elsewhere OCR.json and ocr.json are two files
	(IGNORES_CASE ? it : it.skip)('leaves a kept file whose name differs only in case in place', async () => {
		const server = new FakeServer({ ocr: definition('ocr') });
		await sync(ws, listing({ ocr: 'h' }), server.getService);
		fs.renameSync(cachePath(ws, 'schema', 'ocr.json'), cachePath(ws, 'schema', 'OCR.json'));
		server.asked = [];

		const result = (await sync(ws, listing({ ocr: 'h' }), server.getService)) as { kept: number; removed: number };

		// The file the decision read and kept is the one the cleanup leaves in place
		expect(server.asked).toEqual([]);
		expect([result.kept, result.removed]).toEqual([1, 0]);
		expect(schemaListing(ws)).toEqual(['OCR.json']);
		expect(schema(ws, 'ocr')).toEqual(definition('ocr'));
	});

	// Runs where the folder tells case apart (Linux by default, or a case-sensitive folder on Windows or macOS)
	(IGNORES_CASE ? it.skip : it)('removes a file whose name differs from a node file only in case where case counts', async () => {
		const server = new FakeServer({ ocr: definition('ocr') });
		await sync(ws, listing({ ocr: 'h' }), server.getService);
		seed(ws, '.rocketride/schema/OCR.json', '{"stale": true}');
		server.asked = [];

		const result = (await sync(ws, listing({ ocr: 'h' }), server.getService)) as { kept: number; removed: number };

		// OCR.json is a file of its own beside ocr.json: a stray, not the node's file
		expect(server.asked).toEqual([]);
		expect([result.kept, result.removed]).toEqual([1, 1]);
		expect(schemaListing(ws)).toEqual(['ocr.json']);
		expect(schema(ws, 'ocr')).toEqual(definition('ocr'));
	});

	it('puts an entry that cannot be removed in the result', async () => {
		seed(ws, '.rocketride/schema/notes.txt');
		refuse('notes.txt', 'unlinkSync', 'rmSync');

		const result = await sync(ws, listing({ a: 'ha' }), new FakeServer({ a: definition('a') }).getService);

		expect(result).toEqual({ fetched: 1, kept: 0, removed: 0, failed: [], skipped: [], notRemoved: ['notes.txt'] });
	});

	it('still replaces an old file it cannot read', async () => {
		const server = new FakeServer({ a: definition('a') });
		await sync(ws, listing({ a: 'ha' }), server.getService);
		server.definitions.a = definition('a', 'v2');
		const target = cachePath(ws, 'schema', 'a.json');
		const denied = (): Error => Object.assign(new Error('EACCES: permission denied'), { code: 'EACCES' });
		const realRead = nodeFs.readFileSync;
		const realOpen = nodeFs.openSync;
		// The old file cannot be read (a permission), while its folder still lets it be replaced
		jest.spyOn(nodeFs, 'readFileSync').mockImplementation(((file: fs.PathOrFileDescriptor, options?: unknown) => {
			if (String(file) === target) throw denied();
			return realRead(file, options as never);
		}) as never);
		jest.spyOn(nodeFs, 'openSync').mockImplementation(((file: fs.PathLike, flags: fs.OpenMode, mode?: fs.Mode) => {
			if (String(file) === target && typeof flags === 'number' && (flags & (fs.constants.O_WRONLY | fs.constants.O_RDWR)) === 0) throw denied();
			return realOpen(file, flags, mode);
		}) as never);
		const lines: string[] = [];

		const error = await syncError(ws, listing({ a: 'ha2' }), server.getService, lines);

		jest.restoreAllMocks();
		expect(error).toBeNull();
		expect(schema(ws, 'a')).toEqual(definition('a', 'v2'));
		expect(lines[lines.length - 1]).toBe('Service catalog synced (1 components): 1 fetched, 0 kept, 0 removed, 0 failed.');
	});

	it('goes on with the siblings of a child gone during the cleanup', async () => {
		seed(ws, '.rocketride/schema/old/x.txt');
		seed(ws, '.rocketride/schema/old/y.txt');
		const realUnlink = nodeFs.unlinkSync;
		jest.spyOn(nodeFs, 'unlinkSync').mockImplementation(((target: fs.PathLike) => {
			// Another sync clearing the same folder removed x.txt between the listing and this removal
			if (String(target).endsWith('x.txt')) {
				realUnlink(target);
				throw Object.assign(new Error('ENOENT: no such file or directory'), { code: 'ENOENT' });
			}
			realUnlink(target);
		}) as never);
		const lines: string[] = [];

		const error = await syncError(ws, listing({ a: 'ha' }), new FakeServer({ a: definition('a') }).getService, lines);

		expect(error).toBeNull();
		expect(schemaListing(ws)).toEqual(['a.json']);
		expect(lines[lines.length - 1]).toBe('Service catalog synced (1 components): 1 fetched, 0 kept, 1 removed, 0 failed.');
	});
});
