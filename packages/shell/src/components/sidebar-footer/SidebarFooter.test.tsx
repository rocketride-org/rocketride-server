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
 * node:test suite for the sidebar footer's account row: a menu item that
 * counts something waiting for the person shows that count on the row itself,
 * where it is seen without opening the menu, titled with the item's status
 * line; with nothing counted the row shows no count. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import { SidebarFooter } from './SidebarFooter';

test('a counted menu item shows its count on the account row, titled with its status line', () => {
	const row = renderToStaticMarkup(<SidebarFooter collapsed={false} userName="Tara Admin" menuItems={[{ id: 'settings', label: 'Settings', count: 2, statusText: '2 requests wait for your answer' }]} />);
	assert.match(row, /title="2 requests wait for your answer"[^>]*>2</);
});

test('the count shows on the collapsed row too, and nothing shows while nothing is counted', () => {
	const collapsed = renderToStaticMarkup(<SidebarFooter collapsed userName="Tara Admin" menuItems={[{ id: 'settings', label: 'Settings', count: 1, statusText: '1 request waits for your answer' }]} />);
	assert.match(collapsed, /title="1 request waits for your answer"[^>]*>1</);
	const none = renderToStaticMarkup(<SidebarFooter collapsed={false} userName="Tara Admin" menuItems={[{ id: 'settings', label: 'Settings' }]} />);
	assert.doesNotMatch(none, /wait/);
});
