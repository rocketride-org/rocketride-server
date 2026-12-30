// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// A one-time hint, in place: one line beside the thing it is about, the first
// time the person reaches that thing in Builder. These stand where the tour's
// later stops were (the mode switch, Publish), which cannot be shown on an
// empty start screen. Each is seen once per person: its key lives in the
// shell's first-use record, beside the tours' own. One at a time, and never
// while a tour is open.

import React, { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import { useFirstUse } from 'shell';
import { GuideMascot } from 'shared/components/guide';
import { useRocketMode } from '../mode/rocketMode';
import { APP_ID } from './tourPlan';

/** The hints there are: the record's key and the one line each says. */
const HINTS = {
	mode: { key: `${APP_ID}:hint:mode`, text: 'Coder is the full workspace, with your files and pipelines. Builder is one press back.' },
	publish: { key: `${APP_ID}:hint:publish`, text: 'Publish gives your app a link to share.' },
} as const;
export type HintId = keyof typeof HINTS;
/** Every hint's key: rrTour() clears them with the tours'. */
export const HINT_KEYS: readonly string[] = Object.values(HINTS).map((hint) => hint.key);

/** How long a hint stays when nobody dismisses it. */
const STAY_MS = 12000;
const WIDTH = 264;
const GAP = 10;
const EDGE = 8;

// What is on view now: a tour (by name), or one hint (by its own token: two previews each mount the
// Publish hint, and only the one on view may give the place back). Nothing else opens meanwhile.
let showing: string | object | null = null;
const listeners = new Set<() => void>();
const subscribe = (listener: () => void): (() => void) => {
	listeners.add(listener);
	return () => void listeners.delete(listener);
};
const holder = (): string | object | null => showing;

/** A tour takes the place (true) or gives it back (false): no hint opens while one is on view, and a hint on view leaves. */
export function holdHints(by: string | object, on: boolean): void {
	if (!on && showing !== by) return;
	showing = on ? by : null;
	listeners.forEach((listener) => listener());
}

const CSS = `
.rr-first-hint{position:fixed;z-index:1900;box-sizing:border-box;display:flex;align-items:center;gap:8px;padding:8px 6px 8px 10px;border-radius:10px;border:1px solid var(--rr-border);background:var(--rr-bg-paper);color:var(--rr-text-primary);box-shadow:var(--rr-shadow-widget);font-family:var(--rr-font-family);font-size:13px;line-height:1.35;animation:rr-first-hint-in .18s ease-out both}
.rr-first-hint p{margin:0;flex:1;min-width:0}
.rr-first-hint button{flex:none;display:inline-flex;align-items:center;justify-content:center;width:28px;height:28px;padding:0;border:none;border-radius:6px;background:none;color:var(--rr-text-secondary);cursor:pointer}
.rr-first-hint button:hover{background:var(--rr-bg-surface-alt);color:var(--rr-text-primary)}
.rr-first-hint button:focus-visible{outline:2px solid var(--rr-text-primary);outline-offset:1px}
@media (pointer:coarse){.rr-first-hint button{width:44px;height:44px}}
@keyframes rr-first-hint-in{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion:reduce){.rr-first-hint{animation:none}}
`;

/** Where the hint sits: above or below the anchor (whichever was asked and fits), kept inside the window. */
function placeHint(anchor: { left: number; top: number; width: number; height: number }, size: { width: number; height: number }, viewport: { width: number; height: number }, side: 'top' | 'bottom'): { left: number; top: number } {
	const above = anchor.top - GAP - size.height;
	const below = anchor.top + anchor.height + GAP;
	const fitsAbove = above >= EDGE;
	const fitsBelow = below + size.height <= viewport.height - EDGE;
	const top = side === 'top' ? (fitsAbove || !fitsBelow ? above : below) : fitsBelow || !fitsAbove ? below : above;
	const left = anchor.left + anchor.width / 2 - size.width / 2;
	return { left: Math.max(EDGE, Math.min(left, viewport.width - EDGE - size.width)), top: Math.max(EDGE, Math.min(top, viewport.height - EDGE - size.height)) };
}

export interface FirstHintProps {
	id: HintId;
	/** The thing the hint is about. */
	anchor: React.RefObject<HTMLElement>;
	/** The person has reached it, and it is on view: the hint shows now, if it never has, and leaves when this ends. */
	reached: boolean;
	/** Which side of the anchor it prefers. Default 'bottom'. */
	side?: 'top' | 'bottom';
}

const FirstHintOn: React.FC<FirstHintProps> = ({ id, anchor, reached, side = 'bottom' }) => {
	const { ready, isFirstUse, markUsed } = useFirstUse();
	const { mode, ready: modeReady } = useRocketMode();
	const { key, text } = HINTS[id];
	const [open, setOpen] = useState(false);
	const [at, setAt] = useState<{ left: number; top: number } | null>(null);
	const bubble = useRef<HTMLDivElement>(null);
	const held = useSyncExternalStore(subscribe, holder, holder);
	const me = useRef({}).current;

	const close = useCallback(() => {
		setOpen(false);
		holdHints(me, false);
	}, [me]);

	// step: shown the first time it is reached in Builder, and recorded as it shows, so it is never shown twice
	const due = reached && ready && modeReady && mode === 'builder' && isFirstUse(key);
	useEffect(() => {
		if (!due || open || showing !== null || !anchor.current) return;
		holdHints(me, true);
		setOpen(true);
		markUsed(key);
	}, [due, open, held, me, key, anchor, markUsed]);

	// step: gone when its thing is no longer reached, the mode changes or a tour takes the place, and the place is given back when this goes
	useEffect(() => {
		if (open && (!reached || mode !== 'builder' || held !== me)) close();
	}, [open, reached, mode, held, me, close]);
	useEffect(() => () => holdHints(me, false), [me]);

	// step: it leaves by itself after a while, and at once when its thing is pressed
	useEffect(() => {
		if (!open) return undefined;
		const timer = window.setTimeout(close, STAY_MS);
		const el = anchor.current;
		el?.addEventListener('click', close);
		return () => {
			window.clearTimeout(timer);
			el?.removeEventListener('click', close);
		};
	}, [open, anchor, close]);

	// step: placed beside its thing, and again when the window or the page under it moves
	useLayoutEffect(() => {
		if (!open) {
			setAt(null);
			return undefined;
		}
		const place = (): void => {
			const el = anchor.current;
			const card = bubble.current;
			if (!el || !card) return;
			const r = el.getBoundingClientRect();
			if (r.width === 0 && r.height === 0) {
				close();
				return;
			}
			setAt(placeHint(r, { width: card.offsetWidth, height: card.offsetHeight }, { width: window.innerWidth, height: window.innerHeight }, side));
		};
		place();
		window.addEventListener('resize', place);
		window.addEventListener('scroll', place, true);
		return () => {
			window.removeEventListener('resize', place);
			window.removeEventListener('scroll', place, true);
		};
	}, [open, anchor, side, close]);

	if (!open || typeof document === 'undefined') return null;
	return createPortal(
		<div
			ref={bubble}
			className="rr-first-hint"
			role="status"
			style={{ width: `min(${WIDTH}px, calc(100vw - ${EDGE * 2}px))`, left: at?.left ?? 0, top: at?.top ?? 0, visibility: at ? 'visible' : 'hidden' }}
			onKeyDown={(e) => {
				// a portal's keys reach the React parents of its thing (the mode switch flips on an arrow): they stop here
				e.stopPropagation();
				if (e.key === 'Escape') close();
			}}
		>
			<style>{CSS}</style>
			<span aria-hidden style={{ display: 'inline-flex', flex: 'none' }}>
				<GuideMascot size={22} mood="glad" colour />
			</span>
			<p>{text}</p>
			<button type="button" aria-label="Dismiss" title="Dismiss" onClick={close}>
				<X size={14} aria-hidden />
			</button>
		</div>,
		document.body
	);
};

/** The hint on a host that keeps a first-use record; nothing on one that does not. */
export const FirstHint: React.FC<FirstHintProps> = typeof useFirstUse === 'function' ? FirstHintOn : () => null;

/** The mode switch in the status bar (ModeSlider marks it). */
const MODE_SWITCH = '[data-rr-tour="mode-switch"]';

/**
 * The mode switch's hint: the first time the person comes to the switch in Builder (points at it, or tabs
 * to it), one line says what Coder is. Mounted once, beside the tour; the switch itself is not touched.
 */
export const ModeHint: React.FC = () => {
	const { mode } = useRocketMode();
	const anchor = useRef<HTMLElement | null>(null);
	const [reached, setReached] = useState(false);
	useEffect(() => {
		setReached(false);
		if (mode !== 'builder') return undefined;
		const onReach = (e: Event): void => {
			const el = e.target instanceof Element ? e.target.closest<HTMLElement>(MODE_SWITCH) : null;
			if (!el) return;
			anchor.current = el;
			setReached(true);
		};
		document.addEventListener('pointerover', onReach, true);
		document.addEventListener('focusin', onReach, true);
		return () => {
			document.removeEventListener('pointerover', onReach, true);
			document.removeEventListener('focusin', onReach, true);
		};
	}, [mode]);
	return <FirstHint id="mode" anchor={anchor} reached={reached} side="top" />;
};
