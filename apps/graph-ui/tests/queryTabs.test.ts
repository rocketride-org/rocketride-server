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
// QUERY TABS — at most eight per connection, closable, the last one stays
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { INITIAL_QUERY_TABS, MAX_QUERY_TABS, addQueryTab, closeQueryTab } from '../src/graph/queryTabs';

/** The state after `count` adds from the initial one. */
function added(count: number) {
	let state = INITIAL_QUERY_TABS;
	for (let i = 0; i < count; i++) state = addQueryTab(state);
	return state;
}

describe('query tabs', () => {
	it('holds at most eight tabs, and a tab added after a close never reuses an id', () => {
		const full = added(MAX_QUERY_TABS - 1);
		assert.equal(MAX_QUERY_TABS, 8);
		assert.equal(full.tabs.length, 8);
		assert.equal(full.activeId, full.tabs[7].id);
		assert.equal(addQueryTab(full), full);

		const reopened = addQueryTab(closeQueryTab(full, full.tabs[7].id));
		assert.equal(reopened.tabs.length, 8);
		assert.ok(!full.tabs.some((tab) => tab.id === reopened.activeId));
	});

	it('closing the active tab activates its right neighbour, or its left one when it was last; the only tab stays', () => {
		const three = added(2);
		const [first, second, third] = three.tabs.map((tab) => tab.id);
		assert.equal(closeQueryTab({ ...three, activeId: second }, second).activeId, third);
		assert.equal(closeQueryTab(three, third).activeId, second);
		assert.equal(closeQueryTab(three, first).activeId, third);
		assert.equal(closeQueryTab(INITIAL_QUERY_TABS, INITIAL_QUERY_TABS.activeId), INITIAL_QUERY_TABS);
	});
});
