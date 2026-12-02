// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer document keys — a frame's docKey opens the right document, and a
 * document URI names its endpoint or none.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createEndpointUriReader, parseEditorDocKey, routeDocKey } from './docKeys';

describe('routeDocKey', () => {
	/** An app's parsers: the editor family, and `<address>/<nodeId>` node keys. */
	const parsers = {
		parseEditor: parseEditorDocKey,
		parseNode: (docKey: string) => {
			const [address, nodeId] = docKey.split('/');
			return address && address.includes('.') ? (nodeId ? { address, nodeId } : { address }) : null;
		},
	};

	it('routes no docKey to the landing state and an editor key to the editor', () => {
		assert.deepEqual(routeDocKey(undefined, parsers), { kind: 'landing' });
		assert.deepEqual(routeDocKey('edit:c1', parsers), { kind: 'editor', docKey: 'edit:c1', connId: 'c1' });
	});

	it('routes a key the node parser reads with a node to that node', () => {
		assert.deepEqual(routeDocKey('acme.p1/db_1', parsers), { kind: 'node', docKey: 'acme.p1/db_1', address: 'acme.p1', nodeId: 'db_1' });
	});

	it('routes every other key, a bare address included, to the saved connection of that id', () => {
		assert.deepEqual(routeDocKey('acme.p1', parsers), { kind: 'connection', docKey: 'acme.p1', connId: 'acme.p1' });
	});
});

describe('createEndpointUriReader', () => {
	const read = createEndpointUriReader({ verbatim: ['connection'], suffixed: ['query'] });

	it('reads a verbatim key, colon and all', () => {
		assert.equal(read('connection:acme.p1:db_1'), 'acme.p1:db_1');
	});

	it('strips exactly one trailing segment from a suffixed scheme', () => {
		assert.equal(read('query:acme.p1:db_1:3'), 'acme.p1:db_1');
	});

	it('answers null for a foreign scheme and for a suffixed URI with no segment', () => {
		assert.equal(read('connedit:c1'), null);
		assert.equal(read('query:nokey'), null);
	});
});
