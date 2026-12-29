// MIT License
//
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

/**
 * node:test suite for where the Desktop puts its plan box: when it starts
 * minimised, and how the content keeps clear of it at the window's right
 * edge. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { columnRoom, isMinimised } from './planLayout';

test('the box starts minimised under 1280px wide, and a saved choice wins', () => {
	assert.equal(isMinimised(undefined, 390), true);
	assert.equal(isMinimised(undefined, 1920), false);
	assert.equal(isMinimised(false, 390), false);
	assert.equal(isMinimised(true, 1920), true);
});

test('beside the open card the centred column moves left only as far as it must, then narrows', () => {
	// The host pads the root 32px; the card hangs 16px from the right edge, 288 wide, 24px from the content
	const room = (width: number, open = true) => columnRoom({ left: 32, right: width - 32 }, width, 16, open);
	// 1440: the 880 column moves from 280 to 232
	assert.deepEqual(room(1440), { margin: 0, left: 200, right: 296, ring: 0 });
	// 1280: from 200 to 72
	assert.deepEqual(room(1280), { margin: 0, left: 40, right: 296, ring: 0 });
	// 1100: to the left edge, and 740 wide
	assert.deepEqual(room(1100), { margin: 0, left: 0, right: 296, ring: 0 });
	// Minimised it stays centred
	assert.deepEqual(room(1440, false), { margin: 0, left: 0, right: 0, ring: 0 });
});
