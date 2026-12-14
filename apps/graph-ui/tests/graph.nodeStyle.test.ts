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
// NODE STYLE — caption, colour and size from the saved label styles; edge slots
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { edgeSlots } from '../src/graph/geometry';
import { modelFromResult } from '../src/graph/model';
import { NEUTRAL_FILL, captionOf, defaultSlot, diameterOf, fillOf, legendOf, styleOf } from '../src/graph/nodeStyle';
import { LABEL_COLORS, stylesFor } from '../src/userData/styles';
import { entitiesOf, node } from './support/generate';

describe('node style', () => {
	it('captions by the saved property, then a name-like one, then the label, then the id', () => {
		const n = node('7', ['Person'], { Name: 'Ada', email: 'a@x', score: 3 });
		assert.equal(captionOf(n, 'score'), '3');
		assert.equal(captionOf(n, 'missing'), 'Ada', 'case is ignored for the default keys');
		assert.equal(captionOf(node('7')), 'Person');
		assert.equal(captionOf(node('7', [])), '7');
		assert.equal(captionOf(node('7', [], { name: 'x'.repeat(40) })).length, 28);
	});

	it('takes the saved colour and size over the defaults, and keeps a label on one default colour', () => {
		assert.equal(fillOf('Person', { slot: 2 }), `var(${LABEL_COLORS[2].cssVar})`);
		assert.equal(fillOf('Person', {}), `var(${LABEL_COLORS[defaultSlot('Person')].cssVar})`);
		assert.equal(fillOf('', {}), NEUTRAL_FILL);
		assert.ok(diameterOf('S') < diameterOf() && diameterOf() < diameterOf('L'));
	});

	it('reads a label named like a prototype key as a label', () => {
		const styles = stylesFor(JSON.parse('{"k":{"labels":{"__proto__":{"slot":1}}}}'), 'k');
		assert.deepEqual(styleOf(styles, '__proto__'), { slot: 1 });
		assert.deepEqual(styleOf({}, 'toString'), {}, 'an inherited member is not a saved style');
	});

	it('counts each first label drawn in the legend, most first', () => {
		const model = modelFromResult(entitiesOf([node('1', ['B']), node('2', ['A']), node('3', ['A', 'B']), node('4', [])], []));
		assert.deepEqual(
			legendOf(model, stylesFor(undefined, 'k')).map((e) => [e.name, e.count]),
			[['A', 2], ['(no label)', 1], ['B', 1]]
		);
	});

	it('gives parallel relationships their own slots and marks a self loop', () => {
		const slots = edgeSlots([
			{ id: 'r1', source: 'a', target: 'b' },
			{ id: 'r2', source: 'b', target: 'a' },
			{ id: 'r3', source: 'a', target: 'a' },
		]);
		assert.deepEqual(slots.get('r1'), { index: 0, count: 2, reversed: false, loop: false });
		assert.deepEqual(slots.get('r2'), { index: 1, count: 2, reversed: true, loop: false });
		assert.equal(slots.get('r3')?.loop, true);
	});
});
