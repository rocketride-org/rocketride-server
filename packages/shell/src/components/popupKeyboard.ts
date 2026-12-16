// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Menu key rules for AnchoredPopup, kept free of the DOM so they run under
 * node:test.
 */

/** A key that moves focus between a popup's items. */
export type MenuMoveKey = 'ArrowUp' | 'ArrowDown' | 'Home' | 'End';

/** Whether a key is one of the move keys. */
export const isMenuMoveKey = (key: string): key is MenuMoveKey => key === 'ArrowUp' || key === 'ArrowDown' || key === 'Home' || key === 'End';

/**
 * The item a move key focuses next, wrapping at both ends and skipping the
 * disabled. With no item focused, Down and Home go to the first enabled item,
 * Up and End to the last.
 *
 * @param key - The move key.
 * @param current - Position of the focused item, or -1 when none is focused.
 * @param enabled - Whether each item, in order, is enabled.
 * @returns The position to focus, or -1 when no item is enabled.
 */
export function nextEnabledIndex(key: MenuMoveKey, current: number, enabled: readonly boolean[]): number {
	const count = enabled.length;
	const step = key === 'ArrowUp' || key === 'End' ? -1 : 1;
	// Start just outside the list so the first step lands on an end.
	let at = current;
	if (key === 'Home' || (current < 0 && step === 1)) at = -1;
	else if (key === 'End' || current < 0) at = count;
	for (let tried = 0; tried < count; tried++) {
		at = (at + step + count) % count;
		if (enabled[at]) return at;
	}
	return -1;
}
