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
 * full definition, fetched one node at a time and only where the node is
 * missing or its digest (`sha256` on the list entry) differs from what
 * `.rocketride/services-sync.json` records. The index is built from the
 * list and carries what a chooser reads (sourceKind and capabilities
 * included). The Python twin's tests
 * (`packages/client-python/tests/test_service_catalog_sync.py`) hold the
 * same cases. Everything runs against a temp workspace with no server.
 */

import { afterEach, beforeEach, describe, expect, it } from '@jest/globals';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { syncServiceCatalog } from '../../client-common/typescript/src/provision';

let ws: string;

beforeEach(() => {
	ws = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-catalog-sync-'));
});

afterEach(() => {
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

/** A service list: name -> summary carrying the given digest (null for a node the list gives no digest). */
function listing(digests: Record<string, string | null>): Record<string, unknown> {
	const services: Record<string, unknown> = {};
	for (const [name, digest] of Object.entries(digests)) {
		const entry: Record<string, unknown> = { title: name, classType: ['filter'], description: `The ${name} node. More.`, lanes: {} };
		if (digest !== null) entry.sha256 = digest;
		services[name] = entry;
	}
	return services;
}

/** A full definition, settings included. */
const definition = (name: string, marker = 'v1'): Record<string, unknown> => ({ title: name, properties: [{ name: 'setting', path: 'setting', marker }] });

const schemaPath = (name: string): string => path.join(ws, '.rocketride', 'schema', `${name}.json`);
const schema = (name: string): unknown => JSON.parse(fs.readFileSync(schemaPath(name), 'utf-8'));
const sidecar = (): { version: unknown; nodes: Record<string, unknown> } => JSON.parse(fs.readFileSync(path.join(ws, '.rocketride', 'services-sync.json'), 'utf-8'));

/** Two components as `getService(name)` serves each: the display fields, and the configuration schema the list's summary form leaves out. */
const DEFINITIONS: Record<string, Record<string, unknown>> = {
	agent_source: {
		title: 'Agent',
		classType: ['source'],
		description: 'The entry point of an agent. It takes a prompt from whoever starts it. More text.',
		lanes: { _source: ['questions', 'text'] },
		sourceKind: 'dispatched',
		capabilities: 5,
		invoke: { onComplete: { min: 0, max: 1 } },
		properties: [{ name: 'type', path: 'type', type: 'constant', default: 'agent_source' }],
		params: [],
	},
	depth_estimate: {
		title: 'Depth Estimation',
		classType: ['filter'],
		description: 'Estimates depth.',
		lanes: { image: ['image'] },
		properties: [{ name: 'max_edge', path: 'max_edge', type: 'integer', default: 640 }],
		params: [{ field: 'max_edge', type: 'integer', default: 640, minimum: 1 }],
	},
};

/** Sync the list of DEFINITIONS (summaries with digests), each definition served one at a time; read back the index. */
async function syncedIndex(): Promise<Record<string, Record<string, unknown>>> {
	const listing: Record<string, unknown> = {};
	for (const [name, definition] of Object.entries(DEFINITIONS)) {
		const { properties: _properties, params: _params, ...summary } = definition;
		listing[name] = { ...summary, sha256: `digest-${name}` };
	}
	await syncServiceCatalog(ws, listing, async (name) => DEFINITIONS[name], () => {}, { engineVersion: 1 });
	const entries = JSON.parse(fs.readFileSync(path.join(ws, '.rocketride', 'services-catalog.json'), 'utf-8')) as Array<Record<string, unknown>>;
	return Object.fromEntries(entries.map((entry) => [entry.name as string, entry]));
}

describe('syncServiceCatalog: the index', () => {
	it('names each component with what a chooser reads', async () => {
		const agent = (await syncedIndex()).agent_source;

		expect(agent.classType).toEqual(['source']);
		expect(agent.lanes).toEqual({ _source: ['questions', 'text'] });
		// The first sentence only: the index is read whole, by a person or a model
		expect(agent.description).toBe('The entry point of an agent.');
		expect(agent.invoke).toEqual({ onComplete: { min: 0, max: 1 } });
	});

	it('says how work reaches a source and what flags it declares', async () => {
		const byName = await syncedIndex();

		expect(byName.agent_source.sourceKind).toBe('dispatched');
		expect(byName.agent_source.capabilities).toBe(5);
		// A component that declares neither carries neither: an absent field is
		// not the same claim as a zero or a default kind
		expect('sourceKind' in byName.depth_estimate).toBe(false);
		expect('capabilities' in byName.depth_estimate).toBe(false);
	});

	it('the schema file is the definition verbatim, so the settings ride along', async () => {
		await syncedIndex();

		// The list carries neither the properties nor the params: they come from getService
		expect(schema('depth_estimate')).toEqual(DEFINITIONS.depth_estimate);
	});
});

describe('syncServiceCatalog', () => {
	it('the first sync fetches every node and writes its definition verbatim', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		const lines: string[] = [];

		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb' }), server.getService, (line) => lines.push(line), { engineVersion: 7 });

		expect([...server.asked].sort()).toEqual(['a', 'b']);
		expect(schema('a')).toEqual(definition('a'));
		expect(sidecar()).toEqual({ version: 7, nodes: { a: { sha256: 'ha' }, b: { sha256: 'hb' } } });
		expect(lines[lines.length - 1]).toBe('Service catalog synced (2 components): 2 fetched, 0 kept, 0 removed, 0 failed.');
	});

	it('the catalog carries the digest of each node that has one', async () => {
		const server = new FakeServer({ a: definition('a'), bare: definition('bare') });

		await syncServiceCatalog(ws, listing({ a: 'ha', bare: null }), server.getService, () => {}, { engineVersion: 7 });

		const entries = JSON.parse(fs.readFileSync(path.join(ws, '.rocketride', 'services-catalog.json'), 'utf-8')) as Array<Record<string, unknown>>;
		const catalog = Object.fromEntries(entries.map((entry) => [entry.name, entry]));
		expect(catalog.a.sha256).toBe('ha');
		expect('sha256' in catalog.bare).toBe(false);
	});

	it('a second sync with unchanged digests fetches nothing and rewrites no schema file', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb' }), server.getService, () => {}, { engineVersion: 7 });
		// A file the sync rewrote would lose this content
		fs.writeFileSync(schemaPath('a'), 'untouched');
		server.asked = [];
		const lines: string[] = [];

		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb' }), server.getService, (line) => lines.push(line), { engineVersion: 7 });

		expect(server.asked).toEqual([]);
		expect(fs.readFileSync(schemaPath('a'), 'utf-8')).toBe('untouched');
		expect(lines[lines.length - 1]).toBe('Service catalog synced (2 components): 0 fetched, 2 kept, 0 removed, 0 failed.');
	});

	it('one changed digest fetches exactly that node', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb' }), server.getService, () => {}, { engineVersion: 7 });
		server.asked = [];
		server.definitions.b = definition('b', 'v2');

		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb2' }), server.getService, () => {}, { engineVersion: 7 });

		expect(server.asked).toEqual(['b']);
		expect(schema('b')).toEqual(definition('b', 'v2'));
		expect(sidecar().nodes.b).toEqual({ sha256: 'hb2' });
	});

	it('a node dropped from the list loses its file and its record', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb' }), server.getService, () => {}, { engineVersion: 7 });
		const lines: string[] = [];

		await syncServiceCatalog(ws, listing({ a: 'ha' }), server.getService, (line) => lines.push(line), { engineVersion: 7 });

		expect(fs.existsSync(schemaPath('b'))).toBe(false);
		expect(sidecar().nodes).toEqual({ a: { sha256: 'ha' } });
		expect(lines[lines.length - 1]).toBe('Service catalog synced (1 components): 0 fetched, 1 kept, 1 removed, 0 failed.');
	});

	it('a failed fetch keeps the old file, is named, and is retried next time', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb' }), server.getService, () => {}, { engineVersion: 7 });
		server.definitions.b = new Error('connection lost');
		server.definitions.c = undefined;
		server.asked = [];
		const lines: string[] = [];

		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb2', c: 'hc' }), server.getService, (line) => lines.push(line), { engineVersion: 7 });

		expect([...server.asked].sort()).toEqual(['b', 'c']);
		expect(schema('b')).toEqual(definition('b'));
		expect(fs.existsSync(schemaPath('c'))).toBe(false);
		expect(sidecar().nodes).toEqual({ a: { sha256: 'ha' }, b: { sha256: 'hb' } });
		expect(lines).toContain('Could not fetch the definition of b (connection lost); kept its previous schema file.');
		expect(lines).toContain('Could not fetch the definition of c (the server returned no definition); it has no schema file.');
		expect(lines[lines.length - 1]).toBe('Service catalog synced (3 components): 0 fetched, 1 kept, 0 removed, 2 failed.');

		server.definitions.b = definition('b', 'v2');
		server.definitions.c = definition('c');
		server.asked = [];

		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb2', c: 'hc' }), server.getService, () => {}, { engineVersion: 7 });

		expect([...server.asked].sort()).toEqual(['b', 'c']);
		expect(schema('b')).toEqual(definition('b', 'v2'));
		expect(sidecar().nodes).toEqual({ a: { sha256: 'ha' }, b: { sha256: 'hb2' }, c: { sha256: 'hc' } });
	});

	it('a node the list gives no digest is fetched every time', async () => {
		const server = new FakeServer({ a: definition('a'), bare: definition('bare') });
		await syncServiceCatalog(ws, listing({ a: 'ha', bare: null }), server.getService, () => {}, { engineVersion: 7 });
		server.asked = [];

		await syncServiceCatalog(ws, listing({ a: 'ha', bare: null }), server.getService, () => {}, { engineVersion: 7 });

		expect(server.asked).toEqual(['bare']);
		expect('bare' in sidecar().nodes).toBe(false);
	});

	it('a changed list version refetches every node', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb' }), server.getService, () => {}, { engineVersion: 7 });
		server.asked = [];

		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb' }), server.getService, () => {}, { engineVersion: 8 });

		expect([...server.asked].sort()).toEqual(['a', 'b']);
		expect(sidecar().version).toBe(8);
	});

	it('a failed fetch after a version change is retried next time', async () => {
		const server = new FakeServer({ a: definition('a'), b: definition('b') });
		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb' }), server.getService, () => {}, { engineVersion: 7 });
		server.definitions.b = new Error('connection lost');

		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb' }), server.getService, () => {}, { engineVersion: 8 });

		// The digest did not change, so only the recorded version can bring b back
		expect(sidecar().version).toBe(7);
		server.definitions.b = definition('b', 'v2');
		server.asked = [];

		await syncServiceCatalog(ws, listing({ a: 'ha', b: 'hb' }), server.getService, () => {}, { engineVersion: 8 });

		expect(server.asked).toContain('b');
		expect(schema('b')).toEqual(definition('b', 'v2'));
		expect(sidecar().version).toBe(8);
	});

	it('no more than four fetches are in flight', async () => {
		const digests = Object.fromEntries(Array.from({ length: 10 }, (_, i) => [`n${i}`, `h${i}`]));
		const server = new FakeServer(Object.fromEntries(Object.keys(digests).map((name) => [name, definition(name)])));

		await syncServiceCatalog(ws, listing(digests), server.getService, () => {}, { engineVersion: 7 });

		expect(server.asked).toHaveLength(10);
		expect(server.mostInFlight).toBe(4);
	});
});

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

