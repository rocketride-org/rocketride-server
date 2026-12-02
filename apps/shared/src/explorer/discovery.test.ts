// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer discovery — the picker's choice becomes the endpoint a connection
 * binds to.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { endpointFromChoice, endpointKey } from './discovery';

describe('endpointFromChoice', () => {
	it('keys the endpoint by the address the node answered under and its node id', () => {
		assert.deepEqual(endpointFromChoice({ address: 'acme.p1', nodeId: 'pg_1', nodeName: 'Analytics', pipeName: 'Pipeline A' }), {
			key: 'acme.p1:pg_1',
			address: 'acme.p1',
			pipelineName: 'Pipeline A',
			nodeId: 'pg_1',
			nodeName: 'Analytics',
		});
	});

	it('keeps a source address when the node answered under one', () => {
		const endpoint = endpointFromChoice({ address: 'acme.p1.chat', nodeId: 'db_main', nodeName: 'Ops DB', pipeName: 'Doc brain' });
		assert.equal(endpoint.address, 'acme.p1.chat');
		assert.equal(endpoint.key, 'acme.p1.chat:db_main');
	});

	it('falls back to the address and the node id when the names are blank', () => {
		const endpoint = endpointFromChoice({ address: 'acme.p1', nodeId: 'ch_1', nodeName: '', pipeName: '' });
		assert.equal(endpoint.pipelineName, 'acme.p1');
		assert.equal(endpoint.nodeName, 'ch_1');
	});

	it('carries no provider: a node learned from interfaces() is known by its classType', () => {
		const endpoint = endpointFromChoice({ address: 'acme.p1', nodeId: 'pg_1', nodeName: 'Analytics', pipeName: 'Pipeline A' });
		assert.equal('provider' in endpoint, false);
	});
});

describe('endpointKey', () => {
	it('joins the address and the node id with one colon', () => {
		assert.equal(endpointKey('acme.p1.chat', 'db_main'), 'acme.p1.chat:db_main');
	});
});
