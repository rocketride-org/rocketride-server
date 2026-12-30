// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The parts of the guide that need no DOM: which stop comes next, where the
 * ring, the card and the mascot go, the arc the mascot travels, and what a key
 * press or an open stop may do while someone is typing.
 */

import type { GuideStop } from './types';

// =============================================================================
// STOPS
// =============================================================================

/** True when the stop's `when` lets it show (no `when` means always). A throwing `when` hides the stop. */
function stopWanted(stop: GuideStop): boolean {
	if (!stop.when) return true;
	try {
		return stop.when() !== false;
	} catch {
		return false;
	}
}

/** Indexes of the stops whose `when` lets them show, in order. */
export function wantedStops(stops: readonly GuideStop[]): number[] {
	const out: number[] = [];
	stops.forEach((s, i) => {
		if (stopWanted(s)) out.push(i);
	});
	return out;
}

/**
 * The next stop to show from `from` in direction `dir`: the nearest one that is
 * wanted and whose target is on the page. -1 when there is none that way (going
 * forward that ends the tour; going back the guide stays where it is).
 * `from` -1 with dir 1 finds the first stop.
 */
export function nextStop(stops: readonly GuideStop[], from: number, dir: 1 | -1, present: (stop: GuideStop) => boolean): number {
	for (let i = from + dir; i >= 0 && i < stops.length; i += dir) {
		if (stopWanted(stops[i]) && present(stops[i])) return i;
	}
	return -1;
}

/** Where stop `index` sits among the stops that are wanted now: its position for the dots and their count. */
export function progressOf(stops: readonly GuideStop[], index: number): { at: number; total: number } {
	const wanted = wantedStops(stops);
	const at = wanted.indexOf(index);
	// A stop on view whose `when` has since turned false still counts as itself.
	if (at < 0) {
		const before = wanted.filter((i) => i < index).length;
		return { at: before, total: wanted.length + 1 };
	}
	return { at, total: wanted.length };
}

// =============================================================================
// KEYS AND FOCUS
// =============================================================================

/** What we need to know about the element that has focus. */
export interface FocusInfo {
	/** Focus is inside the guide's card. */
	inCard: boolean;
	/** Focus is in something a person types into (text input, textarea, select, contenteditable). */
	inTextField: boolean;
}

/** Input types that take typed text; the rest (checkbox, button, range...) do not. */
const TEXT_INPUT_TYPES = new Set(['', 'text', 'search', 'email', 'url', 'tel', 'password', 'number', 'date', 'datetime-local', 'month', 'time', 'week']);

/** True when a person can type into this element. Takes the few fields it reads, so it runs without a DOM. */
export function isTextField(el: { tagName?: string; type?: string | null; isContentEditable?: boolean; getAttribute?: (name: string) => string | null } | null | undefined): boolean {
	if (!el || !el.tagName) return false;
	const tag = el.tagName.toUpperCase();
	if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
	if (tag === 'INPUT') return TEXT_INPUT_TYPES.has((el.type ?? '').toLowerCase());
	if (el.isContentEditable) return true;
	const role = el.getAttribute?.('role');
	return role === 'textbox' || role === 'combobox' || role === 'searchbox';
}

/**
 * What a key does. Escape skips from anywhere except a text field (there it
 * belongs to the field); the arrows move only when focus is on the card. Space
 * and Enter are never handled here: they reach a button only when that button
 * has focus, so typing them in a field cannot press Next.
 */
export function keyAction(key: string, focus: FocusInfo): 'skip' | 'next' | 'back' | null {
	if (focus.inCard) {
		if (key === 'Escape') return 'skip';
		if (key === 'ArrowRight') return 'next';
		if (key === 'ArrowLeft') return 'back';
		return null;
	}
	if (key === 'Escape' && !focus.inTextField) return 'skip';
	return null;
}

/** Whether a stop coming on view may move focus to its card: never out of a text field. */
export function mayTakeFocus(focus: FocusInfo): boolean {
	return !focus.inTextField;
}

// =============================================================================
// PLACEMENT
// =============================================================================

