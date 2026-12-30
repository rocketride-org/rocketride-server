// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * MascotGuide: a tour with no overlay. The page is not dimmed and nothing on it
 * is blocked; the mascot perches on the thing a stop is about and the card is
 * its speech bubble.
 *
 * What it holds to, each with the code that does it:
 * - No dim, no pointer blocking: the layer has `pointer-events:none`, only the card takes the pointer.
 * - A stop whose target is not on the page is passed over before it is shown (`nextStop`), and a
 *   target that goes away mid-stop moves the guide on while the last placement stays drawn.
 * - It re-places on resize, scroll, layout change and when the target moves (`watch` effect).
 * - It never shows over an open dialog or menu (`overlayOpen`); it waits and comes back.
 * - It never takes focus out of a text field, and its keys are read through `keyAction`.
 * - Escape skips; focus returns to where it was; one polite announcement per stop.
 * - The card stays inside the viewport and scrolls inside itself when it is too tall.
 *
 * Keep it mounted with `open={false}` after `onClose`: the mascot's walk home to
 * the dock plays after `onClose` has been called.
 */

import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { MascotFace } from './GuideMascot';
import { arcPoints, gazeOffset, isTextField, keyAction, mayTakeFocus, nextStop, placeStop, progressOf, CARD_WIDTH, type FocusInfo, type PlaceChoice, type Placement, type Point, type Rect } from './guideLogic';
import { EASE_OUT } from './guideStyles';
import type { GuideMood, GuideStop, MascotGuideProps } from './types';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The mascot's size on a stop, in px. */
const MASCOT = 52;
/** Its scale as it goes into the dock, or comes out of it on a replay. */
const DOCK_SCALE = 0.5;
/** How long the mascot takes between stops, and to the dock. */
const TRAVEL_MS = 300;
const DOCK_MS = 400;
/** How long a fade takes to finish before the guide unmounts. */
const FADE_MS = 260;
/** How often the guide looks again at the page for things no observer reports (a target moved by an animation, a dialog opening). */
const LOOK_MS = 300;
/** A target has to be gone this long before the guide moves on, so a re-render that swaps the element is not a missing target. */
const MISSING_MS = 450;
/** How long an opened guide waits for its first target before giving up. */
const FIRST_WAIT_MS = 4000;

/**
 * An open dialog or menu. The same test the Builder tour uses (the shell's
 * overlay root and modal dialogs, not the sidebar drawer or the shell's own tour
 * card), plus open menus, native dialogs and alert dialogs.
 */
const OVERLAY = '[data-rr-overlay-root], .rr-ovl-scrim, [role="dialog"][aria-modal="true"]:not(#rr-shell-sidebar):not(.rr-tour-card):not(.rr-tour-tip), [role="alertdialog"], dialog[open], [role="menu"]';

type Phase = 'closed' | 'pending' | 'stop' | 'leaving';

/** A placement plus the outline's corner radius. */
interface Placed extends Placement {
	radius: number;
	/** The middle of the target, which the mascot looks at. */
	focus: Point;
}

// =============================================================================
// DOM HELPERS
// =============================================================================

/** True when the element is on the page and takes up room. */
function onPage(el: Element | null): el is Element {
	if (!el || !el.isConnected) return false;
	const r = el.getBoundingClientRect();
	if (r.width <= 0 || r.height <= 0) return false;
	return window.getComputedStyle(el).visibility !== 'hidden';
}

/** Finds a target (a selector or a getter); null when it is not on the page. A throwing getter or a bad selector counts as not there. */
function resolve(target: string | (() => Element | null) | undefined): Element | null {
	if (!target) return null;
	try {
		const el = typeof target === 'string' ? document.querySelector(target) : target();
		return onPage(el) ? el : null;
	} catch {
		return null;
	}
}

