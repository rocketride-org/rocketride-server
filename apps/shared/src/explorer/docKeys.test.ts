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
import { createEndpointUriReader, editorDocKey, parseEditorDocKey } from './docKeys';
import { createActiveKeyStore } from './navigation';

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
