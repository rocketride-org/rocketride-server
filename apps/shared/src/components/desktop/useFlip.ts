// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * useFlip: the Desktop's glide. After every commit it measures each marked
 * piece (`data-flip-key`, glided as `data-flip-kind`) under the root. When the
 * Day 1 look, the tile style or the plan box changed since the last commit,
 * the pieces glide as `planMorph` plans it, and the pieces that left fade as
 * copies in a layer over the root. When only places changed (a remove, a
 * move, a group folding), what moved slides, translate only, and a new tile
 * pops in. With reduced motion (read at each change), or where the browser
 * has no Web Animations, nothing glides: the new layout is simply there.
 */

import { useEffect, useLayoutEffect, useRef, type RefObject } from 'react';
import { GHOST_SPARE_MS, MOVE_TIMING, POP_IN, flipDelta, flipMode, isStill, planMorph, relBox, tf, timingOf, type FlipKind, type FlipMode, type FlipState, type Piece } from './flip';

/** One measured piece and the element it was measured on. */
interface Measured extends Piece {
	el: HTMLElement;
	/** For words: their look, so a fading copy keeps it after it leaves its tile. */
	look?: Record<string, string>;
}

/** The text styles a fading copy of words keeps. */
const LOOK = ['font', 'fontSize', 'fontWeight', 'lineHeight', 'letterSpacing', 'color', 'display', 'webkitLineClamp', 'webkitBoxOrient', 'overflow', 'whiteSpace', 'textAlign', 'textOverflow'];

/** How long after the last commit the boxes are measured again, once every entrance and glide has settled, in ms. */
const SETTLE_MS = 950;

/**
 * Measures every marked piece under the root, relative to the root. A piece
 * that is not drawn (folded away, hidden) is left out.
 *
 * @param root - The Desktop's root.
 * @returns Each piece by its key, in page order.
 */
function measure(root: HTMLElement): Map<string, Measured> {
	// The root moves left beside the open plan box (a negative left margin): measure from where it would be, so that move glides too
	const r0 = root.getBoundingClientRect();
	const moved = (root.style && parseFloat(root.style.marginLeft)) || 0;
	const rootBox = { left: r0.left - moved, top: r0.top, width: r0.width, height: r0.height };
	const out = new Map<string, Measured>();
	root.querySelectorAll<HTMLElement>('[data-flip-key]').forEach((el) => {
		const key = el.getAttribute('data-flip-key');
		if (!key || out.has(key)) return;
		const r = el.getBoundingClientRect();
		if (!r.width && !r.height) return;
		const k = el.getAttribute('data-flip-kind');
		const kind: FlipKind = k === 'mid' || k === 'lt' ? k : 'box';
		const host = typeof el.closest === 'function' ? el.parentElement?.closest('[data-flip-key^="group:"]') : null;
		const piece: Measured = { el, box: relBox(r, rootBox), kind, group: host?.getAttribute('data-flip-key') ?? undefined };
		if (kind === 'mid' && /^(name|desc|status):/.test(key) && typeof window.getComputedStyle === 'function') {
			const cs = window.getComputedStyle(el) as unknown as Record<string, string>;
			piece.look = {};
			LOOK.forEach((p) => {
				if (cs[p]) (piece.look as Record<string, string>)[p] = cs[p];
			});
			if (key.startsWith('name:') && typeof document.createRange === 'function') {
				const range = document.createRange();
				range.selectNodeContents(el);
				piece.text = relBox(range.getBoundingClientRect(), rootBox);
				piece.fs = parseFloat(cs.fontSize) || 0;
			}
		}
		out.set(key, piece);
	});
	return out;
}

/** What a glide leaves running: its animations, its timers and the layer of copies. */
interface Live {
	running: Animation[];
	timers: ReturnType<typeof setTimeout>[];
	layer: HTMLElement | null;
}

/**
 * Stops what is running: the glides, and the copies of what left.
 *
 * @param live - What is running.
 */
function stop(live: Live): void {
	live.running.forEach((animation) => animation.cancel());
	live.running = [];
	live.timers.forEach(clearTimeout);
	live.timers = [];
	live.layer?.parentNode?.removeChild(live.layer);
	live.layer = null;
}

/**
 * Whether the person asked for less motion (read each time, so a change in the system setting holds at once).
 *
 * @returns True with reduced motion.
 */
