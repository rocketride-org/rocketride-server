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
 * line; with nothing counted the row shows no count. Also when the
 * gear is a button of its own, which announcements the plan foot shows, and the plan card in a collapsed sidebar. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import { newestAnnouncements } from '../../hooks/useAnnouncements';
import type { Announcement } from '../../hooks/useAnnouncements';
import { PlanFootCard } from './PlanFoot';
import type { PlanFootCardProps } from './PlanFoot';
import { AccountFooter, SidebarFooter } from './SidebarFooter';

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

test("the shell's footer adds a Settings button and keeps its extras collapsed; the exported one does neither", () => {
	assert.match(renderToStaticMarkup(<AccountFooter collapsed={false} userName="Tara Admin" onOpenSettings={() => {}} />), /<button[^>]*aria-label="Settings"/);
	assert.doesNotMatch(renderToStaticMarkup(<SidebarFooter collapsed={false} userName="Tara Admin" />), /<button/);
	assert.doesNotMatch(renderToStaticMarkup(<SidebarFooter collapsed extras="Extras" />), /Extras/);
	assert.match(renderToStaticMarkup(<AccountFooter collapsed keepExtras extras="Extras" />), /Extras/);
});

test('the collapsed plan card is a named button with a short count', () => {
	const card = (tokens: number, collapsed: boolean, status = ''): string => {
		const state = { plan: { appId: 'p', status, plan: null, allowance: { tokens: 10000, periodStart: null, periodDays: 30 } }, tokens, isAdmin: true, added: null } as unknown as PlanFootCardProps['state'];
		return renderToStaticMarkup(<PlanFootCard state={state} collapsed={collapsed} announcements={0} onExpand={() => {}} />);
	};
	assert.match(card(3599, true), /<button[^>]*aria-label="Free plan, 3,599 tokens left of 10,000\. Open the sidebar"/);
	assert.match(card(3599, true), />3\.5K</);
	assert.doesNotMatch(card(3599, false), /Open the sidebar/);
	assert.match(card(3599, true, 'past_due'), /tokens left of 10,000\. Payment past due\. Open the sidebar"[\s\S]*>!</);
});

test('the deck shows the newest announcements not dismissed, newest first, a shared date in feed order', () => {
	const item = (id: string, valid_from?: string): Announcement => ({ id, title: id, body: '', priority: 'info', valid_from });
	const feed = [item('undated'), item('june', '2026-06-22T00:00:00Z'), item('dec-a', '2026-12-04T00:00:00Z'), item('july', '2026-07-10T00:00:00Z'), item('dec-b', '2026-12-04T00:00:00Z')];
	const ids = (dismissed: string[], max: number): string[] => newestAnnouncements(feed, dismissed, max).map((a) => a.id);
	assert.deepEqual(ids([], 4), ['dec-a', 'dec-b', 'july', 'june']);
	assert.deepEqual(ids(['dec-a', 'july'], 4), ['dec-b', 'june', 'undated']);
});
