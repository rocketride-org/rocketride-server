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
// CANVAS — ENVIRONMENT HOOKS (reduced motion, theme mode) AND CANVAS RULES
// =============================================================================
//
// The canvas draws with shell tokens only: the focus ring and an inspected
// node's ring in --rr-border-focus (the shell's "active" colour, which clears
// 3:1 in every theme, unlike --rr-brand), relationship lines in
// --rr-text-secondary, and canvas text in --rr-text-primary on a
// --rr-bg-paper halo.
// =============================================================================

import { useEffect, useState } from 'react';

/** The focus and inspected ring. */
export const ACCENT_TOKEN = '--rr-border-focus';

/** An ordinary relationship line. */
export const EDGE_TOKEN = '--rr-text-secondary';

/** Relationship type labels and node captions. */
const CANVAS_TEXT_TOKEN = '--rr-text-primary';

/**
 * Whether the user asked the system for reduced motion. Tracks changes.
 *
 * @returns True when `prefers-reduced-motion: reduce` matches.
 */
export function useReducedMotion(): boolean {
	const query = '(prefers-reduced-motion: reduce)';
	const [reduced, setReduced] = useState<boolean>(() => typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia(query).matches);
	useEffect(() => {
		if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
		const media = window.matchMedia(query);
		const onChange = (): void => setReduced(media.matches);
		onChange();
		// Safari 13 only has the legacy addListener/removeListener pair.
		if (typeof media.addEventListener === 'function') media.addEventListener('change', onChange);
		else media.addListener(onChange);
		return () => {
			if (typeof media.removeEventListener === 'function') media.removeEventListener('change', onChange);
			else media.removeListener(onChange);
		};
	}, []);
	return reduced;
}

/**
 * The shell's current palette mode (`--rr-palette-mode`), tracking theme switches.
 *
 * @returns `dark` or `light`.
 */
export function useThemeMode(): 'dark' | 'light' {
	const read = (): 'dark' | 'light' => {
		if (typeof document === 'undefined') return 'light';
		return getComputedStyle(document.documentElement).getPropertyValue('--rr-palette-mode').replace(/['"]/g, '').trim() === 'dark' ? 'dark' : 'light';
	};
	const [mode, setMode] = useState<'dark' | 'light'>(read);
	useEffect(() => {
		// The shell applies a theme by writing tokens onto the root element.
		const observer = new MutationObserver(() => setMode(read()));
		observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class', 'style'] });
		setMode(read());
		return () => observer.disconnect();
	}, []);
	return mode;
}

/** Id of the injected stylesheet (one insertion per document). */
const STYLE_ID = 'graph-ui-canvas-style';

/** Rules inline styles cannot express: focus rings, the inspected ring, the caption halo, the edge layer. */
const CANVAS_RULES = [
	'.graph-ui-canvas .react-flow__node { cursor: pointer; }',
	'.graph-ui-canvas .react-flow__node:focus { outline: none; }',
	`.graph-ui-canvas .react-flow__node:focus-visible .graph-ui-circle { outline: 3px solid var(${ACCENT_TOKEN}); outline-offset: 3px; }`,
	'.graph-ui-canvas .graph-ui-circle { border: 1px solid var(--rr-text-primary); }',
	`.graph-ui-canvas .graph-ui-node[data-selected="true"] .graph-ui-circle { box-shadow: 0 0 0 3px var(${ACCENT_TOKEN}); }`,
	`.graph-ui-canvas .graph-ui-caption { position: absolute; top: 100%; left: 50%; transform: translateX(-50%); margin-top: 5px; max-width: 150px; font-size: 11.5px; line-height: 1.2; text-align: center; color: var(${CANVAS_TEXT_TOKEN}); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; pointer-events: none; text-shadow: 0 0 3px var(--rr-bg-paper), 0 0 3px var(--rr-bg-paper); }`,
	`.graph-ui-canvas .graph-ui-edge-label { font-size: 10px; fill: var(${CANVAS_TEXT_TOKEN}); paint-order: stroke; stroke: var(--rr-bg-paper); stroke-width: 3px; stroke-linejoin: round; user-select: none; }`,
	'.graph-ui-canvas .graph-ui-edge-layer, .graph-ui-canvas .graph-ui-edge-layer * { pointer-events: none; }',
	// The viewport is a stacking context, so a negative index puts the edges behind its nodes and still in front of the page.
	'.graph-ui-canvas .react-flow__viewport-portal { z-index: -1; }',
].join('\n');

/** Inject the canvas rules once per document. */
export function ensureCanvasStyle(): void {
	if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CANVAS_RULES;
	document.head.appendChild(el);
}
