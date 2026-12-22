// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Toast: one short message at the bottom left, gone on its own.
 *
 * One toast at a time: a new one replaces the one showing. A plain toast
 * goes after 3.2 seconds, one with a button after 5; while the pointer is
 * over it or focus is inside it, it stays. No Undo, no close button, no
 * queue. Anything may call `showToast`.
 *
 * `ToastHost` draws it. Several hosts may be mounted (a host's frame and
 * the Desktop inside it); only the first one rendered draws, the others
 * render nothing, so a frame mounts its host before its contents.
 */

import React, { useEffect, useLayoutEffect, useState, useSyncExternalStore, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import { installKeyboardMode } from '../../util/keyboardMode';

// =============================================================================
// TYPES
// =============================================================================

/** A toast's one button. */
export interface ToastAction {
	/** The button's words, e.g. "Open". */
	label: string;
	/** Runs on press; the toast closes first. */
	onAction(): void;
}

/** The toast showing now. */
export interface ToastState {
	/** Bumped on every new toast, so the host draws a new one. */
	id: number;
	/** The message. */
	text: string;
	/** The button, when it has one. */
	action?: ToastAction;
	/** True while it fades out. */
	leaving?: boolean;
}

// =============================================================================
// THE STORE
// =============================================================================

/** How long a plain toast shows, in ms. */
export const TOAST_MS = 3200;

/** How long a toast with a button shows, in ms. */
export const TOAST_ACTION_MS = 5000;

/** The fade out, in ms. */
const FADE_MS = 200;

let current: ToastState | null = null;
let nextId = 1;
let timer: ReturnType<typeof setTimeout> | null = null;
/** Time left on the toast showing, and when its timer last started. */
let left = 0;
let since = 0;
let hovered = false;
let focused = false;
const listeners = new Set<() => void>();

/** Tells every subscriber the toast changed. */
function emit(): void {
	for (const fn of [...listeners]) fn();
}

/** Stops the timer that would end the toast. */
function stopTimer(): void {
	if (timer !== null) clearTimeout(timer);
	timer = null;
}

/** Starts the timer for the time left (unless the toast is held). */
function startTimer(): void {
	stopTimer();
	if (!current || current.leaving || hovered || focused) return;
	since = Date.now();
	timer = setTimeout(fadeOut, left);
}

/** Fades the toast out, then clears it. */
function fadeOut(): void {
	stopTimer();
	if (!current) return;
	const id = current.id;
	current = { ...current, leaving: true };
	emit();
	timer = setTimeout(() => {
		if (current?.id === id) clear();
	}, FADE_MS);
}

/** Clears the toast showing now, at once. */
function clear(): void {
	stopTimer();
	hovered = false;
	focused = false;
	if (current === null) return;
	current = null;
	emit();
}

/**
 * Holds the toast while the pointer is over it or focus is inside it; on
 * release it gets the rest of its time.
 *
 * @param why - What changed: the pointer or focus.
 * @param on - True when it starts, false when it ends.
 */
function hold(why: 'pointer' | 'focus', on: boolean): void {
	if (!current || current.leaving) return;
	const wasHeld = hovered || focused;
	if (why === 'pointer') hovered = on;
	else focused = on;
	const held = hovered || focused;
	if (held && !wasHeld && timer !== null) {
		stopTimer();
		left = Math.max(0, left - (Date.now() - since));
	} else if (!held && wasHeld) {
		startTimer();
	}
}

/**
 * Shows a toast, replacing the one showing.
 *
 * @param text - The message.
 * @param action - Its one button, if any (5 seconds instead of 3.2).
 */
export function showToast(text: string, action?: ToastAction): void {
	current = action ? { id: nextId++, text, action } : { id: nextId++, text };
	hovered = false;
	focused = false;
	left = action ? TOAST_ACTION_MS : TOAST_MS;
	startTimer();
	emit();
}

/**
 * Runs the toast's button: the toast closes, then the action runs.
 *
 * @param id - The toast the button belongs to.
 */
function runAction(id: number): void {
	const toast = current;
	if (!toast || toast.id !== id || !toast.action) return;
	clear();
	toast.action.onAction();
}

/** The toast store, read by `ToastHost` and by tests. */
export const toastStore = {
	/** The toast showing now, or null. */
	get: (): ToastState | null => current,
	/**
	 * Calls `fn` whenever the toast changes.
	 *
	 * @param fn - The listener.
	 * @returns The unsubscribe function.
	 */
	subscribe: (fn: () => void): (() => void) => {
		listeners.add(fn);
		return () => {
			listeners.delete(fn);
		};
	},
	/** Clears the toast showing now. */
	clear,
	/** The pointer or focus holds the toast, or lets it go. */
	hold,
	/** Presses the toast's button. */
	runAction,
};

// =============================================================================
// ONE HOST DRAWS
// =============================================================================

/** Render-order numbers handed to hosts. */
let hostSeq = 0;
/** The mounted hosts, by render-order number. */
const hosts = new Set<number>();
const hostListeners = new Set<() => void>();

/** Tells every host which one draws. */
function hostsChanged(): void {
	for (const fn of [...hostListeners]) fn();
}

/**
 * Whether a host is the one that draws: the mounted host rendered first.
 *
 * @param seq - The host's render-order number.
 * @returns True for the drawing host.
 */
function isDrawingHost(seq: number): boolean {
	let first = Infinity;
	for (const s of hosts) first = Math.min(first, s);
	return first === seq;
}

// =============================================================================
// STYLES
// =============================================================================

const SHEET_ID = 'rr-dk-toast-css';

/** The toast's look; the --k-* colours come from the Desktop's colour set. */
const CSS = [
	'.rr-dk-toast{position:fixed;left:24px;bottom:24px;z-index:2000;display:flex;align-items:center;box-sizing:border-box;padding:10px 16px;border-radius:10px;',
	'background:var(--k-ink,#0a0a0a);color:var(--k-on-ink,#f0efe9);font-family:var(--rr-font-family);font-size:13px;font-weight:400;line-height:1.5;',
	'box-shadow:var(--k-lift-lg,0 2px 6px rgba(10,10,10,.08),0 24px 60px rgba(10,10,10,.18));overflow-wrap:anywhere;word-break:break-word;',
	'-webkit-animation:rr-dk-toast-in .24s cubic-bezier(.2,.8,.2,1) both;animation:rr-dk-toast-in .24s cubic-bezier(.2,.8,.2,1) both;transition:opacity .2s}',
	'.rr-dk-toast>span{min-width:0}',
	'.rr-dk-toast.is-out{opacity:0}',
	'.rr-dk-toast.is-hidden{opacity:0;pointer-events:none;transition:opacity .15s}',
	'.rr-dk-toast-act{flex:none;margin:0 -4px 0 16px;padding:4px;border:0;border-radius:4px;background:none;color:inherit;font-family:inherit;font-size:13px;font-weight:600;line-height:1;white-space:nowrap;cursor:pointer;text-decoration:none}',
	'.rr-dk-toast-act:focus{outline:none}',
	'[data-rr-kbd] .rr-dk-toast-act:focus{outline:2px solid currentColor;outline-offset:2px}',
	'@-webkit-keyframes rr-dk-toast-in{from{opacity:0;-webkit-transform:translateY(8px)}}',
	'@keyframes rr-dk-toast-in{from{opacity:0;transform:translateY(8px)}}',
	'@media (max-width:600px){.rr-dk-toast{left:16px;right:16px;bottom:calc(78px + env(safe-area-inset-bottom,0px));max-width:none!important;justify-content:space-between}',
	'.rr-dk-toast-act{min-width:44px;min-height:44px;margin:-8px -10px -8px 16px;padding:0 10px}}',
	'@media (prefers-reduced-motion:reduce){.rr-dk-toast{-webkit-animation:none;animation:none;transition:none}}',
].join('');

/** Injects the toast's stylesheet once per document. */
function injectSheet(): void {
	if (typeof document === 'undefined' || document.getElementById(SHEET_ID)) return;
	const el = document.createElement('style');
	el.id = SHEET_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

/**
 * The widest a toast may be on a computer: 440px, or half the window less
 * 120px when that is narrower (clear of the pill in the middle).
 *
 * @param width - The window's width.
 * @returns The width in px.
 */
export function toastMaxWidth(width: number): number {
	return Math.max(160, Math.min(440, width / 2 - 120));
}

/**
 * The window's width, followed.
 *
 * @returns The width in px.
 */
function useWindowWidth(): number {
	const [width, setWidth] = useState(() => (typeof window === 'undefined' ? 1440 : window.innerWidth));
	useEffect(() => {
		const on = () => setWidth(window.innerWidth);
		window.addEventListener('resize', on);
		return () => window.removeEventListener('resize', on);
	}, []);
	return width;
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link ToastHost}. */
export interface ToastHostProps {
	/** True while the host has a sheet open: the toast fades out under it. */
	hidden?: boolean;
}

/**
 * Draws the toast showing now into `document.body`. The live region stays
 * mounted while no toast shows, so a screen reader hears each new message.
 * When several hosts are mounted, only the one rendered first draws.
 *
 * @param props - {@link ToastHostProps}.
 * @returns The live region, holding the toast when one is showing.
 */
export function ToastHost({ hidden = false }: ToastHostProps = {}): React.ReactElement | null {
	const [seq] = useState(() => ++hostSeq);
	const toast = useSyncExternalStore(toastStore.subscribe, toastStore.get, () => null);
	const drawing = useSyncExternalStore(
		(fn) => {
			hostListeners.add(fn);
			return () => {
				hostListeners.delete(fn);
			};
		},
		() => isDrawingHost(seq),
		() => false,
	);
	const width = useWindowWidth();

	useLayoutEffect(() => {
		hosts.add(seq);
		hostsChanged();
		return () => {
			hosts.delete(seq);
			hostsChanged();
		};
	}, [seq]);

	useEffect(() => {
		injectSheet();
		installKeyboardMode();
	}, []);

	if (typeof document === 'undefined' || !drawing) return null;
	const cls = `rr-dk-toast${toast?.leaving ? ' is-out' : ''}${hidden ? ' is-hidden' : ''}`;
	const style: CSSProperties = { maxWidth: toastMaxWidth(width) };
	return createPortal(
		<div role="status" aria-live="polite">
			{toast && (
				<div
					key={toast.id}
					className={cls}
					style={style}
					onMouseEnter={() => hold('pointer', true)}
					onMouseLeave={() => hold('pointer', false)}
					onFocus={() => hold('focus', true)}
					onBlur={() => hold('focus', false)}
				>
					<span>{toast.text}</span>
					{toast.action && (
						<button type="button" className="rr-dk-toast-act" onClick={() => runAction(toast.id)}>
							{toast.action.label}
						</button>
					)}
				</div>
			)}
		</div>,
		document.body,
	);
}
