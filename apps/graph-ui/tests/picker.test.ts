// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================
// PICKER AND DOCUMENTS — graph nodes only, the Explore key, the no-Cypher notice
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { interfaceNodes } from 'shared/components/pipe-picker/pipePickerLogic';
import { GRAPH_CLASS_TYPE, endpointForConnection, endpointForOpenTool } from '../src/connect';
import { routeGraphDocKey } from '../src/docs';
import { probeNotice } from '../src/views/QueryView';
import { GRAPH_PICKER_FILTER } from '../src/components/ConnectionEditor';

describe('the picker', () => {
	it('lists only the graph nodes of a pipe', () => {
		const answer = {
			interfaces: {
				'acme.kb.chat_1': {
					graph: [{ nodeId: 'neo4j_1', name: 'Movies' }],
					database: [{ nodeId: 'postgres_1', name: 'Orders' }],
					chat: [{ nodeId: 'chat_1', name: 'Chat' }],
				},
			},
		};
		assert.equal(GRAPH_CLASS_TYPE, 'graph');
		// The filter the editor hands PipePicker.
		assert.equal(GRAPH_PICKER_FILTER.interfaceType, GRAPH_CLASS_TYPE);
		assert.deepEqual(interfaceNodes(answer, GRAPH_PICKER_FILTER.interfaceType), [{ address: 'acme.kb.chat_1', nodeId: 'neo4j_1', name: 'Movies' }]);
	});
});

describe('the frame docKey', () => {
	it('routes a node\'s Explore key to that node, keyed like a saved connection to it', () => {
		const route = routeGraphDocKey('acme.kb.chat_1/neo4j_1');
		assert.deepEqual(route, { kind: 'node', docKey: 'acme.kb.chat_1/neo4j_1', address: 'acme.kb.chat_1', nodeId: 'neo4j_1' });
		const saved = endpointForConnection({ id: 'g1', name: 'Movies', address: 'acme.kb.chat_1', pipelineName: 'Kb', nodeId: 'neo4j_1' });
		assert.equal(endpointForOpenTool('acme.kb.chat_1', 'neo4j_1').key, saved.key);
	});

	it('routes a saved id, the editor and no key elsewhere', () => {
		assert.equal(routeGraphDocKey('3f2a9c1e-5b7d-4e8a-9c0b-1d2e3f4a5b6c').kind, 'connection');
		assert.deepEqual(routeGraphDocKey('edit:*new*'), { kind: 'editor', docKey: 'edit:*new*', connId: null });
		assert.equal(routeGraphDocKey(undefined).kind, 'landing');
	});
});

describe('the probe notice', () => {
	it('tells a node without Cypher that it does not speak Cypher, and shows no notice for a Cypher node', () => {
		assert.match(probeNotice({ kind: 'not-cypher', dialect: 'aql' }, 'Arango')!.description, /does not speak Cypher/);
		assert.match(probeNotice({ kind: 'not-cypher', dialect: null }, 'HydraDB')!.description, /does not speak Cypher/);
		assert.equal(probeNotice({ kind: 'cypher', dialect: 'age' }, 'Kb'), null);
		assert.equal(probeNotice({ kind: 'error', message: 'pipeline is not running' }, 'Kb')!.description, 'pipeline is not running');
	});
});
