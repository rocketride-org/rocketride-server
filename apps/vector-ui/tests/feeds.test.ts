// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Which sources a file can be uploaded through, from what the server says of them. */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { ExplorerClient } from 'shared/explorer';
import { readFeeds } from '../src/connect';

const CONN = { id: 'v1', name: 'Docs', address: '@Dev/acme.kb', storeNodeId: 'rrvector_1' };
const FEEDS = [{ nodeId: 'rrvector_1', lanes: ['documents'] }];

/** A dropper wired to the store, but for what a test changes. */
const dropper = (nodeId: string, more: Record<string, unknown> = {}) => ({ nodeId, name: 'Dropper', title: 'Dropper', kind: 'request', entry: 'data', lanes: ['tags'], stores: FEEDS, ...more });

/** What is read when the server describes these sources. */
function read(...sources: Array<Record<string, unknown>>) {
	const described = Object.fromEntries(sources.map((one) => [`acme.kb.${String(one.nodeId)}`, one]));
	return readFeeds({ interfaces: async () => ({ sources: described }) } as unknown as ExplorerClient, CONN);
}

describe('the sources that feed a store', () => {
	it('is the wired one of two like sources, at the address the connection is called on', async () => {
		assert.deepEqual(await read(dropper('dropper_1'), dropper('dropper_2', { stores: [] })), {
			sources: [{ nodeId: 'dropper_1', name: 'Dropper', address: '@Dev/acme.kb.dropper_1', stores: ['rrvector_1'] }],
		});
	});

	it('names every store the files go to, and not one they only search', async () => {
		const feeds = await read(dropper('a', { stores: [...FEEDS, { nodeId: 'files_1', lanes: ['text'] }, { nodeId: 'rrvector_2', lanes: ['questions'] }, { nodeId: 'rrvector_3', lanes: ['questions', 'documents'] }] }));
		assert.ok('sources' in feeds);
		assert.deepEqual(feeds.sources[0]!.stores, ['rrvector_1', 'files_1', 'rrvector_3']);
	});

	it('leaves out a source that feeds another store, only searches this one, or takes no file', async () => {
		assert.deepEqual(await read(
			dropper('other', { stores: [{ nodeId: 'rrvector_2', lanes: ['documents'] }] }),
			dropper('search', { stores: [{ nodeId: 'rrvector_1', lanes: ['questions'] }] }),
			dropper('chat', { lanes: ['questions'] }),
			dropper('tools', { entry: 'tool' }),
			dropper('scan', { kind: 'scan' }),
		), { sources: [] });
	});

	it('tells sources of one name apart by their ids', async () => {
		const feeds = await read(dropper('a'), dropper('b'), dropper('c', { name: 'Hook' }));
		assert.ok('sources' in feeds);
		assert.deepEqual(feeds.sources.map(({ name }) => name), ['Dropper (a)', 'Dropper (b)', 'Hook']);
	});

	it('does not guess for a server that says nothing of stores, or of sources', async () => {
		for (const feeds of [await read(dropper('a', { stores: undefined })), await readFeeds({ interfaces: async () => ({}) } as unknown as ExplorerClient, CONN)]) {
			assert.ok('unknown' in feeds);
			assert.match(feeds.unknown, /does not say which source/);
		}
	});

	it('names the source that feeds the store beside one the server could not follow', async () => {
		const feeds = await read(dropper('a'), dropper('b', { stores: undefined }));
		assert.ok('sources' in feeds);
		assert.deepEqual(feeds.sources.map(({ nodeId }) => nodeId), ['a']);
	});

	it('says why when the sources cannot be read', async () => {
		const feeds = await readFeeds({ interfaces: async () => { throw new Error('not published'); } } as unknown as ExplorerClient, CONN);
		assert.ok('unknown' in feeds);
		assert.match(feeds.unknown, /could not be read\. not published/);
	});
});