/** Writes a workspace-relative file, creating its folders. */
function seed(rel: string, content = 'old'): void {
	fs.mkdirSync(path.dirname(path.join(ws, rel)), { recursive: true });
	fs.writeFileSync(path.join(ws, rel), content);
}

/** The sync's error, or null when it finished: the old code threw on a folder, which these cases assert against. */
async function syncError(digests: Record<string, string | null>, server: FakeServer, lines: string[] = []): Promise<unknown> {
	return syncServiceCatalog(ws, listing(digests), server.getService, (line) => lines.push(line), { engineVersion: 7 }).then(
		() => null,
		(err: unknown) => err
	);
}

const schemaListing = (): string[] => fs.readdirSync(path.join(ws, '.rocketride', 'schema')).sort();

describe('syncServiceCatalog: the schema folder holds exactly what the server serves', () => {
	const FULL_NAMES = { 'rocketride.webhook': 'hw', 'rocketride.chat': 'hc' };
	const fullServer = (): FakeServer => new FakeServer({ 'rocketride.webhook': definition('rocketride.webhook'), 'rocketride.chat': definition('rocketride.chat') });

	it('removes older files and folders, nested ones included, after a rename to full names', async () => {
		seed('.rocketride/schema/webhook.json', JSON.stringify(definition('webhook')));
		fs.writeFileSync(path.join(ws, '.rocketride', 'services-sync.json'), JSON.stringify({ version: 7, nodes: { webhook: { sha256: 'hw-old' } } }));
		seed('.rocketride/schema/webhook/services.json');
		seed('.rocketride/schema/deep/one/two/x.json');
		seed('.rocketride/schema/notes.txt');
		const lines: string[] = [];

		const error = await syncError(FULL_NAMES, fullServer(), lines);

		expect(error).toBeNull();
		expect(schemaListing()).toEqual(['rocketride.chat.json', 'rocketride.webhook.json']);
		expect(Object.keys(sidecar().nodes).sort()).toEqual(['rocketride.chat', 'rocketride.webhook']);
		const entries = JSON.parse(fs.readFileSync(path.join(ws, '.rocketride', 'services-catalog.json'), 'utf-8')) as Array<{ name: string }>;
		expect(entries.map((entry) => entry.name).sort()).toEqual(['rocketride.chat', 'rocketride.webhook']);
		// Each top-level entry removed counts once, a folder with everything in it included:
		// webhook.json, webhook/, deep/ and notes.txt
		expect(lines[lines.length - 1]).toBe('Service catalog synced (2 components): 2 fetched, 0 kept, 4 removed, 0 failed.');
	});

	it('touches nothing outside the schema folder', async () => {
		seed('.rocketride/schema/webhook/services.json');
		seed('.rocketride/docs/x.md', 'docs');
		seed('.rocketride/client/rocketride.tgz', 'tgz');
		seed('.rocketride/keep.txt', 'keep');
		seed('beside.txt', 'beside');

		const error = await syncError(FULL_NAMES, fullServer());

		expect(error).toBeNull();
		expect(fs.readFileSync(path.join(ws, '.rocketride', 'docs', 'x.md'), 'utf-8')).toBe('docs');
		expect(fs.readFileSync(path.join(ws, '.rocketride', 'client', 'rocketride.tgz'), 'utf-8')).toBe('tgz');
		expect(fs.readFileSync(path.join(ws, '.rocketride', 'keep.txt'), 'utf-8')).toBe('keep');
		expect(fs.readFileSync(path.join(ws, 'beside.txt'), 'utf-8')).toBe('beside');
	});

	it('replaces an expected name present as a folder with the file', async () => {
		seed('.rocketride/schema/rocketride.chat.json/inside.json');
		// A record matching the list: a folder must not pass for a current schema file
		fs.writeFileSync(path.join(ws, '.rocketride', 'services-sync.json'), JSON.stringify({ version: 7, nodes: { 'rocketride.chat': { sha256: 'hc' } } }));

		const error = await syncError(FULL_NAMES, fullServer());

		expect(error).toBeNull();
		expect(fs.statSync(schemaPath('rocketride.chat')).isFile()).toBe(true);
		expect(schema('rocketride.chat')).toEqual(definition('rocketride.chat'));
	});

	// Creating a file symlink needs a privilege on Windows: skipped where the platform refuses one
	(canLink('file') ? it : it.skip)('unlinks a symlink to a file outside the folder and leaves its target', async () => {
		seed('outside.json', 'target');
		fs.mkdirSync(path.join(ws, '.rocketride', 'schema'), { recursive: true });
		fs.symlinkSync(path.join(ws, 'outside.json'), path.join(ws, '.rocketride', 'schema', 'link.json'), 'file');

		const error = await syncError(FULL_NAMES, fullServer());

		expect(error).toBeNull();
		expect(schemaListing()).toEqual(['rocketride.chat.json', 'rocketride.webhook.json']);
		expect(fs.readFileSync(path.join(ws, 'outside.json'), 'utf-8')).toBe('target');
	});

	// A junction (Windows) or a directory symlink elsewhere: skipped where the platform refuses one
	(canLink('junction') ? it : it.skip)('unlinks a link to a folder outside without deleting what it points at', async () => {
		seed('outside/kept.txt', 'kept');
		fs.mkdirSync(path.join(ws, '.rocketride', 'schema'), { recursive: true });
		fs.symlinkSync(path.join(ws, 'outside'), path.join(ws, '.rocketride', 'schema', 'linked'), 'junction');

		const error = await syncError(FULL_NAMES, fullServer());

		expect(error).toBeNull();
		expect(schemaListing()).toEqual(['rocketride.chat.json', 'rocketride.webhook.json']);
		expect(fs.readFileSync(path.join(ws, 'outside', 'kept.txt'), 'utf-8')).toBe('kept');
	});

	it('names an entry it cannot remove and goes on', async () => {
		seed('.rocketride/schema/notes.txt');
		const lines: string[] = [];
		// The module object itself: the sync's `import * as fs` reads its members from it at each call
		const nodeFs = require('fs') as typeof fs;
		const realUnlink = nodeFs.unlinkSync;
		// The platform's refusal (a locked file, a permission) stood in for: removing notes.txt fails
		const unlink = jest.spyOn(nodeFs, 'unlinkSync').mockImplementation((target) => {
			if (String(target).endsWith('notes.txt')) throw new Error('EPERM: operation not permitted');
			realUnlink(target);
		});
		const realRm = nodeFs.rmSync;
		const rm = jest.spyOn(nodeFs, 'rmSync').mockImplementation((target, options) => {
			if (String(target).endsWith('notes.txt')) throw new Error('EPERM: operation not permitted');
			realRm(target, options);
		});
		try {
			const error = await syncError(FULL_NAMES, fullServer(), lines);

			expect(error).toBeNull();
			expect(lines).toContain('Could not remove notes.txt from .rocketride/schema (EPERM: operation not permitted).');
			expect(lines[lines.length - 1]).toBe('Service catalog synced (2 components): 2 fetched, 0 kept, 0 removed, 0 failed.');
		} finally {
			rm.mockRestore();
			unlink.mockRestore();
		}
	});
});

