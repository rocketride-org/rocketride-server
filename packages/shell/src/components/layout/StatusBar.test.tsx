// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the status bar's two layouts. With no centre content the
 * bar is the one-row layout (identity, app slot, status) unchanged. With an
 * app's centre content (e.g. an app's mode switch) it becomes three grid
 * columns: the centre content centred on the bar; the identity + app slot on
 * the left, never squeezed below the app's own content (its buttons), with
 * plain app text giving way first; the shell status on the right, clipping
 * with an ellipsis. On a narrow window the identity gives way by viewport
 * width. Run via `./builder shell:test`.
 */

/// <reference types="node" />

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import StatusBar from './StatusBar';

// =============================================================================
// HELPERS
// =============================================================================

const BASE = { appName: 'RocketRide', isConnected: true, isAuthenticated: true, statusMessage: 'Saved', onToggleBottomPanel: () => undefined };

const CENTER = <i data-center-marker="1">switch</i>;

/** The length StatusBar uses to drop a part below a viewport width (its fromViewport()). */
const below = (px: number): string => `max(0px, calc((100vw - ${px - 0.2}px) * 1000))`;
/** Escapes a string for a RegExp. */
const esc = (s: string): string => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const APP = <b data-app-marker="1">2 pending</b>;

/**
 * Splits the bar's markup into its outer opening tag and its direct child elements (each as markup).
 *
 * @param html - The bar's static markup.
 * @returns The bar's opening tag and its direct children.
 */
function columns(html: string): { open: string; children: string[] } {
	const open = /^<div[^>]*>/.exec(html)?.[0] ?? '';
	const inner = html.slice(open.length, html.length - '</div>'.length);
	const children: string[] = [];
	let depth = 0;
	let start = 0;
	for (const match of inner.matchAll(/<(\/?)([a-zA-Z0-9]+)[^>]*?(\/?)>/g)) {
		const [, closing, , selfClosing] = match;
		if (selfClosing) continue;
		if (!closing) {
			if (depth === 0) start = match.index ?? 0;
			depth++;
		} else {
			depth--;
			if (depth === 0) children.push(inner.slice(start, (match.index ?? 0) + match[0].length));
		}
	}
	return { open, children };
}

// =============================================================================
// TESTS
// =============================================================================

/** The bar with no centre content, exactly as the one-row layout draws it (BASE props + APP). */
const ROW_MARKUP = '<div data-rr-tour="status-bar" style="height:32px;flex-shrink:0;background-color:var(--rr-bg-paper);color:var(--rr-text-secondary);font-size:var(--rr-font-size-widget);font-weight:500;display:flex;align-items:center;justify-content:space-between;padding:0 12px;border-top:1px solid var(--rr-border)">' + '<div style="display:flex;align-items:center;gap:8px"><span style="cursor:pointer">RocketRide</span><span style="width:8px;height:8px;border-radius:50%;background-color:var(--rr-color-success);display:inline-block"></span><span>Connected</span></div>' + '<div style="display:flex;align-items:center;gap:8px;flex:1;min-width:0;overflow:hidden;padding:0 12px"><b data-app-marker="1">2 pending</b></div>' + '<div style="display:flex;align-items:center;gap:8px"><span>Saved</span><span style="color:var(--rr-brand);font-weight:600">Ready</span></div>' + '</div>';

describe('StatusBar without centre content', () => {
	it('draws the one-row layout unchanged: identity, app slot, status as three flex siblings', () => {
		for (const html of [renderToStaticMarkup(<StatusBar {...BASE} appContent={APP} />), renderToStaticMarkup(<StatusBar {...BASE} appContent={APP} centerContent={null} />)]) {
			assert.equal(html, ROW_MARKUP);
		}
	});

	it('has no grid, no centre column and no ellipsis styling, with or without app content', () => {
		const html = renderToStaticMarkup(<StatusBar {...BASE} appContent="3 pending" />);
		assert.doesNotMatch(html, /grid/);
		assert.doesNotMatch(html, /text-overflow/);
		assert.doesNotMatch(html, /<span[^>]*>3 pending/, 'text app content is not wrapped');
		assert.equal(columns(html).children.length, 3);
		assert.equal(columns(renderToStaticMarkup(<StatusBar {...BASE} />)).children.length, 2, 'no app content: identity and status only');
	});
});

