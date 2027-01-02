// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// STARTER LANDING: the mascot between the name window and the tour's first stop
// =============================================================================
//
// One character carries a new person from "What should we call you?" to the
// tour. When the name window closes it tells the Desktop where its mascot
// stood; this one starts on that spot, goes to the place kept for the first
// starter app, and sets each starter tile down as it arrives. When nothing
// more is awaited it goes to where the tour's first stop puts its own mascot,
// and the tour opens under it.
//
// The places are kept first (StarterSlot), so no tile moves when another
// arrives: a slot has the size of the tile that will take it. A tile moves on
// transform only, and waits unseen until the mascot is free to carry it.
//
// Nothing here dims the page or takes a press. Reduced motion: nothing
// travels; the tiles appear and the tour opens at once.

import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { GuideMascot, type GuideMood, type GuideStop } from '../guide';
import { CARD_WIDTH, arcPoints, placeStop, type Point } from '../guide/guideLogic';
import { prefersReducedMotion } from './useStaggerReveal';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Marks the place kept for a starter app that is on its way (its value is the app id). */
const SLOT_ATTR ='data-rr-desktop-slot';

/** The mascot's size while it carries, in px. */
const CARRY_PX = 64;
/** The size of the tour's own mascot (MascotGuide), which this one hands over to. */
const GUIDE_PX = 46;
/** A tour card's height, near enough to place its mascot before the card is drawn. */
const CARD_GUESS = 170;
/** How high a tile is held over its place before it is set down, in px. */
const LIFT = 8;
/** The mascot's travel, and how long it is glad after a tile is down. */
const GO_MS = 340;
const GLAD_MS = 420;
/** Setting a tile down in its place: the one way a starter tile arrives, whenever it comes. */
const SET_DOWN_MS = 340;
/** How long it waits at a slot before it looks at it. */
const LOOK_MS = 1000;
/** The mascot is gone this long after the tour opens, so the tour's own has faded in under it. */
const OUT_MS = 380;
/** The landing never keeps the tour away longer than this. */
const MAX_MS = 13000;

const EASE = 'cubic-bezier(.3,0,.1,1)';
const STYLE_ID = 'rr-dk-landing';
const CSS = [
	'.rr-dk-landing{position:fixed;left:0;top:0;z-index:2001;pointer-events:none;line-height:0;opacity:1;transition:opacity .22s ease;will-change:transform}',
	'.rr-dk-landing.is-out{opacity:0}',
	// A kept place: the tile's own box, unseen, under a dashed outline
	`[${SLOT_ATTR}]{position:relative;min-width:0}`,
	`[${SLOT_ATTR}]>.rr-dk-slot-line{position:absolute;top:0;right:0;bottom:0;left:0;display:-webkit-box;display:-webkit-flex;display:flex;-webkit-box-align:center;-webkit-align-items:center;align-items:center;-webkit-box-pack:center;-webkit-justify-content:center;justify-content:center;padding:0 12px;border:1.5px dashed var(--rr-border-hover);border-radius:16px;box-sizing:border-box;font-size:13px;font-weight:600;line-height:1.3;text-align:center;color:var(--rr-text-secondary);-webkit-animation:rr-dk-fade .25s ease-out both;animation:rr-dk-fade .25s ease-out both}`,
	// The outline of a place whose tile has just arrived, fading under it (on the page's body, where the place was)
	'.rr-dk-slot-ghost{position:fixed;z-index:1;pointer-events:none;display:-webkit-box;display:-webkit-flex;display:flex;-webkit-box-align:center;-webkit-align-items:center;align-items:center;-webkit-box-pack:center;-webkit-justify-content:center;justify-content:center;padding:0 12px;border:1.5px dashed var(--rr-border-hover);border-radius:16px;box-sizing:border-box;font-size:13px;font-weight:600;line-height:1.3;text-align:center;color:var(--rr-text-secondary)}',
	'@media (prefers-reduced-motion:reduce){.rr-dk-landing{transition:none}[data-rr-desktop-slot]>.rr-dk-slot-line{-webkit-animation:none;animation:none}}',
].join('');

