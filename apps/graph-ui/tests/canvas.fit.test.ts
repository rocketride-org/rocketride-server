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
// CANVAS FIT — once per layout, after every node is measured, no timer
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { fitDue, nextDrawn, nodesMeasured, paneSized } from '../src/canvas/fit';
import type { IDrawnNode } from '../src/canvas/fit';

const measured = { internals: { handleBounds: { source: [], target: [] } } };
const unmeasured = { internals: {} };

describe('canvas fit', () => {
	it('counts nodes as measured only once React Flow has read every visible one', () => {
		assert.equal(nodesMeasured([measured, unmeasured]), false);
		assert.equal(nodesMeasured([measured, { ...unmeasured, hidden: true }]), true);
		assert.equal(nodesMeasured([{ ...measured, hidden: true }]), false);
	});

	it('fits each layout once, after its nodes are measured and the pane has a size', () => {
		const base = { measured: false, sized: true, layoutVersion: 1, fittedVersion: 0 };
		assert.equal(fitDue(base), false, 'not before the nodes are measured');
		assert.equal(fitDue({ ...base, measured: true, sized: false }), false, 'not in a pane with no size');
		assert.equal(fitDue({ ...base, measured: true }), true);
		assert.equal(fitDue({ ...base, measured: true, fittedVersion: 1 }), false, 'a focus change re-measures nodes but keeps the layout');
		assert.equal(fitDue({ ...base, measured: true, fittedVersion: 1, layoutVersion: 2 }), true);
	});

	it('reads the pane size from the DOM, since React Flow stores a hidden pane as 500 by 500', () => {
		assert.equal(paneSized(null), false, 'not before the pane mounts');
		assert.equal(paneSized({ clientWidth: 800, clientHeight: 0 }), false, 'not in a display: none document');
		assert.equal(paneSized({ clientWidth: 800, clientHeight: 600 }), true);
	});

	it('bumps the layout version only for new positions, keeping measured sizes and drags', () => {
		const layout = new Map([['a', { x: 50, y: 50 }]]);
		const built = (x: number): IDrawnNode[] => [{ id: 'a', position: { x, y: 0 }, data: { diameter: 20 } }];
		const first = nextDrawn({ nodes: [], positions: null, version: 0 }, built(40), layout);
		const dragged = { ...first, nodes: [{ ...first.nodes[0], position: { x: 90, y: 5 }, measured: { width: 20, height: 20 } }] };
		const restyled = nextDrawn(dragged, built(40), layout);
		assert.equal(restyled.version, 1, 'a focus or style change keeps the layout, so no second fit');
		assert.deepEqual(restyled.nodes[0].position, { x: 90, y: 5 });
		assert.deepEqual(restyled.nodes[0].measured, { width: 20, height: 20 });
		const relaid = nextDrawn(restyled, built(10), new Map(layout));
		assert.equal(relaid.version, 2);
		assert.deepEqual(relaid.nodes[0].position, { x: 10, y: 0 });
	});
});
