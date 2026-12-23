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
 * the key leaves focus on; the pointer again takes it off. Then its close and
 * add buttons: named, beside the tabs, and one tab stop kept for the tabs. Run
 * via `./builder shell:test`.
 *
 * The runner has no DOM, so the strip is drawn by a shallow render
 * (util/testShallow) beside a stand-in document (util/testDom), and its tabs'
 * handlers are called as the browser would.
 */

import assert from 'node:assert/strict';
import { after, mock, test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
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

// TabControl measures its tabs in useLayoutEffect, which React 18 warns about on every server render.
const reportError = console.error.bind(console);
mock.method(console, 'error', (...args: unknown[]) => {
	if (!String(args[0]).includes('useLayoutEffect')) reportError(...args);
});

type Props = Record<string, unknown> & { children?: unknown };
type Key = { key: string; prevented: boolean; preventDefault: () => void };

const menu = { entries: [{ id: 'a', label: 'A' }, { id: 'b', label: 'B' }, { id: 'c', label: 'C' }] };

/** Renders a TabControl and also returns the element tree it produced, so its handlers can be called. */
function render(props: Partial<ITabControlProps>): { html: string; element: React.ReactElement } {
	let element: React.ReactElement | null = null;
	function Probe(): React.ReactElement {
		element = TabControl({ menu, activeId: 'a', onSelect: () => {}, ...props });
		return element;
	}
	const html = renderToStaticMarkup(<Probe />);
	return { html, element: element as unknown as React.ReactElement };
}

/** The props of every element in the tree that `match` accepts, in document order. */
function find(node: unknown, match: (p: Props) => boolean, out: Props[] = []): Props[] {
	if (Array.isArray(node)) node.forEach((n) => find(n, match, out));
	else if (React.isValidElement(node)) {
		const p = node.props as Props;
		if (match(p)) out.push(p);
		find(p.children, match, out);
	}
	return out;
}

const tabs = (element: React.ReactElement): Props[] => find(element, (p) => p.role === 'tab');
const tabStops = (html: string): string[] => [...html.matchAll(/role="tab"[^>]*tabindex="(-?\d)"/g)].map((m) => m[1]);

/** Sends a keydown with only what the handler reads to `tab`, and returns the event. */
function press(tab: Props, k: string): Key {
	const e: Key = { key: k, prevented: false, preventDefault: () => (e.prevented = true) };
	(tab.onKeyDown as (e: Key) => void)(e);
	return e;
}

test('without onClose or onAdd the strip has no buttons and keeps one tab stop', () => {
	const { html } = render({});
	assert.doesNotMatch(html, /<button|role="presentation"|aria-keyshortcuts/);
	assert.deepEqual(tabStops(html), ['0', '-1', '-1']);
});

test('onClose gives every tab a named close button beside it in the tab order; tabs keep one tab stop', () => {
	const { html, element } = render({ activeId: 'b', onClose: () => {} });
	const buttons = [...html.matchAll(/<button[^>]*>/g)].map((m) => m[0]);
	assert.deepEqual(buttons.map((b) => b.match(/aria-label="([^"]+)"/)?.[1]), ['Close A', 'Close B', 'Close C']);
	assert.ok(buttons.every((b) => !/tabindex/.test(b)));
	assert.deepEqual(tabStops(html), ['-1', '0', '-1']);
	assert.ok(tabs(element).every((t) => find(t.children, (p) => p.type === 'button').length === 0));
});

test('a close button or Delete on a focused tab closes that tab without selecting it; Delete needs onClose', () => {
	const closed: string[] = [];
	const selected: string[] = [];
	const { element } = render({ onSelect: (id) => selected.push(id), onClose: (id) => closed.push(id) });
	(find(element, (p) => p['aria-label'] === 'Close C')[0].onClick as () => void)();
	assert.equal(press(tabs(element)[1], 'Delete').prevented, true);
	assert.equal(press(tabs(render({ onSelect: (id) => selected.push(id) }).element)[1], 'Delete').prevented, false);
	assert.deepEqual([closed, selected], [['c', 'b'], []]);
});

test('onAdd renders one tabbable add button after the tablist, also with no tabs left', () => {
	let added = 0;
	const { html, element } = render({ onAdd: () => added++ });
	const [tablist] = find(element, (p) => p.role === 'tablist');
	assert.equal(find(tablist.children, (p) => p['aria-label'] === 'Add tab').length, 0);
	assert.match(html, /<button type="button" title="Add tab" aria-label="Add tab"(?![^>]*tabindex)/);
	(find(element, (p) => p['aria-label'] === 'Add tab')[0].onClick as () => void)();
	assert.equal(added, 1);
	assert.match(render({ menu: { entries: [] }, activeId: '', onAdd: () => {}, addLabel: 'New query' }).html, /<button[^>]*aria-label="New query"/);
});

test('arrow keys still move between tabs when close and add buttons are shown', () => {
	const selected: string[] = [];
	const [first] = tabs(render({ onSelect: (id) => selected.push(id), onClose: () => {}, onAdd: () => {} }).element);
	for (const k of ['ArrowRight', 'ArrowLeft', 'End']) press(first, k);
	assert.deepEqual(selected, ['b', 'c', 'c']);
});
