// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Toast: one short message at the bottom left, gone on its own.
 *
 * One toast at a time: a new one replaces the one showing. It goes after
 * 3200 ms, or 5000 ms when it carries an Open link; while the pointer is
 * over it or focus is inside it, it stays. No Undo, no close button, no
 * queue. Anything may call `showToast`; `ToastHost` is mounted once, by
 * the Desktop.
 */

import React, { useSyncExternalStore, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';

// =============================================================================
// TYPES
// =============================================================================

/** A link on the toast that opens what it is about. */
export interface ToastOpen {
	/** The link's words. */
	label: string;
	/** Called when the link is pressed. */
	onOpen: () => void;
}

/** The toast showing now. */
export interface ToastState {
	/** Bumped on every new toast, so the host draws a new one. */
	id: number;
	/** The message. */
	text: string;
	/** The Open link, if any. */
	open?: ToastOpen;
}

// =============================================================================
// THE STORE
// =============================================================================

/** How long a plain toast shows, in ms. */
export const TOAST_MS = 3200;
/** How long a toast with an Open link shows, in ms. */
export const TOAST_OPEN_MS = 5000;

let current: ToastState | null = null;
let nextId = 1;
let timer: ReturnType<typeof setTimeout> | null = null;
let held = false;
const listeners = new Set<() => void>();

/** Tells every subscriber the toast changed. */
function emit(): void {
	for (const fn of listeners) fn();
}

/** Stops the timer that would clear the toast. */
function stopTimer(): void {
	if (timer !== null) clearTimeout(timer);
	timer = null;
}

/** Starts the timer that clears the toast showing now (unless it is held). */
function startTimer(): void {
	stopTimer();
	if (!current || held) return;
	timer = setTimeout(clear, current.open ? TOAST_OPEN_MS : TOAST_MS);
}

/** Clears the toast showing now. */
function clear(): void {
	stopTimer();
	held = false;
	if (current === null) return;
	current = null;
	emit();
}

/**
 * Holds the toast while the pointer is over it or focus is inside it; on
 * release it gets its full time again.
 *
 * @param on - True to hold, false to release.
 */
function hold(on: boolean): void {
	held = on;
	if (on) stopTimer();
	else startTimer();
}

/**
 * Shows a toast, replacing the one showing.
 *
 * @param text - The message.
 * @param open - An Open link, if any.
 */
export function showToast(text: string, open?: ToastOpen): void {
	current = { id: nextId++, text, open };
	held = false;
	startTimer();
	emit();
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
};

// =============================================================================
// STYLES
// =============================================================================

const S: Record<string, CSSProperties> = {
	toast: {
		position: 'fixed',
		left: 24,
		bottom: 24,
		zIndex: 2000,
		maxWidth: 'calc(100vw - 48px)',
		boxSizing: 'border-box',
		padding: '10px 16px',
		borderRadius: 10,
		backgroundColor: 'var(--rr-text-primary)',
		color: 'var(--rr-bg-paper)',
		fontFamily: 'var(--rr-font-family)',
		fontSize: 13,
		lineHeight: 1.4,
		boxShadow: '0 8px 24px var(--rr-shadow-widget)',
	},
	open: {
		marginLeft: 12,
		padding: 0,
		border: 'none',
		background: 'none',
		color: 'inherit',
		font: 'inherit',
		fontWeight: 600,
		textDecoration: 'underline',
		cursor: 'pointer',
	},
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Draws the toast showing now into `document.body`. Mount it once. The
 * live region stays mounted while no toast shows, so a screen reader
 * hears each new message.
 *
 * @returns The live region, holding the toast when one is showing.
 */
export function ToastHost(): React.ReactElement | null {
	const toast = useSyncExternalStore(toastStore.subscribe, toastStore.get, () => null);
	if (typeof document === 'undefined') return null;
	const open = toast?.open;
	return createPortal(
		<div role="status" aria-live="polite">
			{toast && (
				<div
					key={toast.id}
					style={S.toast}
					onMouseEnter={() => hold(true)}
					onMouseLeave={() => hold(false)}
					onFocus={() => hold(true)}
					onBlur={(e) => {
						if (!e.currentTarget.contains(e.relatedTarget as Node | null)) hold(false);
					}}
				>
					{toast.text}
					{open && (
						<button
							type="button"
							style={S.open}
							onClick={() => {
								clear();
								open.onOpen();
							}}
						>
							{open.label}
						</button>
					)}
				</div>
			)}
		</div>,
		document.body,
	);
}
