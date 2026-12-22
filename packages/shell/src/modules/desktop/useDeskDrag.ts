// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// useDeskDrag: hold and drag on the Desktop, with the pointer or a finger
// =============================================================================
//
// A tile: a mouse drag past 8px lifts it at any time (and turns edit mode on).
// Holding it still for 500ms turns edit mode on; on touch the hold also picks
// it up and opens its menu, and moving then drags. While editing a touch
// picks a tile up after 150ms (a quick swipe still scrolls). A group: drag its
// heading (on touch after a 350ms hold); My apps never moves.
//
// While dragging, a copy of the icon (or the group) follows the pointer, the
// Desktop reorders live from a preview of the layout, a collapsed group under
// the pointer takes the tile at its end on the drop, the New group well makes
// a new group, and the page scrolls near its top and bottom edges. On the
// drop the layout is saved once and the tile glides from under the pointer
// into its slot. Escape cancels and the tile glides home.
//
// Pointer events only (no HTML drag and drop), so it works with touch on
// older Safari too; a non-passive touchmove keeps the page still while a tile
// is held.

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { SCROLL_ROOT } from '../../telemetry/config';
import { MINE, moveApp, placeGroup, type EditResult, type LayoutDoc } from './groups';
import { GROUP, injectEditStyles } from './editStyles';
import { TILE, TILE_IS } from './tileStyles';

/** How far a press moves before it is a drag, in px. */
const SLOP = 8;
/** A still press this long turns edit mode on. */
const EDIT_HOLD_MS = 500;
/** On touch, a group's heading is picked up after this long. */
const GROUP_HOLD_MS = 350;
/** While editing, a touch picks a tile up after this long. */
const ARM_MS = 150;
/** The band at the scroll area's top and bottom that scrolls it during a drag. */
const EDGE = 64;
/** The drop's glide. */
const LAND = 'transform 220ms cubic-bezier(.22,.61,.36,1)';

/** What the Desktop draws during a drag. */
export interface DragView {
	kind: 'tile' | 'group';
	/** The app or group dragged. */
	id: string;
	/** The layout as the drag has rearranged it so far. */
	preview: LayoutDoc;
	/** The pointer is on the New group well. */
	overWell: boolean;
	/** The collapsed group under the pointer, which takes the tile at its end. */
	overFold: string | null;
}

/** The hold's look on one tile. */
export interface HoldCue {
	id: string;
	cue: 'pressing' | 'held';
}

/** What the hook needs from the Desktop. */
export interface DeskDragOptions {
	rootRef: RefObject<HTMLElement>;
	/** The layout on screen (none: nothing can be dragged). */
	doc: LayoutDoc | null;
	editing: boolean;
	setEditing: (on: boolean) => void;
	/** A drag cannot start while a name is typed or the Desktop is searched. */
	blocked: boolean;
	/** Runs one edit and saves it. */
	apply: (op: (d: LayoutDoc) => EditResult) => EditResult | undefined;
	/** A drop on the New group well: makes the group, names the move and opens its name. */
	toNewGroup: (appId: string) => void;
	/** Says a move for a screen reader. */
	announce: (text: string) => void;
	/** An app's or a group's name, for what is announced. */
	nameOf: (kind: 'tile' | 'group', id: string) => string;
	/** Opens a tile's menu (a touch hold), or closes every menu (null). */
	menu: (appId: string | null) => void;
	/** Told each time the preview changes, so the tiles can glide. */
	onReorder: () => void;
}

/** A press that may become a hold or a drag. */
interface Press {
	kind: 'tile' | 'group';
	id: string;
	el: HTMLElement;
	pointerId: number;
	x0: number;
	y0: number;
	touch: boolean;
	armed: boolean;
	/** A hold turned edit mode on. */
	held: boolean;
	timers: ReturnType<typeof setTimeout>[];
}

