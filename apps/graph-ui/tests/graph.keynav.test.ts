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
// KEYBOARD MODEL — focus moves between nodes, Enter inspects
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { KeyboardMove, keyAction } from '../src/graph/keynav';
import type { IKeyContext } from '../src/graph/keynav';
import { EMPTY_MODEL, modelFromResult } from '../src/graph/model';
import { entitiesOf, node, rel } from './support/generate';

// c is in the middle; e lies right, n up (and nearer, inside the right cone), w left, s down; lone has no relationship.
const model = modelFromResult(
	entitiesOf(
		[node('c'), node('e'), node('n'), node('w'), node('s'), node('lone')],
		[rel('r1', 'K', 'c', 'e'), rel('r2', 'K', 'n', 'c'), rel('r3', 'K', 'c', 'w'), rel('r4', 'K', 's', 'c')]
	)
);
const positions = new Map([
	['c', { x: 0, y: 0 }],
	['e', { x: 100, y: 10 }],
	['n', { x: 30, y: -50 }],
	['w', { x: -100, y: 0 }],
	['s', { x: 0, y: 100 }],
	['lone', { x: 70, y: 70 }],
]);
const at = (focusedId: string | null): IKeyContext => ({ model, positions, focusedId });

describe('keyboard model', () => {
	it('moves focus to the connected node in the arrow direction', () => {
		assert.deepEqual(keyAction(at('c'), { key: 'ArrowRight' }), { type: 'focus', id: 'e' });
		assert.deepEqual(keyAction(at('c'), { key: 'ArrowUp' }), { type: 'focus', id: 'n' });
		assert.deepEqual(keyAction(at('c'), { key: 'ArrowLeft' }), { type: 'focus', id: 'w' });
		assert.deepEqual(keyAction(at('c'), { key: 'ArrowDown' }), { type: 'focus', id: 's' });
		assert.deepEqual(keyAction(at(null), { key: 'ArrowDown' }), { type: 'focus', id: 'c' }, 'with nothing focused, the first node');
	});

	it('does not move to a neighbour outside the arrow cone, or to an unconnected node', () => {
		assert.deepEqual(keyAction(at('w'), { key: 'ArrowDown' }), { type: 'none' });
	});

	it('walks every node in drawn order with Home, End and the page keys, unconnected ones too', () => {
		assert.deepEqual(keyAction(at('w'), { key: 'Home' }), { type: 'focus', id: 'c' });
		assert.deepEqual(keyAction(at('w'), { key: 'End' }), { type: 'focus', id: 'lone' });
		assert.deepEqual(keyAction(at('s'), { key: 'PageDown' }), { type: 'focus', id: 'lone' });
		assert.deepEqual(keyAction(at('lone'), { key: 'PageDown' }), { type: 'focus', id: 'c' });
		assert.deepEqual(keyAction(at('c'), { key: 'PageUp' }), { type: 'focus', id: 'lone' });
		assert.deepEqual(keyAction(at('gone'), { key: 'PageDown' }), { type: 'focus', id: 'c' }, 'with no live focus, the first node');
		assert.deepEqual(keyAction(at('gone'), { key: 'PageUp' }), { type: 'focus', id: 'lone' }, 'with no live focus, the last node');
	});

	it('inspects the focused node on Enter, closes on Escape and lists the keys on ?', () => {
		assert.deepEqual(keyAction(at('n'), { key: 'Enter' }), { type: 'inspect', id: 'n' });
		assert.deepEqual(keyAction(at(null), { key: 'Enter' }), { type: 'none' });
		assert.deepEqual(keyAction(at('n'), { key: 'Escape' }), { type: 'clear' });
		assert.deepEqual(keyAction(at('n'), { key: '?' }), { type: 'help' });
	});

	it('leaves keys with Ctrl, Meta or Alt, and an empty canvas, alone', () => {
		for (const mod of ['ctrlKey', 'metaKey', 'altKey']) assert.deepEqual(keyAction(at('c'), { key: 'ArrowRight', [mod]: true }), { type: 'none' });
		assert.deepEqual(keyAction({ model: EMPTY_MODEL, positions: new Map(), focusedId: null }, { key: 'Home' }), { type: 'none' });
	});

	it('moves DOM focus at once to the node already focused, and otherwise on the next focus change only', () => {
		const move = new KeyboardMove();
		assert.equal(move.request('a', 'a'), true, 'Home on the first node moves DOM focus now: no focus change follows');
		assert.equal(move.request('b', 'a'), false, 'a move elsewhere waits for the focus change');
		assert.equal(move.take('b'), true);
		assert.equal(move.take('b'), false, 'taken once');
		move.request('c', 'a');
		assert.equal(move.take('d'), false, 'any other focus change clears it');
		assert.equal(move.take('c'), false);
	});
});
