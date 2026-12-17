// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer document keys — a docKey without a node opens a saved connection.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { parseEditorDocKey, routeDocKey } from './docKeys';

describe('routeDocKey', () => {
	/** An app's parsers: the editor family, and `<address>/<nodeId>` node keys. */
	const parsers = {
		parseEditor: parseEditorDocKey,
		parseNode: (docKey: string) => {
			const [address, nodeId] = docKey.split('/');
			return address && address.includes('.') ? (nodeId ? { address, nodeId } : { address }) : null;
		},
	};

	it('routes a key the node parser reads without a node, a bare address, to the saved connection of that id', () => {
		assert.deepEqual(routeDocKey('acme.p1', parsers), { kind: 'connection', docKey: 'acme.p1', connId: 'acme.p1' });
	});
});
