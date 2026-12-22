// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// FLIP: the Desktop's glide between two layouts
// =============================================================================
//
// When the Day 1 look ends or comes back, the tile style changes, or the plan
// box opens or minimises, every marked piece glides from where it was to
// where it is now: measure before (First), measure after (Last), start it at
// the old place with a transform (Invert), and let the transform run out
// (Play). Pieces, not whole tiles: a tile's icon moves and scales, its words
// only move, so text never stretches. Group boxes slide as one piece and what
// is inside them moves only by what is left over. A piece that arrives rides
// with the piece before it; a piece that leaves fades as a copy.
//
// This file is pure: the motion math, its keyframes and its constants.
// `useFlip` measures the pieces and runs what `planMorph` returns.

import type { TileStyle } from './tileStyle';

/** The timing of the main glide (Day 1 ending or coming back): 320ms on one easing curve. */
export const FLIP_TIMING = { duration: 320, easing: 'cubic-bezier(.4,0,.2,1)' };

/** The timing of the glide when the plan box opens or minimises: the box's own curve. */
export const PLAN_TIMING = { duration: 460, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' };

/** The timing of a Details and Icons swap. */
export const SWAP_TIMING = { duration: 360, easing: 'cubic-bezier(.2,.8,.2,1)' };

/** The timing of the slide when tiles or groups change places (a remove, a drag, a key move, a group folding): translate only. */
export const MOVE_TIMING = { duration: 260, easing: 'cubic-bezier(.2,.8,.2,1)' };

/** A tile that is new after a change of places pops in. */
export const POP_IN = {
	frames: [
		{ opacity: 0, transform: 'scale(.84) translateY(8px)' },
		{ opacity: 1, transform: 'none' },
	] as Keyframe[],
	timing: { duration: 300, easing: 'cubic-bezier(.2,.8,.2,1)' },
};

/** How long after a glide ends its fading copies are taken away at the latest, in ms. */
export const GHOST_SPARE_MS = 60;

/** An element's box, in px. */
export interface Box {
	left: number;
	top: number;
	width: number;
	height: number;
}

/**
 * How a marked piece glides. 'box': it moves and scales from its top left
 * (an icon, the greeting). 'mid': its middle moves and it keeps its size
 * (words). 'lt': its top left moves and it keeps its size (a group, a
 * heading, a whole tile when only places change).
 */
export type FlipKind = 'box' | 'mid' | 'lt';

/** What the Desktop's look depends on. */
export interface FlipState {
	composed: boolean;
	style: TileStyle;
	planOpen: boolean;
	/** The plan box's minimise choice this session (absent: none). Only a press records one, so the box glides open or shut only when this changed with it: a change the window's width made is drawn at once. */
	planPref?: boolean;
	/** Counts changes of place (absent: none); a new count slides what moved, translate only. */
	moves?: number;
	/** The tiles in their groups, in order (absent: not tracked); a change slides what moved, translate only. */
	order?: string;
}

/** Which glide a change between two states runs. */
export type FlipMode = 'main' | 'plan' | 'swap' | 'move';

/**
 * The glide a change between two states runs, or null when nothing glides.
 * Day 1 starting or ending wins over everything else; then a tile style
 * swap; then the plan box, when the person opened or minimised it; then a
 * change of places.
 *
 * @param prev - The state before.
 * @param next - The state now.
 * @returns The glide, or null.
 */
export function flipMode(prev: FlipState, next: FlipState): FlipMode | null {
	if (prev.composed !== next.composed) return 'main';
	if (prev.style !== next.style) return 'swap';
	if (prev.planOpen !== next.planOpen && prev.planPref !== next.planPref) return 'plan';
	if ((prev.moves ?? 0) !== (next.moves ?? 0) || (prev.order ?? '') !== (next.order ?? '')) return 'move';
	return null;
}

/**
 * The timing of a glide.
 *
 * @param mode - The glide.
 * @returns Its duration and curve.
 */
export function timingOf(mode: FlipMode): { duration: number; easing: string } {
	return mode === 'plan' ? PLAN_TIMING : mode === 'swap' ? SWAP_TIMING : mode === 'move' ? MOVE_TIMING : FLIP_TIMING;
}

/**
 * A box relative to the root's, so a page scroll between the two measures changes nothing.
 *
 * @param r - The element's box in the window.
 * @param root - The root's box in the window.
 * @returns The element's box from the root's top left.
 */
export function relBox(r: Box, root: Box): Box {
	return { left: r.left - root.left, top: r.top - root.top, width: r.width, height: r.height };
}

/**
 * The transform that puts an element back where it was.
 *
 * @param first - Its box before.
 * @param last - Its box now.
 * @param kind - 'box': from the top left, scaled by the width (origin 0 0); 'mid': centre to centre; 'lt': top left to top left. Only 'box' scales.
 * @returns The offset and the scale.
 */
export function flipDelta(first: Box, last: Box, kind: FlipKind): { dx: number; dy: number; s: number } {
	if (kind === 'mid') {
		return {
			dx: first.left + first.width / 2 - (last.left + last.width / 2),
			dy: first.top + first.height / 2 - (last.top + last.height / 2),
			s: 1,
		};
	}
	if (kind === 'lt') return { dx: first.left - last.left, dy: first.top - last.top, s: 1 };
	return { dx: first.left - last.left, dy: first.top - last.top, s: last.width > 0 ? first.width / last.width : 1 };
}

/**
 * Whether a transform is too small to see.
 *
 * @param d - The offset and the scale.
 * @returns True under half a pixel and half a percent.
 */
export function isStill(d: { dx: number; dy: number; s: number }): boolean {
	return Math.abs(d.dx) < 0.5 && Math.abs(d.dy) < 0.5 && Math.abs(d.s - 1) < 0.005;
}

/**
 * Where a piece would have been had it ridden with another one: the other
 * piece's move (from `aLast` back to `a`) applied to `r`, its offset from the
 * other piece scaled by `s`. A piece that arrives rides with the piece before
 * it (scaled by the tile scale); a piece that leaves rides the other way.
 *
 * @param a - The other piece's box at the start of the ride.
 * @param aLast - The other piece's box at its end.
 * @param r - The riding piece's box at its end.
 * @param s - The scale of the ride.
 * @returns The riding piece's box at the start.
 */
export function ride(a: Box, aLast: Box, r: Box, s: number): Box {
	return { left: a.left + (r.left - aLast.left) * s, top: a.top + (r.top - aLast.top) * s, width: r.width * s, height: r.height * s };
}

/**
 * The transform text, as every glide writes it.
 *
 * @param dx - Offset in px.
 * @param dy - Offset in px.
 * @param s - Scale (1 writes none).
 * @returns The transform.
 */
export function tf(dx: number, dy: number, s = 1): string {
	return `translate(${+dx.toFixed(2)}px, ${+dy.toFixed(2)}px)` + (s !== 1 ? ` scale(${+s.toFixed(4)})` : '');
}

/**
 * The Desktop's easing curve, cubic-bezier(.2,.8,.2,1), as a function of time.
 *
 * @param x - Time, 0 to 1.
 * @returns Progress, 0 to 1.
 */
export function kEase(x: number): number {
	if (x <= 0) return 0;
	if (x >= 1) return 1;
	const bz = (t: number, a: number, b: number): number => 3 * a * t * (1 - t) * (1 - t) + 3 * b * t * t * (1 - t) + t * t * t;
	let lo = 0;
	let hi = 1;
	let t = x;
	for (let i = 0; i < 24; i++) {
		t = (lo + hi) / 2;
		if (bz(t, 0.2, 0.2) < x) lo = t;
		else hi = t;
	}
	return bz(t, 0.8, 1);
}

/**
 * A bent path for the Details and Icons swap: the lead axis eases over the
 * first 75% of the move, the other one follows from 10%, the scale eases
 * over the whole move, so neighbours never pass over each other.
 *
 * @param dx - Start offset in px.
 * @param dy - Start offset in px.
 * @param s - Start scale.
 * @param lead - The axis that goes first: 'x' into Icons, 'y' into Details.
 * @param origin - The transform origin.
 * @returns 25 keyframes, to run on linear time.
 */
export function swapPath(dx: number, dy: number, s: number, lead: 'x' | 'y', origin: string): Keyframe[] {
	const soft = (x: number): number => (x <= 0 ? 0 : x >= 1 ? 1 : x * x * (3 - 2 * x));
	const frames: Keyframe[] = [];
	for (let i = 0; i <= 24; i++) {
		const u = i / 24;
		const a = kEase(u / 0.75);
		const b = soft((u - 0.1) / 0.9);
		const e = kEase(u);
		const ex = lead === 'x' ? a : b;
		const ey = lead === 'x' ? b : a;
		frames.push({ offset: u, transform: tf(dx * (1 - ex), dy * (1 - ey), 1 + (s - 1) * (1 - e)), transformOrigin: origin });
	}
	return frames;
}

/** One measured piece. */
export interface Piece {
	box: Box;
	kind: FlipKind;
	/** The key of the group box the piece sits in, if any. */
	group?: string;
	/** For a name: where its words sit, and their size (the swap carries the words, not the box). */
	text?: Box;
	fs?: number;
}

/** One animation to run on the piece now under a key. */
export interface FlipStep {
	key: string;
	frames: Keyframe[];
	timing: { duration: number; easing: string };
}

/** One piece that left: its copy fades from where it was, riding toward the new layout. */
export interface FlipGhost {
	key: string;
	/** The copy's transform at the end. */
	to: string;
	/** When it is gone, as a share of the glide. */
	fadeBy: number;
}

/** Pieces that ride and arrive in a chain: the greeting and each tile's icon and words. */
const CHAIN = /^(greeting$|icon:|name:|desc:|status:)/;
const isHead = (key: string): boolean => key.startsWith('head:');
const isGroup = (key: string): boolean => key.startsWith('group:');
/** A whole tile is keyed only for a change of places; the main glide moves its pieces. */
const isTile = (key: string): boolean => key.startsWith('tile:');

/**
 * Plans one glide from the pieces before to the pieces now (pure): what each
 * piece now on screen does, and which pieces that left fade as copies.
 *
 * @param first - The pieces before, in page order.
 * @param last - The pieces now, in page order.
 * @param mode - 'main', 'plan' or 'swap' (a change of places is not planned here).
 * @param lead - For a swap: the axis that goes first.
 * @returns The steps and the copies.
 */
export function planMorph(first: ReadonlyMap<string, Piece>, last: ReadonlyMap<string, Piece>, mode: Exclude<FlipMode, 'move'>, lead: 'x' | 'y' = 'x'): { steps: FlipStep[]; ghosts: FlipGhost[] } {
	const swap = mode === 'swap';
	const o = timingOf(mode);
	const linear = { duration: o.duration, easing: 'linear' };
	const steps: FlipStep[] = [];
	const ghosts: FlipGhost[] = [];
	const step = (key: string, frames: Keyframe[], timing = o): void => {
		steps.push({ key, frames, timing });
	};

	// A name keeps its words on one count of lines, or the swap fades it instead of carrying it
	const sameLines = (f: Piece, l: Piece): boolean => !f.text || !l.text || !f.fs || !l.fs || Math.round(f.text.height / f.fs / 1.2) === Math.round(l.text.height / l.fs / 1.2);
	const swapWord = (key: string): boolean => {
		if (!swap) return false;
		if (key.startsWith('desc:') || key.startsWith('status:')) return true;
		const f = first.get(key);
		const l = last.get(key);
		return key.startsWith('name:') && !!f && !!l && !sameLines(f, l);
	};

	// The tile scale of this change (a Day 1 icon into a Day 30 one)
	let S = 1;
	for (const [key, l] of last) {
		const f = first.get(key);
		if (f && key.startsWith('icon:') && l.box.width > 0) {
			S = f.box.width / l.box.width;
			break;
		}
	}

	// What arrives rides with the piece before it; a heading rides on the tile after it, unscaled
	const virt = new Map<string, Box>();
	const keys = Array.from(last.keys());
	let prev: string | null = null;
	for (const key of keys) {
		if (!CHAIN.test(key)) continue;
		if (!first.has(key) && prev) {
			const a = virt.get(prev) ?? first.get(prev)?.box;
			const aLast = last.get(prev)?.box;
			if (a && aLast) virt.set(key, ride(a, aLast, (last.get(key) as Piece).box, S));
		}
		prev = key;
	}
	keys.forEach((key, i) => {
		if (!isHead(key) || first.has(key)) return;
		const next = keys.slice(i + 1).find((k) => CHAIN.test(k));
		const a = next ? (virt.get(next) ?? first.get(next)?.box) : undefined;
		const aLast = next ? last.get(next)?.box : undefined;
		if (a && aLast) virt.set(key, ride(a, aLast, (last.get(key) as Piece).box, 1));
	});

	// Group boxes slide as one piece (not in a swap: there every icon takes its own path)
	const shift = new Map<string, { dx: number; dy: number }>();
	if (!swap) {
		for (const [key, l] of last) {
			const f = first.get(key);
			if (!isGroup(key) || !f) continue;
			const d = flipDelta(f.box, l.box, 'lt');
			if (isStill(d)) continue;
			shift.set(key, d);
			step(key, [{ transform: tf(d.dx, d.dy) }, { transform: 'none' }]);
		}
	}

	// A tile that lands in another row (the plan box): it does not cross the others; it comes back in its new place
	const rowMoved = (key: string): boolean => {
		const id = key.slice(key.indexOf(':') + 1);
		const f = first.get(`icon:${id}`);
		const l = last.get(`icon:${id}`);
		if (!f || !l || !CHAIN.test(key) || key === 'greeting') return false;
		const g = l.group ? shift.get(l.group) : undefined;
		return Math.abs(f.box.top - l.box.top - (g ? g.dy : 0)) > l.box.height / 2;
	};

	for (const [key, l] of last) {
		if (isGroup(key) || isTile(key)) continue;
		const f0 = first.get(key);
		if (swap) {
			if (swapWord(key)) {
				step(key, [{ opacity: 0 }, { opacity: 0, offset: 0.7 }, { opacity: 1 }], linear);
				continue;
			}
			if (f0 && (key.startsWith('icon:') || isHead(key))) {
				const d = flipDelta(f0.box, l.box, l.kind);
				step(key, swapPath(d.dx, d.dy, d.s, lead, '0 0'), linear);
				continue;
			}
			if (f0 && key.startsWith('name:') && f0.text && l.text) {
				// The words go from line start to line start, their size growing or shrinking, and dip under their icon
				const s = f0.fs && l.fs ? f0.fs / l.fs : 1;
				const origin = `${+(l.text.left - l.box.left).toFixed(2)}px ${+(l.text.top - l.box.top).toFixed(2)}px`;
				step(key, swapPath(f0.text.left - l.text.left, f0.text.top - l.text.top, s, lead, origin), linear);
				step(key, [{ opacity: 1 }, { opacity: 0, offset: 0.2 }, { opacity: 0, offset: 0.7 }, { opacity: 1 }], linear);
				continue;
			}
		}
		if (mode === 'plan' && f0 && rowMoved(key)) {
			step(key, [{ opacity: 0 }, { opacity: 0, offset: 0.4 }, { opacity: 1 }], linear);
			continue;
		}
		const f = f0?.box ?? virt.get(key);
		const origin = l.kind === 'box' ? '0 0' : '50% 50%';
		if (!f) {
			// Nothing to ride with: settle in; a heading or an empty group's words wait until the tiles have moved out of the way
			if (isHead(key) || key.startsWith('empty:'))
				step(key, [
					{ opacity: 0, transform: 'translateY(4px)' },
					{ opacity: 0, transform: 'translateY(4px)', offset: 0.4 },
					{ opacity: 1, transform: 'none' },
				]);
			else
				step(key, [
					{ opacity: 0, transform: 'translateY(4px)' },
					{ opacity: 1, transform: 'none' },
				]);
			continue;
		}
		const d = flipDelta(f, l.box, l.kind);
		const g = l.group ? shift.get(l.group) : undefined;
		if (g) {
			d.dx -= g.dx;
			d.dy -= g.dy;
		}
		const still = isStill(d);
		if (f0) {
			if (still) continue;
			const from = { transform: tf(d.dx, d.dy, d.s), transformOrigin: origin };
			const to = { transform: 'none', transformOrigin: origin };
			step(key, [from, to]);
			// A description whose wrap width changes dips out on plain time, so its new lines never cross a neighbour
			if (key.startsWith('desc:') && Math.abs(f.width - l.box.width) > 1) step(key, [{ opacity: 1 }, { opacity: 0, offset: 0.15 }, { opacity: 0, offset: 0.8 }, { opacity: 1 }], linear);
		} else if (still) {
			step(key, [
				{ opacity: 0, transform: l.kind === 'box' ? 'scale(.84)' : 'translateY(4px)', transformOrigin: '50% 50%' },
				{ opacity: 1, transform: 'none', transformOrigin: '50% 50%' },
			]);
		} else if (swap) {
			step(key, [
				{ opacity: 0, transform: tf(d.dx, d.dy, d.s), transformOrigin: origin },
				{ opacity: 0, offset: 0.5 },
				{ opacity: 1, transform: 'none', transformOrigin: origin },
			]);
		} else {
			step(key, [
				{ opacity: 0, transform: tf(d.dx, d.dy, d.s), transformOrigin: origin },
				{ opacity: 1, offset: 0.55 },
				{ opacity: 1, transform: 'none', transformOrigin: origin },
			]);
		}
	}

	// What leaves rides with the piece before it toward the new layout, as a copy that fades
	const gone = new Map<string, Box>();
	let pk: string | null = null;
	for (const [key, f] of first) {
		if (isGroup(key) || isTile(key)) continue;
		if (!last.has(key) || swapWord(key)) {
			const a = pk ? (last.get(pk)?.box ?? gone.get(pk)) : undefined;
			const aFirst = pk ? first.get(pk)?.box : undefined;
			let to = 'translateY(-4px)';
			if (a && aFirst && CHAIN.test(key) && S > 0) {
				const t = ride(a, aFirst, f.box, 1 / S);
				gone.set(key, t);
				to = tf(t.left - f.box.left, t.top - f.box.top, f.box.width > 0 ? t.width / f.box.width : 1);
			}
			ghosts.push({ key, to, fadeBy: swap ? 0.35 : 0.6 });
		}
		if (CHAIN.test(key)) pk = key;
	}
	return { steps, ghosts };
}