describe('StatusBar with centre content', () => {
	it('renders centerContent in its own (middle) column, with the app slot in the left column', () => {
		const html = renderToStaticMarkup(<StatusBar {...BASE} appContent={APP} centerContent={CENTER} />);
		const { children } = columns(html);
		assert.equal(children.length, 3, 'the bar has exactly three columns');
		assert.match(children[1], /data-center-marker/, 'the centre content is in the middle column');
		assert.doesNotMatch(children[0], /data-center-marker/);
		assert.doesNotMatch(children[2], /data-center-marker/);
		assert.match(children[0], /data-app-marker/);
		assert.doesNotMatch(children[1], /data-app-marker/);
		assert.match(children[0], /RocketRide/);
		assert.match(children[2], /Saved/);
	});

	it('lays the bar out as a grid that centres the middle column while the left content fits in half the bar', () => {
		const html = renderToStaticMarkup(<StatusBar {...BASE} appContent={APP} centerContent={CENTER} />);
		const { open } = columns(html);
		assert.match(open, /display:grid/);
		// equal 1fr sides centre the middle column; the left one's minimum is its content (auto), the right one's is 0
		assert.match(open, /grid-template-columns:minmax\(auto, 1fr\) auto minmax\(0, 1fr\)/);
		assert.match(open, /overflow:hidden/, 'nothing spills past the bar on a very narrow window');
		const tight = esc(`max(8px, min(12px, ${below(520)}))`);
		assert.match(open, new RegExp(`padding:0 ${tight}`), 'the side padding tightens to 8px below 520px');
		assert.match(open, new RegExp(`column-gap:${tight}`));
	});

	it('never squeezes the left column below its content: it does not clip, so the app content keeps its width (and its buttons)', () => {
		const html = renderToStaticMarkup(<StatusBar {...BASE} appContent={APP} centerContent={CENTER} />);
		const { children } = columns(html);
		const left = /^<div[^>]*>/.exec(children[0])?.[0] ?? '';
		assert.doesNotMatch(left, /min-width:0/, 'a 0 minimum would let the grid squeeze it to half the bar');
		assert.doesNotMatch(left, /overflow:hidden/, 'a clipping column has a 0 automatic minimum');
		assert.match(left, /white-space:nowrap/);
		assert.doesNotMatch(left, /gap:/, 'margins space the identity (flex gap is Chrome 84 / Safari 14.1)');
		assert.match(children[0], />RocketRide<\/span>/);
		assert.match(children[0], />Connected<\/span>/);
	});

	it("does not cap the app slot: its content keeps its minimum (an app's buttons), and plain text from the app gives way instead", () => {
		const html = renderToStaticMarkup(<StatusBar {...BASE} appContent={APP} centerContent={CENTER} />);
		assert.doesNotMatch(html, /max-width:calc/, 'no viewport cap on the slot');
		assert.match(columns(html).children[0], new RegExp(`<div style="[^"]*flex:1;min-width:0;overflow:hidden;padding:0 0 0 ${esc(`max(8px, min(20px, ${below(520)}))`)}"><b data-app-marker`));
		const text = renderToStaticMarkup(<StatusBar {...BASE} appContent="3 pending" centerContent={CENTER} />);
		assert.match(columns(text).children[0], /<span style="min-width:0;overflow:hidden;text-overflow:ellipsis;width:0;flex-grow:1">3 pending<\/span>/, 'a 0 width that grows: it adds nothing to the left column');
	});

	it('on a narrow window the identity gives way by viewport width: its name below 600px, its state label below 520px; the dot stays, titled with the state', () => {
		const left = columns(renderToStaticMarkup(<StatusBar {...BASE} appContent={APP} centerContent={CENTER} />)).children[0];
		assert.match(left, new RegExp(`<span style="cursor:pointer;overflow:hidden;max-width:${esc(below(600))}">RocketRide</span>`));
		assert.match(left, new RegExp(`flex-shrink:0;margin-left:${esc(`min(8px, ${below(600)})`)}" title="Connected"></span>`));
		assert.match(left, new RegExp(`<span style="overflow:hidden;max-width:${esc(below(520))};margin-left:${esc(`min(8px, ${below(520)})`)}">Connected</span>`));
		assert.doesNotMatch(left, /display:none/, 'clipped, not removed: the labels stay in the accessibility tree');
	});

	it('lets the right column shrink to nothing and clip its text', () => {
		const html = renderToStaticMarkup(<StatusBar {...BASE} appContent={APP} centerContent={CENTER} />);
		const right = /^<div[^>]*>/.exec(columns(html).children[2])?.[0] ?? '';
		assert.match(right, /min-width:0/);
		assert.match(right, /overflow:hidden/);
		assert.match(right, /white-space:nowrap/);
	});

	it('ends text with an ellipsis: status message and text app content; element app content is left as given', () => {
		const ellipsis = /<span style="[^"]*min-width:0;overflow:hidden;text-overflow:ellipsis[^"]*">/;
		const text = renderToStaticMarkup(<StatusBar {...BASE} appContent="3 pending" centerContent={CENTER} />);
		const { children } = columns(text);
		assert.match(children[0], new RegExp(ellipsis.source + '3 pending'));
		assert.match(children[2], new RegExp(ellipsis.source + 'Saved'));
		assert.match(children[2], new RegExp(ellipsis.source + 'Ready'), '"Ready" ends in an ellipsis instead of being cut at its start');
		const element = renderToStaticMarkup(<StatusBar {...BASE} appContent={APP} centerContent={CENTER} />);
		assert.match(element, /overflow:hidden;padding:[^"]*"><b data-app-marker/, 'an element is mounted directly in the app slot');
	});

	it('without app content the left column holds only the identity', () => {
		const html = renderToStaticMarkup(<StatusBar {...BASE} centerContent={CENTER} />);
		const { children } = columns(html);
		assert.equal(children.length, 3);
		assert.doesNotMatch(children[0], /data-app-marker/);
		assert.match(children[1], /data-center-marker/);
	});
});
