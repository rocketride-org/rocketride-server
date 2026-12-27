// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the DetailPanel drawer's size: a right drawer is its
 * width, never wider than its container, so a container narrower than the
 * drawer (a 300px sidebar) holds it whole instead of clipping its left side.
 * Drawn by a static render. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import { DetailPanel } from './DetailPanel';

/**
 * The style of the drawer box in rendered markup: the element that carries its width.
 *
 * @param html - The markup.
 * @param size - The width or height it was given, in pixels.
 * @param axis - Which one.
 * @returns The style attribute's text.
 */
function drawerStyle(html: string, size: number, axis: 'width' | 'height'): string {
	const style = [...html.matchAll(/style="([^"]*)"/g)].map((match) => match[1]).find((text) => text.includes('position:absolute') && new RegExp(`(^|;)${axis}:${size}px`).test(text));
	assert.ok(style, `the drawer box renders with its ${axis}`);
	return style;
}

describe('DetailPanel size', () => {
	it('a right drawer is its width, and never wider than its container', () => {
		const html = renderToStaticMarkup(
			<DetailPanel open title="Connection" onClose={() => undefined} width={460} resizable={false}>
				body
			</DetailPanel>
		);
		assert.match(drawerStyle(html, 460, 'width'), /max-width:100%/);
	});

	it('a bottom tray spans its container and takes no width cap', () => {
		const html = renderToStaticMarkup(
			<DetailPanel open title="Console" onClose={() => undefined} side="bottom" height={240} resizable={false}>
				body
			</DetailPanel>
		);
		assert.doesNotMatch(drawerStyle(html, 240, 'height'), /max-width/);
	});
});
