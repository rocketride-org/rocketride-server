// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * useFlip: the Desktop's glide. After every commit it measures each marked
 * element (`data-flip-key`, glided as `data-flip-kind`) under the root; when
 * the Day 1 look, the tile style or the plan box changed since the last
 * commit, each element that moved starts at its old place and glides to its
 * new one, and each new one fades in. With reduced motion, or where the
 * browser has no Web Animations, nothing glides: the new layout is simply
 * there. No timers, no copies of elements, no library.
 */

import { useLayoutEffect, useRef, type RefObject } from 'react';
import { FLIP_TIMING, MOVE_TIMING, flipDelta, isStill, lookChanged, onlyMoved, relBox, type Box, type FlipKind, type FlipState } from './flip';

/** One measured element. */
interface Measured {
	el: HTMLElement;
	box: Box;
	kind: FlipKind;
}

/**
 * Measures every marked element under the root, relative to the root.
 *
 * @param root - The Desktop's root.
 * @returns Each element by its key.
 */
function measure(root: HTMLElement): Map<string, Measured> {
	const rootBox = root.getBoundingClientRect();
	const out = new Map<string, Measured>();
	root.querySelectorAll<HTMLElement>('[data-flip-key]').forEach((el) => {
		const key = el.getAttribute('data-flip-key');
		if (!key || out.has(key)) return;
		out.set(key, { el, box: relBox(el.getBoundingClientRect(), rootBox), kind: el.getAttribute('data-flip-kind') === 'mid' ? 'mid' : 'box' });
	});
	return out;
}

/**
 * Whether the person asked for less motion (read each time, so a change in the system setting holds at once).
 *
 * @returns True with reduced motion.
 */
function reducedMotion(): boolean {
	return !!window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * Glides the Desktop's marked elements when its look changes.
 *
 * @param rootRef - The Desktop's root.
 * @param state - What its look depends on now.
 */
export function useFlip(rootRef: RefObject<HTMLElement>, state: FlipState): void {
	const last = useRef<{ boxes: Map<string, Measured>; state: FlipState } | null>(null);
	const running = useRef<Animation[]>([]);
	// The boxes from before a look change, kept until the next frame: a change can take two commits before
	// paint (the plan box's reserve lands in a second one), and the glide must start from what was on screen
	const origin = useRef<Map<string, Measured> | null>(null);

	// Every commit: the boxes must be fresh whenever the next change comes
	useLayoutEffect(() => {
		const root = rootRef.current;
		if (!root || typeof window === 'undefined') return;
		// A glide still running is cut short, so the boxes measured are where things really are
		running.current.forEach((animation) => animation.cancel());
		running.current = [];

		const boxes = measure(root);
		const prev = last.current;
		last.current = { boxes, state: { ...state } };

		if (!prev) return;
		// A change of places slides what moved (translate only); new or hidden-before elements just appear
		if (!origin.current && onlyMoved(prev.state, state)) {
			if (typeof Element.prototype.animate !== 'function' || reducedMotion()) return;
			boxes.forEach(({ el, box }, key) => {
				const before = prev.boxes.get(key);
				if (!before || !before.box.width || !box.width) return;
				const dx = before.box.left - box.left;
				const dy = before.box.top - box.top;
				if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) return;
				running.current.push(el.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'none' }], MOVE_TIMING));
			});
			return;
		}
		const from = origin.current ?? (lookChanged(prev.state, state) ? prev.boxes : null);
		if (!from) return;
		if (!origin.current && typeof window.requestAnimationFrame === 'function') {
			origin.current = from;
			window.requestAnimationFrame(() => (origin.current = null));
		}
		if (!Array.from(from.keys()).some((key) => key.startsWith('tile:'))) return;
		if (typeof Element.prototype.animate !== 'function' || reducedMotion()) return;

		boxes.forEach(({ el, box, kind }, key) => {
			const before = from.get(key);
			if (!before) {
				running.current.push(el.animate([{ opacity: 0 }, { opacity: 1 }], FLIP_TIMING));
				return;
			}
			const d = flipDelta(before.box, box, kind);
			if (isStill(d)) return;
			running.current.push(
				el.animate(
					[
						{ transform: `translate(${d.dx}px, ${d.dy}px) scale(${d.s})`, transformOrigin: '0 0' },
						{ transform: 'none', transformOrigin: '0 0' },
					],
					FLIP_TIMING,
				),
			);
		});
	});
}