function reducedMotion(): boolean {
	return typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * Whether the browser can glide at all.
 *
 * @returns True with Web Animations.
 */
function canAnimate(): boolean {
	return typeof Element !== 'undefined' && typeof Element.prototype.animate === 'function';
}

/**
 * Glides the Desktop's marked pieces when its look or its places change.
 *
 * @param rootRef - The Desktop's root.
 * @param state - What its look depends on now.
 */
export function useFlip(rootRef: RefObject<HTMLElement>, state: FlipState): void {
	const last = useRef<{ boxes: Map<string, Measured>; state: FlipState } | null>(null);
	const settle = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
	// The boxes from before a look change, kept until the next frame: a change can take two commits before
	// paint (the plan box's reserve lands in a second one), and the glide must start from what was on screen
	const origin = useRef<{ boxes: Map<string, Measured>; mode: FlipMode } | null>(null);

	const live = useRef<Live>({ running: [], timers: [], layer: null });

	useEffect(() => {
		const now = live.current;
		return () => {
			clearTimeout(settle.current);
			stop(now);
		};
	}, []);

	// Every commit: the boxes must be fresh whenever the next change comes
	useLayoutEffect(() => {
		const root = rootRef.current;
		if (!root || typeof window === 'undefined') return;
		const prev = last.current;
		const change = prev ? flipMode(prev.state, state) : null;
		const from = origin.current ?? (change && prev ? { boxes: prev.boxes, mode: change } : null);
		// A new glide first cuts the running one short, so the boxes measured are where things really land
		if (from) stop(live.current);

		const boxes = measure(root);
		last.current = { boxes, state: { ...state } };
		// Measured again once entrances and glides have settled, so the next change starts from where things rest
		clearTimeout(settle.current);
		settle.current = setTimeout(() => {
			if (rootRef.current && last.current) last.current.boxes = measure(rootRef.current);
		}, SETTLE_MS);

		if (!from) return;
		if (!origin.current && from.mode !== 'move' && typeof window.requestAnimationFrame === 'function') {
			origin.current = from;
			window.requestAnimationFrame(() => (origin.current = null));
		}
		if (!canAnimate() || reducedMotion()) return;
		const had = Array.from(from.boxes.keys()).some((key) => key.startsWith('tile:'));

		if (from.mode === 'move') {
			// A change of places: groups slide, and what is inside them only by what is left over; a new tile pops in
			const shift = new Map<string, { dx: number; dy: number }>();
			const slide = (el: HTMLElement, dx: number, dy: number): void => {
				live.current.running.push(el.animate([{ transform: tf(dx, dy) }, { transform: 'none' }], MOVE_TIMING));
			};
			boxes.forEach((piece, key) => {
				const before = from.boxes.get(key);
				if (!key.startsWith('group:') || !before) return;
				const d = flipDelta(before.box, piece.box, 'lt');
				if (isStill(d)) return;
				shift.set(key, d);
				slide(piece.el, d.dx, d.dy);
			});
			boxes.forEach((piece, key) => {
				if (key.startsWith('group:') || /^(icon|name|desc|status):/.test(key)) return;
				const before = from.boxes.get(key);
				if (!before) {
					if (had && key.startsWith('tile:') && !piece.el.hasAttribute('data-rr-arriving')) live.current.running.push(piece.el.animate(POP_IN.frames, POP_IN.timing));
					return;
				}
				const g = piece.group ? shift.get(piece.group) : undefined;
				const dx = before.box.left - piece.box.left - (g ? g.dx : 0);
				const dy = before.box.top - piece.box.top - (g ? g.dy : 0);
				if (Math.abs(dx) >= 0.5 || Math.abs(dy) >= 0.5) slide(piece.el, dx, dy);
			});
			return;
		}

		// The plan box's glide moves the greeting and the tools even with no tile drawn (an empty Desktop, Find with no match)
		if (!had && from.mode !== 'plan') return;
		const lead = state.style === 'icons' ? 'x' : 'y';
		const plan = planMorph(from.boxes, boxes, from.mode, lead);
		plan.steps.forEach(({ key, frames, timing }) => {
			const piece = boxes.get(key);
			if (piece) live.current.running.push(piece.el.animate(frames, timing));
		});
		if (plan.ghosts.length === 0) return;

		// The copies of what left, in a layer over the root, each where it was and with its old look
		const o = timingOf(from.mode);
		const holder = document.createElement('div');
		holder.setAttribute('aria-hidden', 'true');
		holder.setAttribute('data-rr-flip-ghosts', '');
		Object.assign(holder.style, { position: 'absolute', top: '0px', left: '0px', width: '0px', height: '0px', overflow: 'visible', pointerEvents: 'none', zIndex: '1' });
		root.appendChild(holder);
		live.current.layer = holder;
		plan.ghosts.forEach(({ key, to, fadeBy }) => {
			const piece = from.boxes.get(key);
			if (!piece) return;
			const copy = piece.el.cloneNode(true) as HTMLElement;
			[copy, ...Array.prototype.slice.call(copy.querySelectorAll('[data-flip-key], [id]'))].forEach((el: HTMLElement) => {
				el.removeAttribute('data-flip-key');
				el.removeAttribute('id');
			});
			if (piece.look) Object.assign(copy.style, piece.look);
			Object.assign(copy.style, {
				position: 'absolute',
				margin: '0px',
				left: `${piece.box.left}px`,
				top: `${piece.box.top}px`,
				width: `${piece.box.width}px`,
				height: `${piece.box.height}px`,
				boxSizing: 'border-box',
				transform: 'none',
				transformOrigin: '0 0',
				animation: 'none',
			});
			holder.appendChild(copy);
			const fade = copy.animate(
				[
					{ opacity: 1, transform: 'none' },
					{ opacity: 0, offset: fadeBy },
					{ opacity: 0, transform: to },
				],
				{ ...o, fill: 'forwards' }
			);
			fade.onfinish = () => copy.parentNode?.removeChild(copy);
			live.current.running.push(fade);
		});
		live.current.timers.push(
			setTimeout(() => {
				if (live.current.layer === holder) live.current.layer = null;
				holder.parentNode?.removeChild(holder);
			}, o.duration + GHOST_SPARE_MS)
		);
	});
}
