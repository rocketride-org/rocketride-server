// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// MENU KEYS: focus for the Desktop's small menus
// =============================================================================

import { useEffect, type KeyboardEvent, type RefObject } from 'react';

/** The items focus moves through: menu items that can be used. */
const ITEMS = '[role="menuitem"]:not([disabled]), [role="menuitemradio"]:not([disabled])';

/**
 * Arrow Up and Down, Home and End move focus through a menu's items.
 *
 * @param e - The key event on the menu.
 */
export function moveMenuFocus(e: KeyboardEvent<HTMLElement>): void {
	const items = Array.from(e.currentTarget.querySelectorAll<HTMLElement>(ITEMS));
	if (items.length === 0) return;
	const at = items.indexOf(document.activeElement as HTMLElement);
	let next = -1;
	if (e.key === 'ArrowDown') next = at < 0 ? 0 : (at + 1) % items.length;
	else if (e.key === 'ArrowUp') next = at < 0 ? items.length - 1 : (at - 1 + items.length) % items.length;
	else if (e.key === 'Home') next = 0;
	else if (e.key === 'End') next = items.length - 1;
	if (next < 0) return;
	e.preventDefault();
	items[next].focus();
}

/**
 * Focus goes to the first item when the menu opens (on the next tick: the
 * popup stays hidden until it is measured) and back to the button that
 * opened it when it closes.
 *
 * @param open - Whether the menu is open.
 * @param listRef - The menu.
 * @param anchorRef - The button, or an element holding it.
 */
export function useMenuFocus(open: boolean, listRef: RefObject<HTMLElement | null>, anchorRef: RefObject<HTMLElement | null>): void {
	useEffect(() => {
		if (!open) return;
		const tick = setTimeout(() => listRef.current?.querySelector<HTMLElement>(ITEMS)?.focus(), 0);
		const anchor = anchorRef.current;
		return () => {
			clearTimeout(tick);
			if (anchor?.isConnected) (anchor.tagName === 'BUTTON' ? anchor : (anchor.querySelector<HTMLElement>('button') ?? anchor)).focus();
		};
	}, [open, listRef, anchorRef]);
}
