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
 * node:test suite for TabControl's keyboard focus ring: it follows the input
 * mode while a tab keeps focus. A tab pressed with the pointer shows no ring;
 * a key pressed on it then (Home, End, Enter, an arrow) shows it, on the tab
 * the key leaves focus on; the pointer again takes it off. Run via
 * `./builder shell:test`.
 *
 * The runner has no DOM, so the strip is drawn by a shallow render
 * (util/testShallow) beside a stand-in document (util/testDom), and its tabs'
 * handlers are called as the browser would.
 */

import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import React from 'react';
import { installFakeDom } from '../../util/testDom';
import { findAll, shallow } from '../../util/testShallow';

import { TabControl } from './TabControl';
import type { ITabControlProps } from './TabControl';

const page = installFakeDom();
after(() => page.uninstall());

/** An element's props, read loosely (the test calls what the strip wired). */
type AnyProps = Record<string, any>;

/** The strip's tabs. */
const tabsOf = (tree: React.ReactElement): AnyProps[] => findAll(tree, (element) => (element.props as AnyProps).role === 'tab').map((element) => element.props as AnyProps);

/** Whether a tab wears the keyboard focus ring. */
const ringed = (tab: AnyProps): boolean => String(tab.style?.boxShadow ?? '').includes('--rr-border-focus');

/** A key press as React hands it to a tab. */
const key = (name: string): AnyProps => ({ key: name, preventDefault: () => undefined });

test('a tab pressed with the pointer, then a key on it, wears the focus ring; the pointer takes it off again', () => {
	let activeId = 'a';
	const props: ITabControlProps = { menu: { entries: [{ id: 'a', label: 'A' }, { id: 'b', label: 'B' }, { id: 'c', label: 'C' }] }, activeId, onSelect: (id) => void (activeId = id) };
	const view = shallow(TabControl, props);
	let tabs = tabsOf(view.render());
	assert.equal(tabs.length, 3);

	// step: the pointer presses the first tab (it already has focus, so no focus event follows)
	tabs[0].onMouseDown();
	tabs[0].onClick();
	tabs = tabsOf(view.render({ activeId }));
	assert.equal(tabs.some(ringed), false, 'no ring after a pointer press');

	// step: Home on that same tab: the ring shows on it
	tabs[0].onKeyDown(key('Home'));
	tabs = tabsOf(view.render({ activeId }));
	assert.deepEqual(tabs.map(ringed), [true, false, false]);

	// step: End moves focus and the ring with it
	tabs[0].onKeyDown(key('End'));
	tabs = tabsOf(view.render({ activeId }));
	assert.equal(activeId, 'c');
	assert.deepEqual(tabs.map(ringed), [false, false, true]);

	// step: focus reaches a tab that only showed once active after that; the ring stays
	tabs[2].onFocus();
	tabs = tabsOf(view.render({ activeId }));
	assert.deepEqual(tabs.map(ringed), [false, false, true]);

	// step: the pointer on the focused tab takes the ring off; Enter brings it back
	tabs[2].onMouseDown();
	tabs = tabsOf(view.render({ activeId }));
	assert.equal(tabs.some(ringed), false, 'the pointer took the ring off');
	tabs[2].onKeyDown(key('Enter'));
	assert.deepEqual(tabsOf(view.render({ activeId })).map(ringed), [false, false, true]);
});
