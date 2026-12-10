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
// GRAPH IDENTITY — is a returned element the one drawn under its id?
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { conflictText, identityConflicts } from '../src/graph/identity';
import { expandNode, modelFromResult } from '../src/graph/model';
import { resultEntities } from '../src/graph/results';
import { entitiesOf, node, rel } from './support/generate';

const model = modelFromResult(entitiesOf([node('1', ['Person', 'Employee']), node('2', [])], [rel('r', 'KNOWS', '1', '2')]));

describe('identityConflicts', () => {
	it('treats the same labels in any order, with any properties, as the same node', () => {
		assert.deepEqual(identityConflicts(model, [node('1', ['Employee', 'Person'], { name: 'changed' }), node('9', ['New'])], []), []);
		const conflicts = identityConflicts(model, [node('1', ['Person']), node('2', ['Thing'])], []);
		assert.deepEqual(
			conflicts.map((c) => [c.id, c.kind, c.drawn, c.returned]),
			[
				['1', 'node', 'labels Person, Employee', 'label Person'],
				['2', 'node', 'no label', 'label Thing'],
			]
		);
	});

	it('treats a relationship as the same only with the same type, start and end', () => {
		assert.deepEqual(identityConflicts(model, [], [rel('r', 'KNOWS', '1', '2', { since: 1 })]), []);
		for (const other of [rel('r', 'LIKES', '1', '2'), rel('r', 'KNOWS', '2', '1'), rel('r', 'KNOWS', '3', '2'), rel('r', 'KNOWS', '1', '3')]) {
			assert.deepEqual(
				identityConflicts(model, [], [other]).map((c) => [c.kind, c.drawn]),
				[['relationship', 'type KNOWS from 1 to 2']]
			);
		}
	});

	it('keeps node and relationship ids in separate namespaces', () => {
		assert.deepEqual(identityConflicts(model, [node('r', ['Whatever'])], [rel('1', 'T', 'a', 'b')]), []);
	});

	it('does not take an id-only end node for a drawn identity, until a real copy replaces it', () => {
		// RETURN r lists r but not its ends, so nodes 1 and 2 are drawn without labels.
		const stubbed = modelFromResult(resultEntities({ nodes: [], relationships: [{ id: '10', type: 'KNOWS', start: '1', end: '2', properties: {} }] }));
		assert.deepEqual(identityConflicts(stubbed, [node('1', ['Person'], { name: 'Ada' }), node('3', ['Person'])], [rel('10', 'KNOWS', '1', '2'), rel('20', 'KNOWS', '1', '3')]), []);
		assert.equal(identityConflicts(model, [node('2', ['Thing'])], []).length, 1, 'a real label-less node is still guarded');
		const real = expandNode(stubbed, '1', entitiesOf([node('1', ['Person'])], [rel('10', 'KNOWS', '1', '2')])).model;
		assert.deepEqual(identityConflicts(real, [node('1', ['Company'])], []).map((c) => c.drawn), ['label Person']);
	});

	it('names the first conflict, the count, and what to do', () => {
		const [one] = identityConflicts(model, [node('1', ['Other'])], []);
		assert.match(conflictText([one]), /a different element under an id drawn here \(the node 1 was labels Person, Employee, and is now label Other\)\. .*Dismiss it, or run the query again\./);
		assert.match(conflictText([one, one]), /2 different elements under ids/);
	});
});