/** Inject the stylesheet once per document. */
function injectLandingStyles(): void {
	if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The tile of an app that is on the Desktop (never the unseen one inside a kept place).
 *
 * @param appId - The app.
 * @returns Its tile, or null.
 */
function landedTile(appId: string): HTMLElement | null {
	if (typeof document === 'undefined') return null;
	const all = document.querySelectorAll<HTMLElement>(`[data-rr-desktop-tile="${appId.replace(/["\\]/g, '\\$&')}"]`);
	for (let i = 0; i < all.length; i++) if (!all[i].closest(`[${SLOT_ATTR}]`)) return all[i];
	return null;
}

/**
 * Where the tour will put its mascot on its first stop that is on the page.
 *
 * @param stops - The tour's stops.
 * @returns The mascot's centre in the window, or null when no stop is there.
 */
export function firstPerch(stops: readonly GuideStop[]): Point | null {
	if (typeof document === 'undefined') return null;
	for (const stop of stops) {
		let el: Element | null = null;
		try {
			el = typeof stop.target === 'string' ? document.querySelector(stop.target) : stop.target();
		} catch {
			el = null;
		}
		if (!el) continue;
		const r = el.getBoundingClientRect();
		if (r.width <= 0 || r.height <= 0) continue;
		const view = { width: document.documentElement.clientWidth || window.innerWidth, height: window.innerHeight };
		return placeStop({ left: r.left, top: r.top, width: r.width, height: r.height }, { width: Math.min(CARD_WIDTH, view.width - 20), height: CARD_GUESS }, view, stop.side ?? 'auto', GUIDE_PX).mascot;
	}
	return null;
}

/**
 * Sets a starter tile down in the place that was kept for it: the tile comes
 * down a few pixels as it appears, and the place's outline fades under it.
 * It is the one way such a tile arrives, with the mascot beside it or not.
 * Nothing moves under reduced motion.
 *
 * @param appId - The app whose tile has just been drawn.
 * @returns What stops it early (for unmount), or undefined when nothing was started.
 */
export function setTileDown(appId: string): (() => void) | undefined {
	const tile = landedTile(appId);
	if (!tile || prefersReducedMotion() || typeof tile.animate !== 'function') return undefined;
	injectLandingStyles();
	const r = tile.getBoundingClientRect();
	const ghost = document.createElement('div');
	ghost.className = 'rr-dk-slot-ghost';
	ghost.setAttribute('aria-hidden', 'true');
	ghost.style.left = `${r.left}px`;
	ghost.style.top = `${r.top}px`;
	ghost.style.width = `${r.width}px`;
	ghost.style.height = `${r.height}px`;
	document.body.appendChild(ghost);
	const fade = ghost.animate([{ opacity: 1 }, { opacity: 0 }], { duration: SET_DOWN_MS * 0.7, easing: 'ease-out', fill: 'forwards' });
	const down = tile.animate(
		[
			{ opacity: 0, transform: `translateY(${-LIFT}px) scale(.97)` },
			{ opacity: 1, transform: 'none' },
		],
		{ duration: SET_DOWN_MS, easing: EASE },
	);
	const clear = (): void => {
		ghost.remove();
	};
	fade.finished.then(clear, clear);
	return () => {
		fade.cancel();
		down.cancel();
		ghost.remove();
	};
}

// =============================================================================
// SLOT
// =============================================================================

/**
 * The place kept for a starter app that is on its way: the tile it will be,
 * drawn unseen so the place has its size, under a dashed outline.
 *
 * @param props - The app id, the words in the outline (none before the add is sent) and the unseen tile.
 * @returns The place.
 */
export function StarterSlot({ appId, label, children }: { appId: string; label?: string; children: React.ReactNode }): React.ReactElement {
	injectLandingStyles();
	return (
		<div {...{ [SLOT_ATTR]: appId }} data-flip-key={`slot:${appId}`} data-flip-kind="lt">
			{children}
			<span className="rr-dk-slot-line" role={label ? 'status' : undefined}>
				{label}
			</span>
		</div>
	);
}

// =============================================================================
// LANDING
// =============================================================================

/** Props for {@link StarterLanding}. */
export interface IStarterLandingProps {
	/** Where the name window's mascot stood, in the window; null when it showed none. */
	from: { left: number; top: number; width: number; height: number } | null;
	/** The starter apps still on their way (their places are kept on the Desktop). */
	pending: readonly string[];
	/** The starter apps whose tiles have arrived (the Desktop sets each down as it draws it). */
	arrived: readonly string[];
	/** True once nothing more is awaited: the window has closed and every starter app has arrived, failed or run out of time. */
	ready: boolean;
	/** Where the tour's first stop will put its mascot. */
	perch: () => Point | null;
	/** The tiles are down and the mascot is at the tour's first stop: the tour may open. */
	onDone: () => void;
	/** The mascot has gone (the tour's own has taken its place). */
	onGone: () => void;
}

/**
 * The mascot's walk from the name window to the tour's first stop: it waits
 * by the place kept for a starter tile, is there when the tile is set down,
 * and goes on once nothing more is awaited.
 *
 * @param props - {@link IStarterLandingProps}.
 * @returns The mascot, in a portal on the page's body (nothing under reduced motion).
 */
export function StarterLanding({ from, pending, arrived, ready, perch, onDone, onGone }: IStarterLandingProps): React.ReactElement | null {
	injectLandingStyles();
	const still = useRef(prefersReducedMotion()).current;
	const elRef = useRef<HTMLDivElement>(null);
	const [mood, setMood] = useState<GuideMood>('idle');
	const [lookAt, setLookAt] = useState<Point | null>(null);
	const [out, setOut] = useState(false);

	const now = useRef({ pending, arrived, ready, perch, onDone, onGone });
	now.current = { pending, arrived, ready, perch, onDone, onGone };
	const at = useRef<{ p: Point; scale: number } | null>(null);
	const flights = useRef<Animation[]>([]);
	const timers = useRef<number[]>([]);
	const busy = useRef(false);
	const started = useRef(false);
	const finished = useRef(false);
	const alive = useRef(true);
	/** Tiles it has seen set down. */
	const carried = useRef(new Set<string>());

	const later = useCallback((fn: () => void, ms: number): void => {
		timers.current.push(window.setTimeout(fn, ms));
	}, []);

	/** Moves the mascot along a short arc; resolves when it is there. */
	const move = useCallback((to: Point, scale: number, ms: number): Promise<void> => {
		const el = elRef.current;
		const was = at.current;
		at.current = { p: to, scale };
		if (!el) return Promise.resolve();
		const tf = (p: Point, s: number): string => `translate(${(p.x - CARRY_PX / 2).toFixed(1)}px,${(p.y - CARRY_PX / 2).toFixed(1)}px) scale(${s.toFixed(3)})`;
		el.style.transform = tf(to, scale);
		if (!was || typeof el.animate !== 'function') return Promise.resolve();
		const flight = el.animate(
			arcPoints(was.p, to).map((q) => ({ transform: tf(q, was.scale + (scale - was.scale) * q.k) })),
			{ duration: ms, easing: EASE },
		);
		flights.current.push(flight);
		return flight.finished.then(
			() => undefined,
			() => undefined,
		);
	}, []);

	/** Stands by while one arrived tile is set down, then is glad of it. */
	const carry = useCallback(
		async (appId: string): Promise<void> => {
			carried.current.add(appId);
			const wait = (ms: number): Promise<void> => new Promise((done) => later(done, ms));
			setMood('carrying');
			setLookAt(null);
			await wait(SET_DOWN_MS);
			if (!alive.current) return;
			setMood('glad');
			await wait(GLAD_MS);
		},
		[later],
	);

	/** Does the next thing: the first walk, a tile to set down, a wait, or the way to the tour. */
	const step = useCallback(async (): Promise<void> => {
		if (busy.current || finished.current || !alive.current) return;
		const cur = now.current;
		const next = cur.arrived.find((id) => !carried.current.has(id));
		// True when something was done, so there may be more to do
		let again = true;
		busy.current = true;
		try {
			if (!started.current) {
				started.current = true;
				// To the first kept place, or the first tile being set down; with neither, straight on. It sits on
				// an edge of the place, right of the middle: clear of the tile's icon and words, and of its neighbours.
				const first = cur.pending[0] ?? next;
				const el = first ? (document.querySelector(`[${SLOT_ATTR}="${first.replace(/["\\]/g, '\\$&')}"]`) ?? landedTile(first)) : null;
				if (el) {
					const r = el.getBoundingClientRect();
					// On a phone the tiles are stacked, so the clear edge is the top one; on a wider window it is the bottom one
					const y = window.innerWidth <= 600 ? Math.max(r.top - 18, CARRY_PX / 2 + 4) : Math.min(r.bottom + 16, window.innerHeight - CARRY_PX / 2 - 4);
					await move({ x: Math.min(r.left + r.width * 0.72, window.innerWidth - CARRY_PX / 2 - 4), y }, 1, GO_MS);
				}
			} else if (next) {
				await carry(next);
			} else if (!cur.ready) {
				again = false;
			} else {
				finished.current = true;
				setMood('idle');
				setLookAt(null);
				// The tiles may still be gliding (a place given up re-centres the block): the perch is taken
				// once it has stopped moving, so the tour's mascot appears exactly under this one
				const wait = (ms: number): Promise<void> => new Promise((done) => later(done, ms));
				let to = cur.perch();
				for (let i = 0; i < 12 && alive.current; i++) {
					await wait(80);
					const then = now.current.perch();
					const same = !!to && !!then && Math.abs(to.x - then.x) < 1 && Math.abs(to.y - then.y) < 1;
					to = then;
					if (same || !to) break;
				}
				if (to) await move(to, GUIDE_PX / CARRY_PX, GO_MS);
				if (alive.current) {
					cur.onDone();
					later(() => setOut(true), 120);
					later(() => now.current.onGone(), OUT_MS);
				}
			}
		} finally {
			busy.current = false;
		}
		if (again && alive.current && !finished.current) void step();
	}, [carry, later, move]);

	// Where it starts: on the name window's mascot, at its size; with none, where it will first stand
	useLayoutEffect(() => {
		const el = elRef.current;
		if (!el || still) return;
		const start: Point = from ? { x: from.left + from.width / 2, y: from.top + from.height / 2 } : { x: window.innerWidth / 2, y: -CARRY_PX };
		const scale = from ? from.width / CARRY_PX : 1;
		at.current = { p: start, scale };
		el.style.transform = `translate(${(start.x - CARRY_PX / 2).toFixed(1)}px,${(start.y - CARRY_PX / 2).toFixed(1)}px) scale(${scale.toFixed(3)})`;
		// eslint-disable-next-line react-hooks/exhaustive-deps -- once, where the window left it
	}, []);

	const arrivedKey = arrived.join('\n');
	// Each change of what is awaited is a reason to look again
	const pendingKey = pending.join('\n');
	useEffect(() => {
		if (still) {
			if (ready && !finished.current) {
				finished.current = true;
				onDone();
				onGone();
			}
			return;
		}
		void step();
		// eslint-disable-next-line react-hooks/exhaustive-deps -- onDone and onGone are read when they are called
	}, [arrivedKey, pendingKey, ready, still, step]);

	// Waiting at a kept place: after a moment the mascot looks at it
	const waitingFor = pending[0] ?? '';
	useEffect(() => {
		if (still || !waitingFor) return undefined;
		const timer = window.setTimeout(() => {
			const slot = document.querySelector(`[${SLOT_ATTR}="${waitingFor.replace(/["\\]/g, '\\$&')}"]`);
			if (!slot || busy.current || finished.current) return;
			const r = slot.getBoundingClientRect();
			setMood('watching');
			setLookAt({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
		}, LOOK_MS);
		return () => {
			window.clearTimeout(timer);
		};
	}, [waitingFor, still]);

	// Never in the tour's way for long, and nothing left running or unseen when it goes
	useEffect(() => {
		alive.current = true;
		const cap = window.setTimeout(() => {
			if (finished.current) return;
			finished.current = true;
			now.current.onDone();
			now.current.onGone();
		}, MAX_MS);
		const running = flights.current;
		const pendingTimers = timers.current;
		return () => {
			alive.current = false;
			window.clearTimeout(cap);
			pendingTimers.forEach((t) => window.clearTimeout(t));
			running.forEach((flight) => flight.cancel());
		};
	}, []);

	if (still || typeof document === 'undefined') return null;
	return createPortal(
		<div ref={elRef} className={out ? 'rr-dk-landing is-out' : 'rr-dk-landing'} style={{ width: CARRY_PX, height: CARRY_PX }} aria-hidden="true" data-rr-landing={mood}>
			<GuideMascot mood={mood} size={CARRY_PX} colour lookAt={lookAt} />
		</div>,
		document.body,
	);
}