/** A drag under way. */
interface Live {
	kind: 'tile' | 'group';
	id: string;
	pointerId: number;
	ghost: HTMLElement;
	dx: number;
	dy: number;
	x: number;
	y: number;
	preview: LayoutDoc;
	/** The group the tile is in now. */
	at: string;
	changed: boolean;
	overWell: boolean;
	overFold: string | null;
	wasEditing: boolean;
}

/** A drop to glide once the new layout is drawn. */
interface Landing {
	kind: 'tile' | 'group';
	id: string;
	from: { left: number; top: number };
	ghost: HTMLElement;
}

/**
 * Whether the person asked for less motion (read at each motion).
 *
 * @returns True under reduced motion.
 */
function reducedMotion(): boolean {
	return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * The translation a transform puts on an element right now (its computed value includes running glides).
 *
 * @param el - The element.
 * @returns The x and y it is moved by.
 */
function translateOf(el: Element): { x: number; y: number } {
	const t = getComputedStyle(el).transform;
	const m = t && t !== 'none' ? /matrix(3d)?\(([^)]+)\)/.exec(t) : null;
	if (!m) return { x: 0, y: 0 };
	const v = m[2].split(',').map(Number);
	return m[1] ? { x: v[12] || 0, y: v[13] || 0 } : { x: v[4] || 0, y: v[5] || 0 };
}

/**
 * Where an element rests once the glides that just started have played: its box less the translation on it and its parents.
 *
 * @param el - The element.
 * @param stop - The ancestor to stop at.
 * @returns Its settled box in the window.
 */
function settledRect(el: Element, stop: Element | null): { left: number; top: number; right: number; bottom: number } {
	const r = el.getBoundingClientRect();
	let dx = 0;
	let dy = 0;
	for (let n: Element | null = el; n && n !== stop; n = n.parentElement) {
		const t = translateOf(n);
		dx += t.x;
		dy += t.y;
	}
	return { left: r.left - dx, top: r.top - dy, right: r.right - dx, bottom: r.bottom - dy };
}

/**
 * The element of a tile or a group under the Desktop's root.
 *
 * @param root - The Desktop's root.
 * @param kind - A tile or a group.
 * @param id - Its id.
 * @returns The element, if drawn.
 */
function findEl(root: HTMLElement, kind: 'tile' | 'group', id: string): HTMLElement | null {
	const attr = kind === 'tile' ? 'data-rr-desktop-tile' : 'data-rr-group';
	const all = root.querySelectorAll<HTMLElement>(`[${attr}]`);
	for (let i = 0; i < all.length; i++) if (all[i].getAttribute(attr) === id) return all[i];
	return null;
}

/**
 * The page's scroll area around the Desktop.
 *
 * @param root - The Desktop's root.
 * @returns The scroll area, or the document's scroller.
 */
function scrollerOf(root: HTMLElement): HTMLElement | null {
	return (root.closest(SCROLL_ROOT) as HTMLElement | null) ?? (document.scrollingElement as HTMLElement | null);
}

/**
 * Hold and drag for the Desktop's tiles and group headings.
 *
 * @param options - {@link DeskDragOptions}.
 * @returns The drag on screen (null when none), the hold's look, and the press handlers for tiles and headings.
 */
