// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { mock, test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { TabControl, type ITabControlProps } from './TabControl';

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
