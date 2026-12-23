// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Picker: the store nodes it offers, and the record a choice becomes.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { IPipePickerClient } from 'shared/components/pipe-picker';
import { interfaceNodes } from 'shared/components/pipe-picker/pipePickerLogic';
import { STORE_CLASS_TYPE, connectionFromChoice, pickerClient } from '../src/connect';

// Two vector stores, a store no tool call reaches, and a tool that is no store, as `interfaces()` answers them.
const VECTORS = [{ nodeId: 'rrvector_1', name: 'Documents' }, { nodeId: 'rrvector_2', name: 'Questions' }];
const CLIENT = {
	interfaces: async () => ({
		interfaces: {
			'acme.kb': { store: [VECTORS[0], { nodeId: 'filestore_1', name: 'File Store' }, VECTORS[1]], tool: [...VECTORS, { nodeId: 'mcp_1', name: 'MCP' }] },
			'acme.files': { store: [{ nodeId: 'filestore_2', name: 'File Store' }] },
		},
	}),
} as unknown as IPipePickerClient;

describe('the picker', () => {
	it('offers every store node that answers tool calls, and no store-only node', async () => {
		const offered = interfaceNodes(await pickerClient(CLIENT).interfaces('acme.kb'), STORE_CLASS_TYPE);
		assert.deepEqual(offered.map((n) => [n.address, n.nodeId]), [['acme.kb', 'rrvector_1'], ['acme.kb', 'rrvector_2']]);
	});

	it('an answer that lists no interfaces offers no node', async () => {
		for (const answer of [{}, { interfaces: null }, { interfaces: { 'acme.kb': null } }, null]) {
			const client = { interfaces: async () => answer } as unknown as IPipePickerClient;
			assert.deepEqual(interfaceNodes(await pickerClient(client).interfaces('acme.kb'), STORE_CLASS_TYPE), []);
		}
	});

	it('choosing a store node yields {address, storeNodeId}', () => {
		const choice = { address: 'acme.kb', nodeId: 'rrvector_2', nodeName: 'Questions', pipeName: 'Knowledge base' };
		assert.deepEqual(connectionFromChoice(choice, 'v1', '  '), { id: 'v1', name: 'Questions', address: 'acme.kb', storeNodeId: 'rrvector_2' });
		assert.equal(connectionFromChoice(choice, 'v1', ' FAQ ').name, 'FAQ');
	});
});
