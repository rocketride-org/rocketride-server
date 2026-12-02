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

// =============================================================================
// ANNOUNCE — the write end of the polite live region
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { announce, getAnnouncement, subscribeAnnouncements } from '../src/a11y/announce';

describe('announce', () => {
	it('bumps the revision on every call, the same sentence included', () => {
		const start = getAnnouncement().revision;
		announce('Query finished');
		const first = getAnnouncement();
		announce('Query finished');
		const second = getAnnouncement();
		assert.deepEqual(first, { text: 'Query finished', revision: start + 1 });
		assert.deepEqual(second, { text: 'Query finished', revision: start + 2 });
		assert.notEqual(first, second);
	});

	it('hands back the same snapshot until the next announcement', () => {
		announce('Pinned');
		assert.equal(getAnnouncement(), getAnnouncement());
	});

	it('calls subscribers after each announcement until they unsubscribe', () => {
		const heard: string[] = [];
		const off = subscribeAnnouncements(() => heard.push(getAnnouncement().text));
		announce('One');
		announce('Two');
		off();
		announce('Three');
		assert.deepEqual(heard, ['One', 'Two']);
	});
});
