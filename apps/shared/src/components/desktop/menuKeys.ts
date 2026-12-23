// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// MENU KEYS: focus for the Desktop's small menus
// =============================================================================

import { useCallback, useEffect, type KeyboardEvent, type RefObject } from 'react';

/** The items focus moves through: menu items that can be used. */
const ITEMS = 'button:not([disabled])';

/**
 * Arrow Up and Down (wrapping), Home and End move focus through a menu's items.
 *
 * @param e - The key event on the menu.
 */
export function moveMenuFocus(e: KeyboardEvent<HTMLElement>): void {
	const items = Array.from(e.currentTarget.querySelectorAll<HTMLElement>(ITEMS));
	if (items.length === 0) return;
	const at = items.indexOf(document.activeElement as HTMLElement);
	let next = -1;
	if (e.key === 'ArrowDown') next = at < 0 ? 0 : (at + 1) % items.length;
	else if (e.key === 'ArrowUp') next = at <= 0 ? items.length - 1 : at - 1;
	else if (e.key === 'Home') next = 0;
	else if (e.key === 'End') next = items.length - 1;
	if (next < 0) return;
	e.preventDefault();
	e.stopPropagation();
	items[next].focus();
}

/**
 * Focuses the first item of a menu, or the menu itself (so the arrows still work) when it was opened by pointer.
 *
 * @param list - The menu.
 * @param byKey - Whether it was opened from the keyboard.
 */
export function focusMenu(list: HTMLElement | null, byKey: boolean): void {
	if (!list) return;
	const first = byKey ? list.querySelector<HTMLElement>(ITEMS) : null;
	(first ?? list).focus();
}

/**
 * The button that opened a menu: the anchor itself, or the first button inside it.
 *
 * @param anchor - The anchor.
 * @returns The element to give focus back to.
 */
function opener(anchor: HTMLElement): HTMLElement {
	return anchor.tagName === 'BUTTON' ? anchor : (anchor.querySelector<HTMLElement>('button') ?? anchor);
}

/**
 * Focus for a Desktop menu: on open it goes to the first item (from the
 * keyboard) or to the menu (by pointer, on the next tick: the popup stays
 * hidden until it is measured). On close it goes back to what opened the
 * menu, but only when it was inside the menu or has dropped to the page.
 * Tab closes the menu and goes on from the opener.
 *
 * @param open - Whether the menu is open.
 * @param listRef - The menu.
 * @param anchorRef - The button, or an element holding it.
 * @param onClose - Closes the menu.
 * @param byKey - Whether it was opened from the keyboard (default true).
 * @returns The menu's key handler.
 */
export function useMenuFocus(
	open: boolean,
	listRef: RefObject<HTMLElement | null>,
	anchorRef: RefObject<HTMLElement | null>,
	onClose?: () => void,
	byKey = true,
): (e: KeyboardEvent<HTMLElement>) => void {
	useEffect(() => {
		if (!open) return;
		let list: HTMLElement | null = null;
		const tick = setTimeout(() => {
			list = listRef.current;
			focusMenu(list, byKey);
		}, 0);
		const anchor = anchorRef.current;
		return () => {
			clearTimeout(tick);
			const active = document.activeElement;
			const lost = !active || active === document.body || !!list?.contains(active);
			if (lost && anchor?.isConnected) opener(anchor).focus();
		};
		// byKey is read once, as the menu opens
	}, [open, listRef, anchorRef]);

	return useCallback(
		(e: KeyboardEvent<HTMLElement>) => {
			if (e.key === 'Tab') {
				// Close, then let Tab go on from the opener
				const anchor = anchorRef.current;
				if (anchor?.isConnected) opener(anchor).focus();
				onClose?.();
				return;
			}
			moveMenuFocus(e);
		},
		[anchorRef, onClose],
	);
}