/** True when a dialog or menu is open that is not part of the guide and does not hold the thing the stop is about. */
function overlayOpen(layer: Element | null, target: Element | null): boolean {
	const found = document.querySelectorAll(OVERLAY);
	for (let i = 0; i < found.length; i++) {
		const el = found[i];
		if (layer && layer.contains(el)) continue;
		if (target && el.contains(target)) continue;
		if (onPage(el)) return true;
	}
	return false;
}

/** True when the person asked for less motion. */
function reducedMotion(): boolean {
	return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/** The viewport, without the scrollbar. */
function viewport(): { width: number; height: number } {
	return { width: document.documentElement.clientWidth || window.innerWidth, height: window.innerHeight };
}

/** Where focus is, as the key and focus rules need it. */
function focusInfo(card: Element | null): FocusInfo {
	const active = document.activeElement;
	return { inCard: !!card && !!active && card.contains(active), inTextField: isTextField(active as HTMLElement | null) };
}

/** Things a person reads or presses: covering one costs more than covering a plain surface. */
const CONTROLS = 'button, a, input, textarea, select, label, img, svg, canvas, video, [role="button"], [role="link"], [role="tab"]';
const HEADINGS = 'h1, h2, h3, [role="heading"]';

/**
 * Builds the measure of how much of the page a box would cover, for one placing. It samples a few
 * points of the box and weighs what is under each: a heading's words most, then other words and
 * controls, then a filled surface (a card), and bare page nothing. The guide's own layer and the
 * stop's target do not count. Words are measured as drawn, so the empty end of a heading's line is free.
 */
function coverCost(layer: Element | null, target: Element): (box: Rect, what: 'card' | 'mascot') => number {
	const view = viewport();
	const words = new Map<Element, DOMRect[]>();
	const surfaces = new Map<Element, boolean>();
	/** The boxes of the element's own words. */
	const wordBoxes = (el: Element): DOMRect[] => {
		let boxes = words.get(el);
		if (!boxes) {
			boxes = [];
			for (let n = el.firstChild; n; n = n.nextSibling) {
				if (n.nodeType !== 3 || !(n.textContent ?? '').trim()) continue;
				const range = document.createRange();
				range.selectNodeContents(n);
				boxes.push(...Array.from(range.getClientRects()));
			}
			words.set(el, boxes);
		}
		return boxes;
	};
	/** True for a filled or outlined box smaller than the page: a card, a tile, a bar. */
	const isSurface = (el: Element): boolean => {
		let yes = surfaces.get(el);
		if (yes === undefined) {
			const r = el.getBoundingClientRect();
			const cs = window.getComputedStyle(el);
			const filled = (cs.backgroundColor !== 'rgba(0, 0, 0, 0)' && cs.backgroundColor !== 'transparent') || cs.backgroundImage !== 'none' || parseFloat(cs.borderTopWidth) > 0;
			yes = filled && r.width * r.height < view.width * view.height * 0.4;
			surfaces.set(el, yes);
		}
		return yes;
	};
	const weigh = (x: number, y: number): number => {
		if (x < 0 || y < 0 || x >= view.width || y >= view.height) return 0;
		const el = document.elementsFromPoint(x, y).find((e) => !layer || !layer.contains(e));
		if (!el || el === document.documentElement || el === document.body || target.contains(el)) return 0;
		const onWords = wordBoxes(el).some((b) => x >= b.left - 4 && x <= b.right + 4 && y >= b.top - 2 && y <= b.bottom + 2);
		if (onWords) return el.closest(HEADINGS) ? 6 : 2;
		const control = el.closest(CONTROLS);
		if (control && !control.contains(target)) return 2;
		// A surface that also holds the target is where the guide is meant to be.
		for (let up: Element | null = el; up && up !== document.body; up = up.parentElement) {
			if (up.contains(target)) return 0;
			if (isSurface(up)) return 1;
		}
		return 0;
	};
	return (box, what) => {
		// Rows closer than a line of text, so a heading cannot slip between them.
		const cols = what === 'card' ? 7 : 4;
		const rows = what === 'card' ? Math.max(3, Math.ceil(box.height / 18)) : 4;
		let sum = 0;
		for (let i = 0; i < cols; i++) {
			// Edge to edge, so a control the box only clips is still seen.
			for (let j = 0; j < rows; j++) sum += weigh(box.left + 1 + ((box.width - 2) * i) / (cols - 1), box.top + 1 + ((box.height - 2) * j) / (rows - 1));
		}
		// Per sample, so a small mascot on a heading weighs as much as a card over one.
		return (sum / (cols * rows)) * 20;
	};
}

/**
 * Reads the page as it will be once the motion now running on it has ended. A stop may change the
 * page as it comes on view (a panel folds away), and a spot picked against the half-way page would be
 * the wrong one a moment later. Each running animation outside the guide is moved to its end for the
 * length of the read and put back before anything is drawn.
 */
function whenStill<T>(layer: Element | null, read: () => T): T {
	if (typeof document.getAnimations !== 'function') return read();
	const held: Array<{ motion: Animation; at: Animation['currentTime'] }> = [];
	try {
		for (const motion of document.getAnimations()) {
			const effect = motion.effect;
			const el = effect instanceof KeyframeEffect ? effect.target : null;
			if (!effect || !el || (layer && layer.contains(el))) continue;
			if (motion.playState !== 'running' || motion.playbackRate <= 0 || motion.currentTime === null) continue;
			const end = Number(effect.getComputedTiming().endTime);
			// One that never ends (a spinner) is part of the page as it is.
			if (!Number.isFinite(end)) continue;
			held.push({ motion, at: motion.currentTime });
			motion.currentTime = Math.max(0, end - 1);
		}
		return read();
	} catch {
		return read();
	} finally {
		for (const { motion, at } of held) {
			try {
				motion.currentTime = at;
			} catch {
				// An animation that went away during the read has nothing to put back.
			}
		}
	}
}

const mascotTransform = (p: Point, scale: number): string => `translate(${(p.x - MASCOT / 2).toFixed(1)}px,${(p.y - MASCOT / 2).toFixed(1)}px) scale(${scale.toFixed(3)})`;

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The no-overlay tour.
 *
 * @param props - {@link MascotGuideProps}.
 */
export const MascotGuide: React.FC<MascotGuideProps> = ({ stops, open, startAt, onClose, onStop, dock, replay = false, colour = false, label }) => {
	const [phase, setPhase] = useState<Phase>('closed');
	const [index, setIndex] = useState(-1);
	const [place, setPlace] = useState<Placed | null>(null);
	const [blocked, setBlocked] = useState(false);
	const [travelling, setTravelling] = useState(false);
	const [mood, setMood] = useState<GuideMood>('idle');
	const [faded, setFaded] = useState(false);
	const [live, setLive] = useState('');
	const [busy, setBusy] = useState(false);

	const layerRef = useRef<HTMLDivElement>(null);
	const cardRef = useRef<HTMLDivElement>(null);
	const bodyRef = useRef<HTMLDivElement>(null);
	const mainRef = useRef<HTMLButtonElement>(null);
	const mascotRef = useRef<HTMLDivElement>(null);

	// The latest props and state, for the listeners and timers that outlive a render.
	const now = useRef({ stops, startAt, onClose, onStop, dock, replay, phase, index, blocked });
	now.current = { stops, startAt, onClose, onStop, dock, replay, phase, index, blocked };

	/** Where the mascot is drawn now, so a move starts from there. */
	const mascotAt = useRef<{ p: Point; scale: number } | null>(null);
	const flight = useRef<Animation | null>(null);
	/** The next placement is a move between stops (an arc), not a re-place. */
	const arcNext = useRef(false);
	/** The card should take focus once it is on view. */
	const focusNext = useRef(false);
	/** What had focus before the guide opened. */
	const returnTo = useRef<Element | null>(null);
	/** Since when the stop's target has been gone, and since when the guide has waited for a first one. */
	const missingSince = useRef(0);
	const pendingSince = useRef(0);
	/** The spot picked for the stop on view, kept until the stop or the viewport changes so a re-place never hops. */
	const picked = useRef<{ key: string; choice: PlaceChoice } | null>(null);
	const timers = useRef<number[]>([]);
	const ghosts = useRef<HTMLElement[]>([]);

	const later = useCallback((fn: () => void, ms: number) => {
		const id = window.setTimeout(() => {
			timers.current = timers.current.filter((t) => t !== id);
			fn();
		}, ms);
		timers.current.push(id);
	}, []);
	const clearTimers = useCallback(() => {
		timers.current.forEach((t) => window.clearTimeout(t));
		timers.current = [];
	}, []);
	const clearGhosts = useCallback(() => {
		ghosts.current.forEach((g) => g.remove());
		ghosts.current = [];
	}, []);

	// ---------------------------------------------------------------- mascot

	/** Puts the mascot at a point; `travel` flies it there along the arc unless motion is reduced. */
	const moveMascot = useCallback((to: Point, scale: number, travel: boolean, ms = TRAVEL_MS) => {
		const el = mascotRef.current;
		if (!el) return;
		const from = mascotAt.current;
		mascotAt.current = { p: to, scale };
		el.style.transform = mascotTransform(to, scale);
		if (flight.current) {
			flight.current.cancel();
			flight.current = null;
		}
		if (!travel || !from || reducedMotion() || typeof el.animate !== 'function') return;
		if (Math.hypot(to.x - from.p.x, to.y - from.p.y) < 2 && from.scale === scale) return;
		const frames = arcPoints(from.p, to).map((q) => ({ transform: mascotTransform(q, from.scale + (scale - from.scale) * q.k) }));
		flight.current = el.animate(frames, { duration: ms, easing: EASE_OUT });
	}, []);

	// ------------------------------------------------------------- placement

	/** Measures the stop on view and stores where everything goes; false when its target is not on the page. */
	const measure = useCallback((): boolean => {
		const { stops: list, index: at } = now.current;
		const stop = list[at];
		const card = cardRef.current;
		if (!stop || !card) return false;
		const target = resolve(stop.target);
		if (!target) return false;
		const r = target.getBoundingClientRect();
		const body = bodyRef.current;
		// The card's height with nothing cut off: what it has now plus what its text is scrolling.
		const natural = card.offsetHeight + (body ? body.scrollHeight - body.clientHeight : 0);
		const box = { left: r.left, top: r.top, width: r.width, height: r.height };
		const size = { width: CARD_WIDTH, height: natural };
		const vp = viewport();
		// The spot is chosen once per stop and viewport size, by what it would cover; after that it is kept.
		const key = `${at}:${vp.width}x${vp.height}`;
		const lock = picked.current && picked.current.key === key ? picked.current.choice : null;
		let next = lock ? placeStop(box, size, vp, stop.side ?? 'auto', MASCOT, { lock, near: stop.near }) : null;
		if (!next || !lock || next.choice.card !== lock.card || next.choice.perch !== lock.perch) {
			// Picked against the page as it will stand, so a panel still folding away does not push the card off and then let it back.
			next = whenStill(layerRef.current, () => placeStop(box, size, vp, stop.side ?? 'auto', MASCOT, { cost: coverCost(layerRef.current, target), near: stop.near }));
			picked.current = { key, choice: next.choice };
		}
		const corner = parseFloat(window.getComputedStyle(target).borderTopLeftRadius) || 8;
		const radius = Math.min(corner + 5, next.ring.width / 2, next.ring.height / 2);
		const { choice: _choice, ...where } = next;
		const placed: Placed = { ...where, radius, focus: { x: r.left + r.width / 2, y: r.top + r.height / 2 } };
		setPlace((prev) => (prev && JSON.stringify(prev) === JSON.stringify(placed) ? prev : placed));
		return true;
	}, []);

	// ----------------------------------------------------------------- moves

	/** Leaves a fading copy of the card behind, so the old words fade out while the new ones fade in. */
	const leaveGhost = useCallback(() => {
		const card = cardRef.current;
		const layer = layerRef.current;
		if (!card || !layer || reducedMotion() || typeof card.animate !== 'function') return;
		const ghost = card.cloneNode(true) as HTMLElement;
		ghost.removeAttribute('role');
		ghost.removeAttribute('aria-label');
		ghost.setAttribute('aria-hidden', 'true');
		ghost.setAttribute('inert', '');
		ghost.style.pointerEvents = 'none';
		layer.insertBefore(ghost, layer.firstChild);
		ghosts.current.push(ghost);
		const done = (): void => {
			ghost.remove();
			ghosts.current = ghosts.current.filter((g) => g !== ghost);
		};
		const fade = ghost.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 160, easing: 'ease', fill: 'forwards' });
		fade.onfinish = done;
		fade.oncancel = done;
	}, []);

	/** Shows stop `i`. */
	const enter = useCallback(
		(i: number) => {
			missingSince.current = 0;
			arcNext.current = true;
			setMood('idle');
			setTravelling(true);
			setIndex(i);
			setPhase('stop');
			later(
				() => {
					setTravelling(false);
				},
				reducedMotion() ? 0 : TRAVEL_MS + 40
			);
		},
		[later]
	);

	/** Ends the tour: tells the caller once, gives focus back, and sends the mascot home. */
	const end = useCallback(
		(reason: 'finished' | 'skipped') => {
			const cur = now.current;
			if (cur.phase !== 'stop' && cur.phase !== 'pending') return;
			clearTimers();
			leaveGhost();
			// Focus goes back only when the guide (or nothing) holds it: a person who has moved on keeps their place.
			const active = document.activeElement;
			const back = returnTo.current;
			if ((!active || active === document.body || cardRef.current?.contains(active)) && back instanceof HTMLElement && back.isConnected && back !== document.body) {
				back.focus({ preventScroll: true });
			}
			returnTo.current = null;
			setBusy(false);
			setTravelling(false);
			setPhase('leaving');
			cur.onClose(reason);

			const close = (): void => {
				setFaded(true);
				later(() => {
					setPhase('closed');
				}, FADE_MS);
			};
			setMood('glad');
			const home = mascotAt.current ? resolve(cur.dock) : null;
			if (!home || reducedMotion()) {
				// Nowhere to go, or no motion wanted: glad for a moment where it stands, then gone.
				later(close, mascotAt.current ? 700 : 0);
				return;
			}
			// Home is the dock itself: it walks into it, growing small, and is gone as it arrives, so nothing
			// is left standing on the page or on the dock's neighbours.
			const r = home.getBoundingClientRect();
			moveMascot({ x: r.left + r.width / 2, y: r.top + r.height / 2 }, DOCK_SCALE, true, DOCK_MS);
			later(close, DOCK_MS - 200);
		},
		[clearTimers, later, leaveGhost, moveMascot]
	);

	/** Next or Back. Forward past the last stop finishes; back before the first stays put. */
	const go = useCallback(
		(dir: 1 | -1) => {
			const cur = now.current;
			if (cur.phase !== 'stop' || cur.blocked) return;
			const to = nextStop(cur.stops, cur.index, dir, (s) => !!resolve(s.target));
			if (to < 0) {
				if (dir === 1) end('finished');
				return;
			}
			// A button of the card that goes away with the move (Back, on the first stop) must not take focus with it
			if (cardRef.current?.contains(document.activeElement)) focusNext.current = true;
			clearTimers();
			leaveGhost();
			enter(to);
		},
		[clearTimers, end, enter, leaveGhost]
	);

	/** The stop's own action: run it, then move on unless it says no. */
	const runAction = useCallback(
		async (stop: GuideStop) => {
			if (!stop.action) return;
			const at = now.current.index;
			setBusy(true);
			let result: void | boolean;
			try {
				result = await stop.action.run();
			} catch {
				result = false;
			}
			// The tour may have ended or moved while the action ran.
			if (now.current.phase !== 'stop' || now.current.index !== at) return;
			setBusy(false);
			if (result !== false) go(1);
		},
		[go]
	);

	// ------------------------------------------------------------ open / close

	useEffect(() => {
		if (open) {
			// A fresh start, also over a walk home still playing.
			clearTimers();
			clearGhosts();
			returnTo.current = document.activeElement;
			pendingSince.current = Date.now();
			mascotAt.current = null;
			focusNext.current = true;
			setIndex(-1);
			setPlace(null);
			setFaded(false);
			setBusy(false);
			setLive('');
			setMood('idle');
			setPhase('pending');
			return;
		}
		// Closed from outside while a stop is up: go quietly. After our own onClose the walk home plays on.
		if (now.current.phase === 'stop' || now.current.phase === 'pending') {
			clearTimers();
			clearGhosts();
			setPhase('closed');
		}
	}, [open, clearTimers, clearGhosts]);

	// Everything stops with the component.
	useEffect(() => {
		return () => {
			clearTimers();
			clearGhosts();
			if (flight.current) flight.current.cancel();
		};
	}, [clearTimers, clearGhosts]);

	// ------------------------------------------------------------------ watch

	// One look at the page: is a dialog or menu open, is the first stop ready, is the target still there, where is it now.
	const look = useCallback(() => {
		const cur = now.current;
		if (cur.phase !== 'pending' && cur.phase !== 'stop') return;
		const stop = cur.phase === 'stop' ? cur.stops[cur.index] : undefined;
		const target = stop ? resolve(stop.target) : null;
		const over = overlayOpen(layerRef.current, target);
		if (over !== cur.blocked) {
			if (!over) focusNext.current = true;
			setBlocked(over);
		}
		if (over) {
			// Time spent behind a dialog does not count against the wait for a first target.
			pendingSince.current = Date.now();
			return;
		}

		if (cur.phase === 'pending') {
			const from = cur.stops.findIndex((s) => s.id === cur.startAt);
			const first = nextStop(cur.stops, Math.max(from, 0) - 1, 1, (s) => !!resolve(s.target));
			if (first >= 0) enter(first);
			else if (Date.now() - pendingSince.current > FIRST_WAIT_MS) end('skipped');
			return;
		}
		if (target) {
			missingSince.current = 0;
			measure();
			return;
		}
		// The target went away. The last placement stays drawn; after a moment the guide moves on.
		if (!missingSince.current) missingSince.current = Date.now();
		if (Date.now() - missingSince.current < MISSING_MS) return;
		const to = nextStop(cur.stops, cur.index, 1, (s) => !!resolve(s.target));
		if (to < 0) {
			end('finished');
			return;
		}
		clearTimers();
		leaveGhost();
		enter(to);
	}, [clearTimers, end, enter, leaveGhost, measure]);

	const active = phase === 'pending' || phase === 'stop';
	useEffect(() => {
		if (!active) return undefined;
		let frame = 0;
		const soon = (): void => {
			if (frame) return;
			frame = window.requestAnimationFrame(() => {
				frame = 0;
				look();
			});
		};
		soon();
		window.addEventListener('resize', soon);
		window.addEventListener('scroll', soon, { capture: true, passive: true });
		const interval = window.setInterval(soon, LOOK_MS);
		const mo = typeof MutationObserver === 'function' ? new MutationObserver(soon) : null;
		if (mo) mo.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['class', 'style', 'hidden', 'open', 'aria-hidden', 'aria-modal'] });
		const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(soon) : null;
		if (ro) {
			ro.observe(document.documentElement);
			if (cardRef.current) ro.observe(cardRef.current);
			const target = now.current.stops[now.current.index] ? resolve(now.current.stops[now.current.index].target) : null;
			if (target) ro.observe(target);
		}
		return () => {
			if (frame) window.cancelAnimationFrame(frame);
			window.removeEventListener('resize', soon);
			window.removeEventListener('scroll', soon, { capture: true });
			window.clearInterval(interval);
			if (mo) mo.disconnect();
			if (ro) ro.disconnect();
		};
	}, [active, index, look]);

	// ----------------------------------------------------- a stop comes on view

	// The caller hears of the stop first, before anything is measured, and what it changes on the page for
	// the stop is drawn in the same pass as the guide's own placing. So the card is never placed against
	// the page as it stood for the stop before.
	const [told, setTold] = useState(-1);
	useLayoutEffect(() => {
		if (phase !== 'stop' || index < 0) {
			setTold(-1);
			return;
		}
		const cur = now.current;
		const stop = cur.stops[index];
		if (stop) {
			const { at, total } = progressOf(cur.stops, index);
			cur.onStop?.(stop.id, at, total);
		}
		setTold(index);
	}, [phase, index]);

	useLayoutEffect(() => {
		if (phase !== 'stop' || index < 0 || told !== index) return;
		const stop = now.current.stops[index];
		if (!stop) return;
		// Bring a target that is off the page edge into view, then place.
		const target = resolve(stop.target);
		if (target) {
			const r = target.getBoundingClientRect();
			const vp = viewport();
			if (r.bottom < 0 || r.top > vp.height || r.right < 0 || r.left > vp.width || r.top < 0 || r.bottom > vp.height) {
				target.scrollIntoView({ block: 'center', inline: 'nearest', behavior: reducedMotion() ? 'auto' : 'smooth' });
			}
		}
		measure();
		// The new words fade in where the card now is; with reduced motion, in one frame.
		const card = cardRef.current;
		if (card && typeof card.animate === 'function') {
			const still = reducedMotion();
			card.animate([{ opacity: 0, transform: still ? 'none' : 'translateY(5px)' }, { opacity: 1, transform: 'none' }], { duration: still ? 1 : 200, delay: still ? 0 : 110, easing: 'ease', fill: 'backwards' });
		}
	}, [phase, index, told, measure]);

	// Announces the stop, once.
	useEffect(() => {
		if (phase !== 'stop' || index < 0) return;
		const cur = now.current;
		const stop = cur.stops[index];
		if (!stop) return;
		const { at, total } = progressOf(cur.stops, index);
		const words = bodyRef.current?.textContent ?? '';
		setLive(`${stop.title}. ${words} ${at + 1} of ${total}.`);
	}, [phase, index]);

	// Moves the mascot whenever its place changes: an arc between stops, a plain re-place otherwise.
	const mx = place ? place.mascot.x : null;
	const my = place ? place.mascot.y : null;
	useLayoutEffect(() => {
		if (phase !== 'stop' || mx === null || my === null) return;
		const travel = arcNext.current;
		arcNext.current = false;
		// A replay starts from where the tour lives: the mascot comes out of the dock.
		if (!mascotAt.current && now.current.replay) {
			const home = resolve(now.current.dock);
			if (home) {
				const r = home.getBoundingClientRect();
				moveMascot({ x: r.left + r.width / 2, y: r.top + r.height / 2 }, DOCK_SCALE, false);
			}
		}
		moveMascot({ x: mx, y: my }, 1, travel);
	}, [phase, mx, my, moveMascot]);

	// Gives the card focus when it comes on view, unless the person is typing somewhere.
	const placed = place !== null;
	useLayoutEffect(() => {
		if (phase !== 'stop' || !placed || blocked || !focusNext.current) return;
		focusNext.current = false;
		const focus = focusInfo(cardRef.current);
		if (!focus.inCard && mayTakeFocus(focus)) mainRef.current?.focus({ preventScroll: true });
	}, [phase, index, placed, blocked]);

	// ------------------------------------------------------------------- keys

	useEffect(() => {
		if (phase !== 'stop' || blocked) return undefined;
		const onKey = (e: KeyboardEvent): void => {
			if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
			const action = keyAction(e.key, focusInfo(cardRef.current));
			if (!action) return;
			e.preventDefault();
			e.stopPropagation();
			if (action === 'skip') end('skipped');
			else go(action === 'next' ? 1 : -1);
		};
		// Capture, so the page's own Escape does not also act on the same press.
		document.addEventListener('keydown', onKey, true);
		return () => {
			document.removeEventListener('keydown', onKey, true);
		};
	}, [phase, blocked, end, go]);

	// ----------------------------------------------------------------- render

	if (phase === 'closed' || typeof document === 'undefined') return null;

	const stop = phase === 'stop' ? stops[index] : undefined;
	const progress = stop ? progressOf(stops, index) : { at: 0, total: 0 };
	const there = (s: GuideStop): boolean => !!resolve(s.target);
	const hasBack = stop ? nextStop(stops, index, -1, there) >= 0 : false;
	const isLast = stop ? nextStop(stops, index, 1, there) < 0 : false;
	const gaze = place ? gazeOffset(place.mascot, place.focus) : null;
	const tailStyle: React.CSSProperties = place ? (place.side === 'top' || place.side === 'bottom' ? { left: place.tail } : { top: place.tail }) : {};
	const layerClass = `rr-guide-layer${blocked && phase !== 'leaving' ? ' is-hidden' : ''}${travelling ? ' is-travel' : ''}`;

	return createPortal(
		<div ref={layerRef} className={layerClass} data-rr-guide={phase}>
			{stop && place && <div className="rr-guide-ring" style={{ left: place.ring.left, top: place.ring.top, width: place.ring.width, height: place.ring.height, borderRadius: place.radius }} />}
			{stop && (
				<div
					ref={cardRef}
					className="rr-guide-card"
					role="region"
					aria-label={label}
					data-side={place ? place.side : 'bottom'}
					data-stop={stop.id}
					style={place ? { left: place.card.left, top: place.card.top, width: place.card.width, maxHeight: place.card.maxHeight } : { left: 0, top: 0, width: `min(${CARD_WIDTH}px, calc(100vw - 20px))`, visibility: 'hidden' }}
				>
					<span className="rr-guide-tail" style={tailStyle} aria-hidden="true" />
					<div className="rr-guide-head">
						<h3 className="rr-guide-title">{stop.title}</h3>
						<button type="button" className="rr-guide-skip" onClick={() => end('skipped')}>
							{replay ? 'Close' : 'Skip'}
						</button>
					</div>
					<div ref={bodyRef} className="rr-guide-body">
						{stop.body}
					</div>
					{stop.action && (
						<button type="button" className="rr-guide-btn is-main rr-guide-act" disabled={busy} onClick={() => void runAction(stop)}>
							{stop.action.label}
						</button>
					)}
					<div className="rr-guide-foot">
						<span className="rr-guide-dots" role="img" aria-label={`${progress.at + 1} of ${progress.total}`}>
							{Array.from({ length: progress.total }, (_, k) => (
								<i key={k} className={k === progress.at ? 'is-on' : undefined} />
							))}
						</span>
						<span className="rr-guide-btns">
							{hasBack && (
								<button type="button" className="rr-guide-btn" onClick={() => go(-1)}>
									Back
								</button>
							)}
							<button ref={mainRef} type="button" className={`rr-guide-btn${stop.action ? '' : ' is-main'}`} onClick={() => go(1)}>
								{isLast ? 'Done' : 'Next'}
							</button>
						</span>
					</div>
				</div>
			)}
			<div ref={mascotRef} className={`rr-guide-mascot${faded || (phase !== 'leaving' && !place) ? ' is-out' : ''}`} style={{ width: MASCOT, height: MASCOT }}>
				<MascotFace mood={mood} size={MASCOT} colour={colour} gaze={gaze} />
			</div>
			<div className="rr-guide-sr" role="status" aria-live="polite">
				{live}
			</div>
		</div>,
		document.body
	);
};