/**
 * The cache boundary: the sync never works through a link. Each case puts a
 * sentinel tree OUTSIDE the workspace (beside it, in the temp folder) and
 * asserts it is byte-identical after the sync. The Python twin holds the
 * same cases; its trailing-dot cases are where the old sync deleted a
 * junction's whole target (Node addresses every path in its extended form,
 * so there the old sync removed the link instead of naming it).
 */
describe('syncServiceCatalog: the cache boundary', () => {
	const FULL_NAMES = { 'rocketride.webhook': 'hw', 'rocketride.chat': 'hc' };
	const fullServer = (): FakeServer => new FakeServer({ 'rocketride.webhook': definition('rocketride.webhook'), 'rocketride.chat': definition('rocketride.chat') });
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

	async function sync(server: FakeServer, lines: string[]): Promise<unknown> {
		return syncServiceCatalog(workspace, listing(FULL_NAMES), server.getService, (line) => lines.push(line), { engineVersion: 7 }).then(
			() => null,
			(err: unknown) => err
		);
	}

	for (const linked of ['.rocketride', '.rocketride/schema']) {
		(canLink('junction') ? it : it.skip)(`refuses a linked ${linked} before anything is touched`, async () => {
			if (linked === '.rocketride/schema') fs.mkdirSync(path.join(workspace, '.rocketride'));
			const folder = path.join(workspace, ...linked.split('/'));
			fs.symlinkSync(outside, folder, 'junction');
			const before = tree(outside);
			const server = fullServer();
			const lines: string[] = [];

			const error = await sync(server, lines);

			expect(tree(outside)).toEqual(before);
			expect(server.asked).toEqual([]);
			const message = `${folder} is a link; the service catalog is not synced through a link.`;
			expect(lines).toEqual([message]);
			// By its name: the case runs on the old code too, where no such error exists
			expect((error as Error).name).toBe('ServiceCatalogSyncRefused');
			expect((error as Error).message).toBe(message);
		});
	}

	for (const name of ['...', '. ', 'd ']) {
		(canLink('junction') ? it : it.skip)(`names a link called ${JSON.stringify(name)} and leaves it alone`, async () => {
			const schemaDir = path.join(workspace, '.rocketride', 'schema');
			fs.mkdirSync(schemaDir, { recursive: true });
			fs.symlinkSync(outside, path.join(schemaDir, name), 'junction');
			const before = tree(outside);
			const lines: string[] = [];

			const error = await sync(fullServer(), lines);

			expect(error).toBeNull();
			expect(tree(outside)).toEqual(before);
			expect(fs.readdirSync(schemaDir)).toContain(name);
			expect(lines).toContain(`Skipped '${name}' in .rocketride/schema: a name that ends in a dot or a space cannot be removed safely on Windows; remove it by hand.`);
		});
	}

	(canLink('junction') ? it : it.skip)('fails a node whose name is held by a link it cannot remove, and writes nothing to it', async () => {
		const schemaDir = path.join(workspace, '.rocketride', 'schema');
		fs.mkdirSync(schemaDir, { recursive: true });
		fs.symlinkSync(outside, path.join(schemaDir, 'rocketride.chat.json'), 'junction');
		const before = tree(outside);
		const server = fullServer();
		const lines: string[] = [];
		// The module object itself: the sync's `import * as fs` reads its members from it at each call
		const nodeFs = require('fs') as typeof fs;
		const realUnlink = nodeFs.unlinkSync;
		// The platform's refusal stood in for: removing the link at the node's name fails
		const unlink = jest.spyOn(nodeFs, 'unlinkSync').mockImplementation((target) => {
			if (String(target).endsWith('rocketride.chat.json')) throw new Error('EPERM: operation not permitted');
			realUnlink(target);
		});
		try {
			const error = await sync(server, lines);

			expect(error).toBeNull();
			// The node is not even fetched: nothing is written through what holds its name
			expect(server.asked).toEqual(['rocketride.webhook']);
			expect(lines).toContain('Could not write the schema file of rocketride.chat: what holds its name could not be removed.');
			expect(lines[lines.length - 1]).toBe('Service catalog synced (2 components): 1 fetched, 0 kept, 0 removed, 1 failed.');
			expect(tree(outside)).toEqual(before);
		} finally {
			unlink.mockRestore();
		}
	});

	// Creating a file symlink needs a privilege on Windows: skipped where the platform refuses one
	(canLink('file') ? it : it.skip)('never writes through a file symlink at a node name it cannot remove', async () => {
		const schemaDir = path.join(workspace, '.rocketride', 'schema');
		fs.mkdirSync(schemaDir, { recursive: true });
		fs.symlinkSync(path.join(outside, 'rocketride.chat.json'), path.join(schemaDir, 'rocketride.chat.json'), 'file');
		const before = tree(outside);
		const nodeFs = require('fs') as typeof fs;
		const realUnlink = nodeFs.unlinkSync;
		const unlink = jest.spyOn(nodeFs, 'unlinkSync').mockImplementation((target) => {
			if (String(target).endsWith('rocketride.chat.json')) throw new Error('EPERM: operation not permitted');
			realUnlink(target);
		});
		try {
			expect(await sync(fullServer(), [])).toBeNull();
			expect(tree(outside)).toEqual(before);
		} finally {
			unlink.mockRestore();
		}
	});

	(canLink('junction') ? it : it.skip)('unlinks a link deep inside a stray folder without following it', async () => {
		const deep = path.join(workspace, '.rocketride', 'schema', 'old', 'deep');
		fs.mkdirSync(deep, { recursive: true });
		fs.writeFileSync(path.join(deep, 'f.txt'), 'x');
		fs.symlinkSync(outside, path.join(deep, 'link'), 'junction');
		const before = tree(outside);

		expect(await sync(fullServer(), [])).toBeNull();
		expect(fs.readdirSync(path.join(workspace, '.rocketride', 'schema')).sort()).toEqual(['rocketride.chat.json', 'rocketride.webhook.json']);
		expect(tree(outside)).toEqual(before);
	});
});