export interface Rect {
	left: number;
	top: number;
	width: number;
	height: number;
}
export interface Size {
	width: number;
	height: number;
}
export interface Point {
	x: number;
	y: number;
}
export type CardSide = 'top' | 'bottom' | 'left' | 'right';

/** Where everything goes for one stop, in viewport px. */
export interface Placement {
	/** The outline drawn round the target. */
	ring: Rect;
	/** The card's box; `height` is its most, past which it scrolls inside. */
	card: { left: number; top: number; width: number; maxHeight: number };
	/** Which side of the target the card sits on. */
	side: CardSide;
	/** The tail's offset along the card edge that faces the target, in px from that edge's start. */
	tail: number;
	/** The centre of the mascot. */
	mascot: Point;
}

/** Air between the target and its outline. */
const RING_PAD = 5;
/** Air between the outline and the card. */
const CARD_GAP = 16;
/** The card never comes closer than this to the viewport edge. */
export const EDGE = 10;
/** The card's widest. */
export const CARD_WIDTH = 272;

const clamp = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(Math.max(lo, hi), v));

/** Whether two boxes overlap. */
function overlaps(a: Rect, b: Rect): boolean {
	return a.left < b.left + b.width && b.left < a.left + a.width && a.top < b.top + b.height && b.top < a.top + a.height;
}

/** Which spot was picked for the card and for the mascot, so a re-place can keep them. */
export interface PlaceChoice {
	/** The card's side and how it lines up along it, e.g. 'bottom-start'. */
	card: string;
	/** The mascot's perch, as an index into the perches. */
	perch: number;
}

/** What a placement may also be told. */
export interface PlaceOptions {
	/**
	 * How much of the page a box would cover (0 for nothing that matters). With it, the card and the
	 * mascot go where they cover least; without it, to the first spot that fits.
	 */
	cost?: (box: Rect, what: 'card' | 'mascot') => number;
	/** Keep this earlier choice while it still fits, so nothing hops about on a re-place. */
	lock?: PlaceChoice | null;
	/** The card never stands further out than right beside the target. */
	near?: boolean;
}

const ALIGNS = ['start', 'end', 'centre'] as const;
/** How much further out the card may stand when the spots right beside the target cover things. */
const STEPS = [0, 70, 140, 210, 280];

/**
 * Places the outline, the card and the mascot for a target.
 *
 * The card is always its full width (less only when the viewport is narrower)
 * and goes on a side where it fits without covering the target: the asked side
 * when that fits, otherwise below, above, right, left. Along that side it lines
 * up with the target's start, end or middle. Given a `cost`, the fitting spot
 * that covers least wins, standing a little further out when that clears things. When no side fits, it goes on the side with the most
 * room and is shifted inside the viewport, never squeezed. The mascot perches
 * on the target's top edge near a corner, or beside it, or on its lower edge:
 * the first spot in view and clear of the card, or with a `cost` the one that
 * covers least; off a corner of the target comes last. Every result is inside the viewport.
 */