export function useDeskDrag(options: DeskDragOptions): {
	drag: DragView | null;
	cue: HoldCue | null;
	dragging: () => boolean;
	pressTile: (e: React.PointerEvent<HTMLElement>, appId: string) => void;
	pressGroup: (e: React.PointerEvent<HTMLElement>, gid: string) => void;
} {
	const opts = useRef(options);
	opts.current = options;
	const [drag, setDrag] = useState<DragView | null>(null);
	const [cue, setCue] = useState<HoldCue | null>(null);
	const press = useRef<Press | null>(null);
	const live = useRef<Live | null>(null);
	const landing = useRef<Landing | null>(null);
	const scrollRaf = useRef(0);
	const off = useRef<(() => void) | null>(null);

	/** Draws the drag as it is now. */
	const show = (d: Live): void => setDrag({ kind: d.kind, id: d.id, preview: d.preview, overWell: d.overWell, overFold: d.overFold });

	/** Stops listening to the pointer. */
	const unlisten = (): void => {
		off.current?.();
		off.current = null;
	};

	/** Forgets a press, with its timers and its look. */
	const dropPress = (): void => {
		const p = press.current;
		if (!p) return;
		p.timers.forEach(clearTimeout);
		press.current = null;
		setCue(null);
	};

	/** Moves the copy under the pointer. */
	const moveGhost = (d: Live): void => {
		d.ghost.style.left = `${d.x - d.dx}px`;
		d.ghost.style.top = `${d.y - d.dy}px`;
	};

	/** A new preview: drawn, and the tiles glide to their new places. */
	const preview = (d: Live, result: EditResult): void => {
		if (!('doc' in result) || result.doc === d.preview) return;
		d.preview = result.doc;
		d.changed = true;
		opts.current.onReorder();
		show(d);
	};

	/** Where a dragged tile would land now. */
	const retargetTile = (d: Live, root: HTMLElement): void => {
		const under = document.elementFromPoint(d.x, d.y);
		if (!under) return;
		const scroller = scrollerOf(root);
		const inside = root.contains(under) || (!!scroller && scroller.contains(under));
		// The well, or straight below it once the list has scrolled to its end
		const well = root.querySelector<HTMLElement>('[data-rr-well]');
		const wr = well ? well.getBoundingClientRect() : null;
		const onWell = !!under.closest('[data-rr-well]') || (!!wr && inside && d.y > wr.bottom && d.x >= wr.left - 24 && d.x <= wr.right + 24);
		if (onWell !== d.overWell || (onWell && d.overFold)) {
			d.overWell = onWell;
			if (onWell) d.overFold = null;
			show(d);
		}
		if (onWell || !inside) return;
		// The group under the pointer, or the nearest within 12px above or below it (the space between groups counts)
		let sec = under.closest('[data-rr-group]') as HTMLElement | null;
		if (sec && !root.contains(sec)) sec = null;
		if (!sec) {
			let best = 13;
			root.querySelectorAll<HTMLElement>('[data-rr-group]').forEach((s) => {
				const r = s.getBoundingClientRect();
				if (d.x < r.left - 24 || d.x > r.right + 24) return;
				const dist = d.y < r.top ? r.top - d.y : d.y > r.bottom ? d.y - r.bottom : 0;
				if (dist < best) {
					best = dist;
					sec = s;
				}
			});
		}
		const tileUnder = under.closest('[data-rr-desktop-tile]');
		const gid = (sec as HTMLElement | null)?.getAttribute('data-rr-group') ?? tileUnder?.getAttribute('data-rr-gid') ?? null;
		if (!gid) {
			if (d.overFold) {
				d.overFold = null;
				show(d);
			}
			return;
		}
		// A collapsed group takes the tile at its end, on the drop (its tiles are hidden, so nothing moves meanwhile)
		if ((sec as HTMLElement | null)?.hasAttribute('data-rr-collapsed')) {
			const fold = gid !== d.at ? gid : null;
			if (fold !== d.overFold) {
				d.overFold = fold;
				show(d);
			}
			return;
		}
		if (d.overFold) {
			d.overFold = null;
			show(d);
		}
		// The tile whose resting place holds the pointer (not where a gliding tile happens to be drawn)
		let tid: string | null = null;
		root.querySelectorAll<HTMLElement>('[data-rr-desktop-tile]').forEach((t) => {
			if (tid || t.getAttribute('data-rr-gid') !== gid) return;
			const r = settledRect(t, root);
			if (d.x >= r.left && d.x < r.right && d.y >= r.top && d.y < r.bottom) tid = t.getAttribute('data-rr-desktop-tile');
		});
		if (tid === d.id) tid = null;
		if (gid === d.at) {
			if (!tid) return;
			// In its own group it takes the place of the tile under it
			const order = d.preview.groups.find((g) => g.id === gid)?.apps.map((a) => a.id) ?? [];
			const from = order.indexOf(d.id);
			const to = order.indexOf(tid);
			const before = from >= 0 && from < to ? (order[to + 1] ?? null) : tid;
			preview(d, moveApp(d.preview, d.id, gid, before));
			return;
		}
		d.at = gid;
		preview(d, moveApp(d.preview, d.id, gid, tid));
	};

	/** Where a dragged group would land now: among the other groups by their middles. */
	const retargetGroup = (d: Live, root: HTMLElement): void => {
		const others = Array.prototype.slice.call(root.querySelectorAll<HTMLElement>('[data-rr-group]')).filter((s: HTMLElement) => s.getAttribute('data-rr-group') !== d.id) as HTMLElement[];
		let to = 0;
		others.forEach((s) => {
			const r = settledRect(s, root);
			if (d.y > r.top + (r.bottom - r.top) / 2) to++;
		});
		let before = others[to]?.getAttribute('data-rr-group') ?? null;
		// Never above My apps: it is always first
		if (before === MINE) before = others[to + 1]?.getAttribute('data-rr-group') ?? null;
		preview(d, placeGroup(d.preview, d.id, before));
	};

	/** Where the drag would land now. */
	const retarget = (): void => {
		const d = live.current;
		const root = opts.current.rootRef.current;
		if (!d || !root) return;
		if (d.kind === 'tile') retargetTile(d, root);
		else retargetGroup(d, root);
	};

	/** Near the scroll area's top or bottom edge, it scrolls, faster the closer the pointer is. */
	const autoScroll = (): void => {
		if (scrollRaf.current || typeof requestAnimationFrame !== 'function') return;
		const tick = (): void => {
			scrollRaf.current = 0;
			const d = live.current;
			const root = opts.current.rootRef.current;
			if (!d || !root) return;
			const sc = scrollerOf(root);
			if (!sc) return;
			const page = sc === document.scrollingElement;
			const r = page ? { top: 0, bottom: window.innerHeight } : sc.getBoundingClientRect();
			let v = 0;
			if (d.y < r.top + EDGE) v = -(r.top + EDGE - d.y);
			else if (d.y > r.bottom - EDGE) v = d.y - (r.bottom - EDGE);
			if (!v) return;
			const was = sc.scrollTop;
			sc.scrollTop += Math.max(-20, Math.min(20, Math.round(v / 3) || (v > 0 ? 1 : -1)));
			if (sc.scrollTop !== was) retarget();
			scrollRaf.current = requestAnimationFrame(tick);
		};
		scrollRaf.current = requestAnimationFrame(tick);
	};

	/** The pressed thing leaves its place: a copy follows the pointer and the Desktop starts rearranging. */
	const startDrag = (p: Press, x: number, y: number): void => {
		const o = opts.current;
		const root = o.rootRef.current;
		if (!root || !o.doc) return dropPress();
		p.timers.forEach(clearTimeout);
		press.current = null;
		setCue(null);
		o.menu(null);
		injectEditStyles();

		let ghost: HTMLElement = document.createElement('div');
		let dx: number;
		let dy: number;
		let at = '';
		if (p.kind === 'tile') {
			// The icon only: its box, without the minus and the dots, the grab point kept inside it
			const box = p.el.querySelector(`.${TILE.box}`) ?? p.el;
			const r = box.getBoundingClientRect();
			const copy = box.cloneNode(true) as HTMLElement;
			copy.querySelectorAll(`.${TILE.dots}, .${TILE.minus}`).forEach((n) => n.parentNode?.removeChild(n));
			ghost.className = TILE.ghost;
			ghost.style.width = `${r.width}px`;
			ghost.style.height = `${r.height}px`;
			ghost.appendChild(copy);
			dx = Math.max(0, Math.min(x - r.left, r.width));
			dy = Math.max(0, Math.min(y - r.top, r.height));
			at = p.el.getAttribute('data-rr-gid') ?? '';
		} else {
			const sec = (p.el.closest('[data-rr-group]') as HTMLElement | null) ?? p.el;
			const r = sec.getBoundingClientRect();
			const copy = sec.cloneNode(true) as HTMLElement;
			[copy, ...Array.prototype.slice.call(copy.querySelectorAll('*'))].forEach((n: Element) => {
				['id', 'data-rr-group', 'data-rr-desktop-tile', 'data-flip-key', 'aria-labelledby', 'aria-controls'].forEach((a) => n.removeAttribute(a));
			});
			copy.className = `${GROUP.root} ${GROUP.ghost}`;
			copy.style.width = `${r.width}px`;
			ghost = copy;
			dx = x - r.left;
			dy = y - r.top;
		}
		ghost.setAttribute('aria-hidden', 'true');
		document.body.appendChild(ghost);

		const d: Live = { kind: p.kind, id: p.id, pointerId: p.pointerId, ghost, dx, dy, x, y, preview: o.doc, at, changed: false, overWell: false, overFold: null, wasEditing: o.editing || p.held };
		live.current = d;
		// Picking something up turns edit mode on; it stays on after a move, and goes back off if the drag is cancelled
		if (!o.editing) o.setEditing(true);
		document.documentElement.classList.add('rr-dk-dragging');
		moveGhost(d);
		show(d);
		retarget();
		autoScroll();
	};

	/** Ends a drag: no click follows it. */
	const finish = (): void => {
		live.current = null;
		if (scrollRaf.current) cancelAnimationFrame(scrollRaf.current);
		scrollRaf.current = 0;
		document.documentElement.classList.remove('rr-dk-dragging');
		const stop = (e: Event): void => {
			e.stopPropagation();
			e.preventDefault();
		};
		window.addEventListener('click', stop, true);
		setTimeout(() => window.removeEventListener('click', stop, true), 80);
	};

	/** The copy fades where it was let go (nowhere to glide to). */
	const fadeGhost = (ghost: HTMLElement): void => {
		ghost.classList.add('is-gone');
		setTimeout(() => ghost.parentNode?.removeChild(ghost), 200);
	};

	/** Puts everything back as it was before the drag; the tile glides home. */
	const cancelDrag = (): void => {
		const d = live.current;
		if (!d) return;
		finish();
		const r = d.ghost.getBoundingClientRect();
		landing.current = { kind: d.kind, id: d.id, from: { left: r.left, top: r.top }, ghost: d.ghost };
		setDrag(null);
		if (!d.wasEditing) opts.current.setEditing(false);
		opts.current.announce('Move cancelled.');
	};

	/** The drop: the layout is saved once, then the tile glides into its slot. */
	const drop = (): void => {
		const d = live.current;
		if (!d) return;
		finish();
		const o = opts.current;
		const name = o.nameOf(d.kind, d.id);
		const r = d.ghost.getBoundingClientRect();
		// An app taken off the Desktop mid-drag is no longer drawn: nothing is saved for it, the copy just fades
		const root = o.rootRef.current;
		if (d.kind === 'tile' && (!root || !findEl(root, 'tile', d.id))) {
			fadeGhost(d.ghost);
			setDrag(null);
			return;
		}
		if (d.kind === 'tile' && d.overFold) {
			const fold = d.overFold;
			o.apply((doc) => moveApp(doc, d.id, fold, null));
			fadeGhost(d.ghost);
			setDrag(null);
			o.announce(`Moved ${name} to ${o.nameOf('group', fold)}. ${o.nameOf('group', fold)} is collapsed.`);
			return;
		}
		landing.current = { kind: d.kind, id: d.id, from: { left: r.left, top: r.top }, ghost: d.ghost };
		if (d.kind === 'tile' && d.overWell) {
			setDrag(null);
			o.toNewGroup(d.id);
			return;
		}
		setDrag(null);
		if (!d.changed) return;
		if (d.kind === 'tile') {
			const group = d.preview.groups.find((g) => g.apps.some((a) => a.id === d.id));
			if (!group) return;
			const order = group.apps.map((a) => a.id);
			const next = order[order.indexOf(d.id) + 1] ?? null;
			o.apply((doc) => moveApp(doc, d.id, group.id, next));
			o.announce(`Moved ${name} to ${group.name}.`);
		} else {
			const order = d.preview.groups.map((g) => g.id);
			const next = order[order.indexOf(d.id) + 1] ?? null;
			o.apply((doc) => placeGroup(doc, d.id, next));
			o.announce(`Moved ${name}.`);
		}
	};

	/** Starts following a press on a tile or a heading. */
	const begin = (e: React.PointerEvent<HTMLElement>, kind: 'tile' | 'group', id: string): void => {
		const o = opts.current;
		if (!o.doc || live.current || press.current) return;
		if (e.pointerType === 'mouse' && e.button !== 0) return;
		const target = e.target as Element;
		// Not from a control on it (the dots, the minus, a status fix, the collapse chevron, a field); the tile's own press area is fine
		if (target.closest('input, textarea, a, [role="menu"]')) return;
		const button = target.closest('button');
		if (button && !button.classList.contains(TILE.hit)) return;
		if (o.blocked) return;
		const touch = e.pointerType !== 'mouse';
		const p: Press = { kind, id, el: e.currentTarget, pointerId: e.pointerId, x0: e.clientX, y0: e.clientY, touch, armed: !touch, held: false, timers: [] };
		press.current = p;

		if (kind === 'tile') {
			// While editing a touch picks the tile up after a moment, so a quick swipe still scrolls
			if (touch && o.editing) {
				p.timers.push(
					setTimeout(() => {
						if (press.current !== p) return;
						p.armed = true;
						setCue({ id, cue: 'held' });
					}, ARM_MS),
				);
			}
			// The hold: the icon eases down while it waits, then edit mode starts; on touch the tile is picked up and its menu opens
			if (!o.editing) setCue({ id, cue: 'pressing' });
			p.timers.push(
				setTimeout(() => {
					if (press.current !== p) return;
					const now = opts.current;
					if (!now.editing) {
						now.setEditing(true);
						p.held = true;
					}
					p.armed = true;
					setCue({ id, cue: 'held' });
					if (touch) now.menu(id);
				}, EDIT_HOLD_MS),
			);
		} else if (touch) {
			p.timers.push(
				setTimeout(() => {
					if (press.current === p) p.armed = true;
				}, GROUP_HOLD_MS),
			);
		}

		const onMove = (ev: PointerEvent): void => {
			const d = live.current;
			if (d) {
				if (ev.pointerId !== d.pointerId) return;
				// The button came up where we could not hear it (another window took the pointer): the drag is cancelled
				if (ev.pointerType === 'mouse' && ev.buttons === 0) {
					cancelDrag();
					unlisten();
					return;
				}
				d.x = ev.clientX;
				d.y = ev.clientY;
				moveGhost(d);
				retarget();
				autoScroll();
				return;
			}
			const q = press.current;
			if (!q || ev.pointerId !== q.pointerId) return;
			// The same for a press: a button that came up elsewhere never starts a drag
			if (ev.pointerType === 'mouse' && ev.buttons === 0) {
				dropPress();
				unlisten();
				return;
			}
			if (Math.abs(ev.clientX - q.x0) + Math.abs(ev.clientY - q.y0) < SLOP) return;
			// A touch that moves before the hold is a scroll; My apps' heading never moves; nor anything while a name is typed or the Desktop is searched
			if (!q.armed || (q.kind === 'group' && q.id === MINE) || opts.current.blocked) {
				dropPress();
				unlisten();
				return;
			}
			startDrag(q, ev.clientX, ev.clientY);
		};
		const onUp = (ev: PointerEvent): void => {
			if (live.current) {
				if (ev.pointerId !== live.current.pointerId) return;
				if (ev.type === 'pointercancel') cancelDrag();
				else drop();
			} else {
				dropPress();
			}
			unlisten();
		};
		// The window losing focus mid-drag (Cmd or Alt-Tab) cancels it, as Escape does
		const onBlur = (): void => {
			if (live.current) cancelDrag();
			else dropPress();
			unlisten();
		};
		const onKey = (ev: KeyboardEvent): void => {
			if (ev.key !== 'Escape' || !live.current) return;
			ev.preventDefault();
			ev.stopPropagation();
			cancelDrag();
			unlisten();
		};
		// Once a touch is held (or dragging), the finger moves the tile, not the page; the pressed element keeps
		// its own listener, as touch events keep going to it even when it is drawn again elsewhere
		const onTouchMove = (ev: TouchEvent): void => {
			if (live.current || press.current?.armed) ev.preventDefault();
		};
		const el = e.currentTarget;
		document.addEventListener('pointermove', onMove);
		document.addEventListener('pointerup', onUp);
		document.addEventListener('pointercancel', onUp);
		document.addEventListener('keydown', onKey, true);
		window.addEventListener('blur', onBlur);
		document.addEventListener('touchmove', onTouchMove, { passive: false });
		el.addEventListener('touchmove', onTouchMove, { passive: false });
		off.current = () => {
			document.removeEventListener('pointermove', onMove);
			document.removeEventListener('pointerup', onUp);
			document.removeEventListener('pointercancel', onUp);
			document.removeEventListener('keydown', onKey, true);
			window.removeEventListener('blur', onBlur);
			document.removeEventListener('touchmove', onTouchMove);
			el.removeEventListener('touchmove', onTouchMove);
		};
	};

	// After the drop is drawn: the tile (or group) glides from under the pointer into its slot, the icon easing back to its size
	useLayoutEffect(() => {
		const l = landing.current;
		const root = opts.current.rootRef.current;
		if (!l || live.current || !root) return;
		landing.current = null;
		const el = findEl(root, l.kind, l.id);
		const from = l.kind === 'tile' ? (el?.querySelector(`.${TILE.box}`) ?? el) : el;
		if (!el || !from || !from.getClientRects().length || reducedMotion()) {
			if (el) l.ghost.parentNode?.removeChild(l.ghost);
			else fadeGhost(l.ghost);
			return;
		}
		// A glide from the last preview may still be playing on it, and would win over the styles set here (the wobble is left alone)
		[el, from].forEach((n) =>
			n.getAnimations?.().forEach((a) => {
				if (!('animationName' in a)) a.cancel();
			}),
		);
		el.style.transition = 'none';
		el.style.transform = '';
		const to = settledRect(from, root);
		let px = 0;
		let py = 0;
		for (let n = el.parentElement; n && n !== root; n = n.parentElement) {
			const t = translateOf(n);
			px += t.x;
			py += t.y;
		}
		const dx = l.from.left - to.left - px;
		const dy = l.from.top - to.top - py;
		l.ghost.parentNode?.removeChild(l.ghost);
		if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5 && l.kind === 'group') return;
		el.style.transform = `translate(${dx}px,${dy}px)`;
		if (l.kind === 'tile') el.classList.add(TILE_IS.lifted);
		el.classList.add(TILE_IS.landing);
		void el.offsetWidth;
		el.style.transition = LAND;
		el.style.transform = '';
		el.classList.remove(TILE_IS.lifted);
		setTimeout(() => {
			el.classList.remove(TILE_IS.landing);
			el.style.transition = '';
		}, 240);
	});

	// Leaving the page mid-drag: no copy or listener stays behind
	useEffect(
		() => () => {
			unlisten();
			press.current?.timers.forEach(clearTimeout);
			const d = live.current;
			if (d) {
				d.ghost.parentNode?.removeChild(d.ghost);
				document.documentElement.classList.remove('rr-dk-dragging');
			}
			if (scrollRaf.current) cancelAnimationFrame(scrollRaf.current);
		},
		[],
	);

	const pressTile = useCallback((e: React.PointerEvent<HTMLElement>, appId: string) => begin(e, 'tile', appId), []);
	const pressGroup = useCallback((e: React.PointerEvent<HTMLElement>, gid: string) => begin(e, 'group', gid), []);
	const dragging = useCallback(() => live.current !== null, []);

	return { drag, cue, dragging, pressTile, pressGroup };
}
