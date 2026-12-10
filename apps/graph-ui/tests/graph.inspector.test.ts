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
// INSPECTOR MODEL — the selected node's labels, properties and relationships
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { ID_NOTE, STUB_NOTE, inspectNode } from '../src/graph/inspector';
import { node, rel } from './support/generate';

const names: Record<string, string> = { b: 'Bob', c: 'Cara' };
const captionFor = (id: string): string => names[id] ?? id;

describe('inspector model', () => {
	it('shows the selected node: labels, and properties in the order sent', () => {
		const ada = node('a', ['Person', 'Admin'], { name: 'Ada', born: 1815, address: { city: 'London' } });
		const view = inspectNode(ada, 'Ada', [], captionFor);
		assert.equal(view.title, 'Ada');
		assert.equal(view.subtitle, ':Person:Admin');
		assert.equal(view.id, 'a');
		assert.deepEqual(view.labels, ['Person', 'Admin']);
		// A string unquoted, a nested value as indented JSON.
		assert.deepEqual(view.fields.map((f) => [f.label, f.value]), [['name', 'Ada'], ['born', '1815'], ['address', '{\n  "city": "London"\n}']]);
		assert.deepEqual(view.notes, [ID_NOTE]);
	});

	it('lists drawn relationships in stored direction', () => {
		const rels = [rel('r1', 'KNOWS', 'a', 'b'), rel('r2', 'MANAGES', 'c', 'a'), rel('r3', 'SELF', 'a', 'a')];
		const view = inspectNode(node('a'), 'a', rels, captionFor);
		assert.deepEqual(view.relationships, [
			{ id: 'r1', text: '→ :KNOWS Bob' },
			{ id: 'r2', text: '← :MANAGES Cara' },
			{ id: 'r3', text: '↻ :SELF' },
		]);
	});

	it('says what is unknown about a node the reply did not list', () => {
		const view = inspectNode(node('9', [], {}), '9', [], captionFor, true);
		assert.equal(view.subtitle, 'no label');
		assert.deepEqual(view.notes, [STUB_NOTE, ID_NOTE]);
	});
});