export function placeStop(target: Rect, cardSize: Size, viewport: Size, prefer: 'auto' | CardSide = 'auto', mascotSize = 48, options: PlaceOptions = {}): Placement & { choice: PlaceChoice } {
	const { cost, lock, near } = options;
	const ring: Rect = { left: target.left - RING_PAD, top: target.top - RING_PAD, width: target.width + RING_PAD * 2, height: target.height + RING_PAD * 2 };
	const right = ring.left + ring.width;
	const bottom = ring.top + ring.height;
	const width = Math.min(cardSize.width, viewport.width - EDGE * 2);
	const maxHeight = Math.max(120, viewport.height - EDGE * 2);
	const height = Math.min(cardSize.height, maxHeight);
	const half = mascotSize / 2;

	// How much room each side has for the card, and how much it needs there.
	const room: Record<CardSide, number> = {
		bottom: viewport.height - EDGE - bottom - CARD_GAP,
		top: ring.top - CARD_GAP - EDGE,
		right: viewport.width - EDGE - right - CARD_GAP,
		left: ring.left - CARD_GAP - EDGE,
	};
	const need = (s: CardSide): number => (s === 'top' || s === 'bottom' ? height : width);
	const fits = (s: CardSide): boolean => room[s] >= need(s);
	const order: CardSide[] = (['bottom', 'top', 'right', 'left'] as CardSide[]).filter((s) => s !== prefer);
	if (prefer !== 'auto') order.unshift(prefer);

	/** The card's corner on a side, lined up along it and shifted inside the viewport. */
	const cardAt = (s: CardSide, align: (typeof ALIGNS)[number], out = 0): Point => {
		const gap = CARD_GAP + out;
		let x: number;
		let y: number;
		if (s === 'bottom' || s === 'top') {
			x = align === 'start' ? ring.left : align === 'end' ? right - width : ring.left + ring.width / 2 - width / 2;
			y = s === 'bottom' ? bottom + gap : ring.top - gap - height;
		} else {
			x = s === 'right' ? right + gap : ring.left - gap - width;
			y = align === 'start' ? ring.top : align === 'end' ? bottom - height : ring.top + ring.height / 2 - height / 2;
		}
		return { x: clamp(x, EDGE, viewport.width - EDGE - width), y: clamp(y, EDGE, viewport.height - EDGE - height) };
	};

	// Every spot where the card fits beside the target. The asked side, when it fits, is the only one looked at.
	const sides = prefer !== 'auto' && fits(prefer) ? [prefer] : order.filter(fits);
	const spots: Array<{ key: string; side: CardSide; at: Point; rank: number }> = [];
	// A kept spot may stand further out, so that step is looked at again even with no cost to weigh.
	const keptStep = lock ? Number(lock.card.split('-')[2]) || 0 : 0;
	sides.forEach((s, si) => {
		// Further out is looked at only when there is a cost to weigh it by. Level with the target reads
		// better from afar than above or below it, so sideways costs a little less.
		STEPS.forEach((out, oi) => {
			if ((oi > 0 && (near || (!cost && oi !== keptStep))) || room[s] < need(s) + out) return;
			ALIGNS.forEach((align, ai) => {
				const at = cardAt(s, align, out);
				if (!spots.some((o) => o.side === s && o.at.x === at.x && o.at.y === at.y)) spots.push({ key: `${s}-${align}-${oi}`, side: s, at, rank: si * 0.5 + ai * 0.1 + oi * (s === 'left' || s === 'right' ? 0.6 : 0.9) });
			});
		});
	});
	if (spots.length === 0) {
		// Nowhere fits: the side with the most room to spare, shifted along the edge to stay on screen.
		const roomiest = order.reduce((best, s) => (room[s] - need(s) > room[best] - need(best) ? s : best), order[0]);
		spots.push({ key: `${roomiest}-start-0`, side: roomiest, at: cardAt(roomiest, 'start'), rank: 0 });
	}
	const cardBox = (at: Point): Rect => ({ left: at.x, top: at.y, width, height });
	let spot = lock ? spots.find((o) => o.key === lock.card) : undefined;
	if (!spot) {
		spot = spots[0];
		if (cost && spots.length > 1) {
			let least = Infinity;
			for (const o of spots) {
				const c = cost(cardBox(o.at), 'card') + o.rank;
				if (c < least) {
					least = c;
					spot = o;
				}
			}
		}
	}
	const side = spot.side;
	const left = spot.at.x;
	const top = spot.at.y;

	// The tail points at the middle of the target, kept off the card's corners.
	const tail = side === 'bottom' || side === 'top' ? clamp(ring.left + ring.width / 2 - left, 22, width - 22) : clamp(ring.top + ring.height / 2 - top, 22, height - 22);

	// The mascot: a corner of the top edge, else beside, else the lower edge; never under the card.
	const card = cardBox(spot.at);
	const box = (p: Point): Rect => ({ left: p.x - half, top: p.y - half, width: mascotSize, height: mascotSize });
	const inView = (p: Point): boolean => p.x - half >= 2 && p.x + half <= viewport.width - 2 && p.y - half >= 2 && p.y + half <= viewport.height - 2;
	const inset = Math.min(14, ring.width / 2);
	const cornerR = clamp(right - inset, half + 2, viewport.width - half - 2);
	const cornerL = clamp(ring.left + inset, half + 2, viewport.width - half - 2);
	const midY = ring.top + ring.height / 2;
	const perches: Point[] = [
		{ x: cornerR, y: ring.top - half * 0.3 },
		{ x: cornerL, y: ring.top - half * 0.3 },
		{ x: ring.left - half - 4, y: midY },
		{ x: right + half + 4, y: midY },
		{ x: cornerR, y: bottom + half * 0.3 },
		{ x: cornerL, y: bottom + half * 0.3 },
		// Off a corner, touching nothing: for a small target packed in among other controls.
		{ x: ring.left - half - 4, y: bottom + half + 4 },
		{ x: right + half + 4, y: bottom + half + 4 },
		{ x: ring.left - half - 4, y: ring.top - half - 4 },
		{ x: right + half + 4, y: ring.top - half - 4 },
	];
	// A small target (a button) is hidden by a mascot on its edge, so there it sits beside first.
	const small = ring.width < 90 || ring.height < 56;
	const tryOrder = small ? [2, 3, 0, 1, 4, 5, 6, 7, 8, 9] : [0, 1, 3, 2, 4, 5, 6, 7, 8, 9];
	const usable = (i: number): boolean => inView(perches[i]) && !overlaps(box(perches[i]), card);
	let perch = lock && usable(lock.perch) ? lock.perch : -1;
	if (perch < 0) {
		const open = tryOrder.filter(usable);
		perch = open.length > 0 ? open[0] : -1;
		if (cost && open.length > 1) {
			let least = Infinity;
			open.forEach((i, rank) => {
				// The drawing fills the middle of its box, so that is what is weighed.
				const b = box(perches[i]);
				const body: Rect = { left: b.left + mascotSize * 0.12, top: b.top + mascotSize * 0.2, width: mascotSize * 0.76, height: mascotSize * 0.6 };
				const c = cost(body, 'mascot') + rank * 0.25;
				if (c < least) {
					least = c;
					perch = i;
				}
			});
		}
	}
	const at = perches[perch < 0 ? tryOrder[0] : perch];
	const mascot = perch < 0 ? { x: clamp(at.x, half + 2, viewport.width - half - 2), y: clamp(at.y, half + 2, viewport.height - half - 2) } : at;

	return { ring, card: { left, top, width, maxHeight }, side, tail, mascot, choice: { card: spot.key, perch: perch < 0 ? tryOrder[0] : perch } };
}

