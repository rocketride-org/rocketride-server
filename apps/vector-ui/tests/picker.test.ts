// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Picker: the store nodes of a pipe, and the record a choice becomes.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { interfaceNodes } from 'shared/components/pipe-picker/pipePickerLogic';
import { STORE_CLASS_TYPE, connectionFromChoice, endpointForConnection } from '../src/connect';

// A pipe with two stores, as `interfaces()` answers it: a store node is listed under `store` and under `tool`.
const STORES = [{ nodeId: 'rrvector_1', name: 'Documents' }, { nodeId: 'rrvector_2', name: 'Questions' }];
const ANSWER = {
	interfaces: {
		'acme.kb': { store: STORES, tool: [...STORES, { nodeId: 'mcp_1', name: 'MCP' }], llm: [{ nodeId: 'llm_1', name: 'LLM' }] },
		'acme.kb.chat_1': { chat: [{ nodeId: 'chat_1', name: 'Chat' }] },
	},
};

describe('the picker', () => {
	it('offers every store node of the pipe once', () => {
		assert.deepEqual(interfaceNodes(ANSWER, STORE_CLASS_TYPE).map((n) => [n.address, n.nodeId]), [['acme.kb', 'rrvector_1'], ['acme.kb', 'rrvector_2']]);
	});

	it('choosing a store node yields {address, storeNodeId}', () => {
		const node = interfaceNodes(ANSWER, STORE_CLASS_TYPE)[1]!;
		const choice = { address: node.address, nodeId: node.nodeId, nodeName: node.name, pipeName: 'Knowledge base' };
		const conn = connectionFromChoice(choice, 'v1', '  ');
		assert.deepEqual(conn, { id: 'v1', name: 'Questions', address: 'acme.kb', storeNodeId: 'rrvector_2' });
		assert.equal(endpointForConnection(conn).key, 'acme.kb:rrvector_2');
		assert.equal(connectionFromChoice(choice, 'v1', ' FAQ ').name, 'FAQ');
	});
});
