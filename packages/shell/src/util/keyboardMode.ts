// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// KEYBOARD MODE — focus rings only for people using the keyboard
// =============================================================================
//
// Sets `data-rr-kbd` on the document element when Tab or an arrow key is
// pressed, and clears it on the next pointer press. Styles draw focus rings
// under `[data-rr-kbd] .x:focus`, which older browsers read (no
// :focus-visible needed). The attribute sits on the document element, so it
// reaches menus and sheets drawn into <body>.

/** The attribute set while the keyboard is in use. */
export const KBD_ATTR = 'data-rr-kbd';

/** Keys that mean the person is moving focus with the keyboard. */
const NAV_KEYS = ['Tab', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'];

let installed = false;

/** Start tracking keyboard use. Safe to call any number of times; the listeners are added once. */
export function installKeyboardMode(): void {
	if (installed || typeof document === 'undefined' || typeof document.addEventListener !== 'function') return;
	installed = true;
	const root = document.documentElement;
	document.addEventListener(
		'keydown',
		(e) => {
			if (NAV_KEYS.indexOf(e.key) >= 0) root.setAttribute(KBD_ATTR, '');
		},
		true,
	);
	const clear = (): void => root.removeAttribute(KBD_ATTR);
	document.addEventListener('mousedown', clear, true);
	document.addEventListener('touchstart', clear, true);
}
