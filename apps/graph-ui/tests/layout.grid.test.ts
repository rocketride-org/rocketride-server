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
// GRID AND RING PLACEMENT
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { GRID_SPACING, gridLayout, ringAround } from '../src/layout/gridFallback';

const cell = (p: { x: number; y: number }): string => `${Math.round(p.x / GRID_SPACING)},${Math.round(p.y / GRID_SPACING)}`;

describe('grid and ring placement', () => {
	it('grid: deterministic, keeps given positions and never reuses a taken cell', () => {
		const grid = gridLayout(['a', 'b', 'c', 'd', 'e']);
		assert.equal(grid.size, 5);
		assert.deepEqual(gridLayout(['a', 'b', 'c', 'd', 'e']), grid);
		assert.equal(new Set([...grid.values()].map(cell)).size, 5);
		const kept = gridLayout(['a', 'b', 'c'], new Map([['b', { x: 0, y: 0 }]]));
		assert.deepEqual(kept.get('b'), { x: 0, y: 0 });
		assert.equal(new Set([...kept.values()].map(cell)).size, 3);
		assert.ok(Number.isFinite(gridLayout(['a'], new Map([['a', { x: NaN, y: 1 }]])).get('a')?.x), 'a non-finite kept position is ignored');
		assert.equal(gridLayout([]).size, 0);
	});

	it('ring: new nodes go around the centre, spread out, deterministically', () => {
		const ids = Array.from({ length: 20 }, (_, i) => `n${i}`);
		const placed = ringAround({ x: 1000, y: 1000 }, ids);
		assert.equal(placed.size, 20);
		assert.deepEqual(ringAround({ x: 1000, y: 1000 }, ids), placed);
		for (const p of placed.values()) assert.ok(Math.hypot(p.x - 1000, p.y - 1000) >= 109);
		assert.equal(new Set([...placed.values()].map((p) => `${p.x.toFixed(2)},${p.y.toFixed(2)}`)).size, 20, 'no two share a spot');
		assert.equal(ringAround({ x: 0, y: 0 }, []).size, 0);
	});
});