// =============================================================================
// MOTION
// =============================================================================

/** Points along the short arc the mascot travels from one perch to the next (a quadratic curve lifted in the middle). */
export function arcPoints(from: Point, to: Point, steps = 14): Array<Point & { k: number }> {
	const dist = Math.hypot(to.x - from.x, to.y - from.y);
	const lift = Math.min(44, dist * 0.2);
	const mx = (from.x + to.x) / 2;
	const my = (from.y + to.y) / 2 - lift;
	const out: Array<Point & { k: number }> = [];
	for (let i = 0; i <= steps; i++) {
		const k = i / steps;
		const a = (1 - k) * (1 - k);
		const b = 2 * (1 - k) * k;
		const c = k * k;
		out.push({ x: a * from.x + b * mx + c * to.x, y: a * from.y + b * my + c * to.y, k });
	}
	return out;
}

/** How far the eyes shift (in the mascot's own 24-unit drawing) to look from `from` toward `at`. */
export function gazeOffset(from: Point | null, at: Point | null | undefined): Point {
	if (!from || !at) return { x: 0, y: 0 };
	const dx = at.x - from.x;
	const dy = at.y - from.y;
	const n = Math.hypot(dx, dy);
	if (n < 1) return { x: 0, y: 0 };
	return { x: (dx / n) * 0.7, y: (dy / n) * 0.6 };
}
