// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer document keys — the editor docKey family, the endpoint-key URI
 * rule and the active-key store.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createEndpointUriReader, editorDocKey, parseEditorDocKey, routeDocKey } from './docKeys';
import { activeEndpointKey, createActiveKeyStore } from './navigation';

describe('editor docKeys', () => {
	it('round-trips an edit target and the add form', () => {
		assert.equal(editorDocKey('c1'), 'edit:c1');
		assert.equal(editorDocKey(null), 'edit:*new*');
		assert.deepEqual(parseEditorDocKey('edit:c1'), { connId: 'c1' });
		assert.deepEqual(parseEditorDocKey('edit:*new*'), { connId: null });
	});

	it('leaves any other docKey to the workbench', () => {
		assert.equal(parseEditorDocKey('c1'), null);
		assert.equal(parseEditorDocKey('acme.p1/db_1'), null);
	});
});

describe('createEndpointUriReader', () => {
	const read = createEndpointUriReader({ verbatim: ['connection'], suffixed: ['query', 'table'] });

	it('reads a verbatim key, colon and all', () => {
		assert.equal(read('connection:acme.p1:db_1'), 'acme.p1:db_1');
	});

	it('strips exactly one trailing segment from a suffixed scheme', () => {
		assert.equal(read('query:acme.p1:db_1:3'), 'acme.p1:db_1');
		assert.equal(read('table:acme.p1:db_1:odd%3Aname'), 'acme.p1:db_1');
	});

	it('answers null for other schemes and for a suffixed URI with no segment', () => {
		assert.equal(read('connedit:c1'), null);
		assert.equal(read('connection:'), null);
		assert.equal(read('query:nokey'), null);
	});
});

describe('createActiveKeyStore', () => {
	it('notifies on a change only, and stops after unsubscribe', () => {
		const active = createActiveKeyStore();
		const seen: Array<string | null> = [];
		const off = active.subscribe(() => seen.push(active.get()));
		active.set('acme.p1:db_1');
		active.set('acme.p1:db_1');
		active.set(null);
		off();
		active.set('acme.p2:db_2');
		assert.deepEqual(seen, ['acme.p1:db_1', null]);
		assert.equal(active.get(), 'acme.p2:db_2');
	});
});

describe('routeDocKey', () => {
	/** Parsers that record what they were asked, standing in for an app's. */
	const parsers = (seen: string[]) => ({
		parseEditor: (docKey: string) => {
			seen.push(`editor ${docKey}`);
			return parseEditorDocKey(docKey);
		},
		parseNode: (docKey: string) => {
			seen.push(`node ${docKey}`);
			const [address, nodeId] = docKey.split('/');
			return address && address.includes('.') ? (nodeId ? { address, nodeId } : { address }) : null;
		},
	});

	it('routes no docKey, or an empty one, to the landing state without parsing', () => {
		const seen: string[] = [];
		assert.deepEqual(routeDocKey(undefined, parsers(seen)), { kind: 'landing' });
		assert.deepEqual(routeDocKey('', parsers(seen)), { kind: 'landing' });
		assert.deepEqual(seen, []);
	});

	it('routes an editor key to the editor before asking the node parser', () => {
		const seen: string[] = [];
		assert.deepEqual(routeDocKey('edit:c1', parsers(seen)), { kind: 'editor', docKey: 'edit:c1', connId: 'c1' });
		assert.deepEqual(routeDocKey('edit:*new*', parsers(seen)), { kind: 'editor', docKey: 'edit:*new*', connId: null });
		assert.deepEqual(seen, ['editor edit:c1', 'editor edit:*new*']);
	});

	it('routes a key the node parser reads with a node to that node', () => {
		assert.deepEqual(routeDocKey('acme.p1/db_1', parsers([])), { kind: 'node', docKey: 'acme.p1/db_1', address: 'acme.p1', nodeId: 'db_1' });
	});

	it('routes every other key, a bare address included, to the saved connection of that id', () => {
		assert.deepEqual(routeDocKey('acme.p1', parsers([])), { kind: 'connection', docKey: 'acme.p1', connId: 'acme.p1' });
		assert.deepEqual(routeDocKey('conn-1', parsers([])), { kind: 'connection', docKey: 'conn-1', connId: 'conn-1' });
	});
});

describe('activeEndpointKey', () => {
	const read = createEndpointUriReader({ verbatim: ['connection'], suffixed: ['query'] });
	const state = (activeGroupId: string, activeEditorIndex: number) => ({
		activeGroupId,
		groups: {
			g1: { editorIds: ['e1', 'e2', 'gone'], activeEditorIndex },
		},
		editors: {
			e1: { documentUri: 'connection:acme.p1:db_1' },
			e2: { documentUri: 'query:acme.p2:db_2:3' },
		},
	});

	it('reads the endpoint key of the active group\'s active editor', () => {
		assert.equal(activeEndpointKey(state('g1', 0), read), 'acme.p1:db_1');
		assert.equal(activeEndpointKey(state('g1', 1), read), 'acme.p2:db_2');
	});

	it('answers null with no active group, no active editor, or an editor that is gone', () => {
		assert.equal(activeEndpointKey(state('g9', 0), read), null);
		assert.equal(activeEndpointKey(state('g1', -1), read), null);
		assert.equal(activeEndpointKey(state('g1', 2), read), null);
	});

	it('answers what the reader answers for a document with no endpoint', () => {
		const landing = { activeGroupId: 'g1', groups: { g1: { editorIds: ['e1'], activeEditorIndex: 0 } }, editors: { e1: { documentUri: 'tool:landing' } } };
		assert.equal(activeEndpointKey(landing, read), null);
	});
});
