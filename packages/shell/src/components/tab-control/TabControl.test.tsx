// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { mock, test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { TabControl, type ITabControlProps } from './TabControl';
import { cardHeaderChrome } from '../card/Card';

// TabControl measures its tabs in useLayoutEffect, which React 18 warns about on every server render.
const reportError = console.error.bind(console);
mock.method(console, 'error', (...args: unknown[]) => {
	if (!String(args[0]).includes('useLayoutEffect')) reportError(...args);
});

type Props = Record<string, unknown> & { children?: unknown };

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

/** A keydown event with only what the handler reads. */
function key(k: string): { key: string; prevented: boolean; preventDefault: () => void } {
	const e = { key: k, prevented: false, preventDefault: () => (e.prevented = true) };
	return e;
}

// =============================================================================
// Default rendering
// =============================================================================

test('without onClose or onAdd the strip has no buttons and keeps one tab stop', () => {
	const { html } = render({});
	assert.doesNotMatch(html, /<button|role="presentation"|aria-keyshortcuts/);
	assert.deepEqual(tabStops(html), ['0', '-1', '-1']);
});

test('the element painting the band carries data-rr-tab-strip, with or without buttons', () => {
	// Host stylesheets (the VS Code sidebar flattens the band) select the strip by this attribute.
	for (const props of [{}, { onClose: () => {}, onAdd: () => {} }]) {
		const banded = find(render(props).element, (p) => (p.style as { background?: string } | undefined)?.background === cardHeaderChrome.header.background);
		assert.equal(banded.length, 1);
		assert.equal(banded[0]['data-rr-tab-strip'], '');
	}
});

// =============================================================================
// Close buttons
// =============================================================================

test('onClose gives every tab a named close button in the tab order; tabs keep one tab stop', () => {
	const { html } = render({ activeId: 'b', onClose: () => {} });
	const buttons = [...html.matchAll(/<button[^>]*>/g)].map((m) => m[0]);
	assert.equal(buttons.length, 3);
	assert.deepEqual(buttons.map((b) => b.match(/aria-label="([^"]+)"/)?.[1]), ['Close A', 'Close B', 'Close C']);
	assert.ok(buttons.every((b) => !/tabindex/.test(b)));
	assert.deepEqual(tabStops(html), ['-1', '0', '-1']);
	assert.match(html, /role="tab"[^>]*aria-keyshortcuts="Delete"/);
});

test('pressing a close button closes that tab without selecting it', () => {
	const closed: string[] = [];
	const selected: string[] = [];
	const { element } = render({ onSelect: (id) => selected.push(id), onClose: (id) => closed.push(id) });
	const close = find(element, (p) => p['aria-label'] === 'Close C')[0];
	(close.onClick as () => void)();
	assert.deepEqual(closed, ['c']);
	assert.deepEqual(selected, []);
});

// =============================================================================
// Add button
// =============================================================================

test('onAdd renders one tabbable add button after the tablist, named by addLabel', () => {
	let added = 0;
	const { html, element } = render({ onAdd: () => added++ });
	assert.match(html, /role="tab"[^]*role="tab"[^]*role="tab"[^]*<button type="button" title="Add tab" aria-label="Add tab"/);
	const [tablist] = find(element, (p) => p.role === 'tablist');
	assert.equal(find(tablist.children, (p) => p['aria-label'] === 'Add tab').length, 0);
	assert.doesNotMatch(html, /aria-label="Add tab"[^>]*tabindex/);
	(find(element, (p) => p['aria-label'] === 'Add tab')[0].onClick as () => void)();
	assert.equal(added, 1);
	assert.match(render({ onAdd: () => {}, addLabel: 'New query' }).html, /aria-label="New query"/);
});

test('the add button still renders when no tabs remain', () => {
	const { html } = render({ menu: { entries: [] }, activeId: '', onAdd: () => {} });
	assert.match(html, /<button[^>]*aria-label="Add tab"/);
});

// =============================================================================
// Keyboard
// =============================================================================

test('arrow keys still move between tabs when close buttons are shown', () => {
	const selected: string[] = [];
	const { element } = render({ onSelect: (id) => selected.push(id), onClose: () => {}, onAdd: () => {} });
	const [first] = tabs(element);
	const onKeyDown = first.onKeyDown as (e: ReturnType<typeof key>) => void;
	onKeyDown(key('ArrowRight'));
	onKeyDown(key('ArrowLeft'));
	onKeyDown(key('End'));
	assert.deepEqual(selected, ['b', 'c', 'c']);
});

test('Delete on a focused tab calls onClose with its id, and does nothing without onClose', () => {
	const closed: string[] = [];
	const selected: string[] = [];
	const withClose = tabs(render({ onSelect: (id) => selected.push(id), onClose: (id) => closed.push(id) }).element);
	const e = key('Delete');
	(withClose[1].onKeyDown as (e: ReturnType<typeof key>) => void)(e);
	assert.deepEqual(closed, ['b']);
	assert.equal(e.prevented, true);
	assert.equal(selected.length, 0);

	const plain = tabs(render({ onSelect: (id) => selected.push(id) }).element);
	const e2 = key('Delete');
	(plain[1].onKeyDown as (e: ReturnType<typeof key>) => void)(e2);
	assert.equal(e2.prevented, false);
	assert.deepEqual(selected, []);
});
