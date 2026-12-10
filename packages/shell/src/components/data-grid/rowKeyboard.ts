// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Keyboard-row rules for the DataGrid, kept free of the DOM and Tabulator so
 * they run under node:test.
 *
 * Tabulator 6.5.2 has no row focus: its Keybindings module only scrolls on
 * Page Up/Down and Home/End, and its arrow bindings dispatch events that no
 * registered module consumes. The DataGrid therefore moves focus between
 * row elements itself, using these rules: the keys of the ARIA grid pattern
 * at row level (Arrow Up/Down, Page Up/Down, Home/End, Ctrl+Home/End), Enter
 * to activate and Space to toggle selection.
 */

/** A key that moves the focused row. */
export type RowMoveKey = 'ArrowUp' | 'ArrowDown' | 'PageUp' | 'PageDown' | 'Home' | 'End';

/** What a key does on a focused row; null leaves the key to the browser. */
export type RowKeyAction = { kind: 'move'; key: RowMoveKey } | { kind: 'activate' } | { kind: 'toggle' } | null;

/** The parts of a keyboard event the rules read. */
export interface IRowKeyEvent {
	key: string;
	ctrlKey?: boolean;
	altKey?: boolean;
	metaKey?: boolean;
	shiftKey?: boolean;
}

/** A focused row as remembered across a re-render: its position and key. */
export interface IRowFocus {
	/** Position among the displayed rows. */
	index: number;
	/** The row's Tabulator index value (`id` by default); null or undefined when the row has none. */
	key: unknown;
	/** Position among all the grid's rows in display order, across pages; absent when unknown. */
	order?: number;
}

/**
 * Container attributes of a grid with keyboard rows. No `role`: Tabulator
 * sets role="grid" on every grid element itself, and a role React set would
 * be removed again (taking Tabulator's with it) once the props went away.
 */
export interface IKeyboardGridAttributes {
	'aria-label'?: string;
	'aria-multiselectable'?: true;
}

const MOVE_KEYS: readonly string[] = ['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End'];

/**
 * The grid container's ARIA attributes beyond Tabulator's role="grid".
 * Keyboard rows are opt-in: a grid with neither an activate handler nor
 * selection gets none.
 *
 * @param opts - Whether Enter activates, whether rows are selectable, and the grid's title.
 * @returns The attributes to spread on the container (empty for a plain grid).
 */
export function keyboardGridAttributes(opts: { activatable: boolean; selectable: boolean; label?: string }): IKeyboardGridAttributes {
	if (!opts.activatable && !opts.selectable) return {};
	return {
		...(opts.label !== undefined ? { 'aria-label': opts.label } : {}),
		...(opts.selectable ? { 'aria-multiselectable': true } : {}),
	};
}

/**
 * Classify a key press on a focused row.
 *
 * Alt, Meta and Shift combinations are never grid keys (Shift ranges are not
 * supported); Ctrl is accepted only with Home and End.
 *
 * @param event - The key and its modifiers.
 * @param opts - Whether Enter activates and Space toggles on this grid.
 * @returns The row action, or null.
 */
export function classifyRowKey(event: IRowKeyEvent, opts: { activatable: boolean; selectable: boolean }): RowKeyAction {
	if (event.altKey || event.metaKey || event.shiftKey) return null;
	if (MOVE_KEYS.includes(event.key)) {
		if (event.ctrlKey && event.key !== 'Home' && event.key !== 'End') return null;
		return { kind: 'move', key: event.key as RowMoveKey };
	}
	if (event.ctrlKey) return null;
	if (event.key === 'Enter') return opts.activatable ? { kind: 'activate' } : null;
	if (event.key === ' ') return opts.selectable ? { kind: 'toggle' } : null;
	return null;
}

/**
 * The row a move key lands on. Moves clamp at both ends (no wrap). With no
 * focused row (`current` below 0), End lands on the last row and every
 * other key on the first.
 *
 * @param key - The move key.
 * @param current - Index of the focused row, or -1 for none.
 * @param count - Number of displayed rows.
 * @param step - Rows per Page Up/Down; values below one count as one.
 * @returns The target index, or -1 when there are no rows.
 */
export function nextRowIndex(key: RowMoveKey, current: number, count: number, step: number): number {
	if (count <= 0) return -1;
	const last = count - 1;
	if (key === 'End') return last;
	if (current < 0 || key === 'Home') return 0;
	const from = Math.min(current, last);
	const page = Math.max(1, Math.floor(step));
	switch (key) {
		case 'ArrowUp':
			return Math.max(0, from - 1);
		case 'ArrowDown':
			return Math.min(last, from + 1);
		case 'PageUp':
			return Math.max(0, from - page);
		case 'PageDown':
			return Math.min(last, from + page);
	}
}

/**
 * Rows per Page Up/Down: the whole rows the viewport shows, at least one.
 *
 * @param viewportHeight - Height of the scrolling row area.
 * @param rowHeight - Height of one row.
 * @returns The page step.
 */
export function pageStep(viewportHeight: number, rowHeight: number): number {
	if (!(viewportHeight > 0) || !(rowHeight > 0)) return 1;
	return Math.max(1, Math.floor(viewportHeight / rowHeight));
}

/**
 * Where focus goes when the focused row is removed: the row that moved into
 * its place, or the new last row when it was last.
 *
 * @param removedIndex - Position the removed row held.
 * @param newCount - Number of rows left.
 * @returns The neighbour's index, or -1 when no rows are left.
 */
export function focusAfterRemoval(removedIndex: number, newCount: number): number {
	if (newCount <= 0) return -1;
	return Math.min(Math.max(0, removedIndex), newCount - 1);
}

/**
 * The row to refocus after a re-render: the same row when its key is still
 * displayed, otherwise its neighbour by position.
 *
 * @param prev - The focused row before the re-render.
 * @param keys - The displayed rows' keys after it.
 * @returns The index to focus, or -1 when no rows are left.
 */
export function resolveFocusIndex(prev: IRowFocus, keys: readonly unknown[]): number {
	if (prev.key != null) {
		const kept = keys.indexOf(prev.key);
		if (kept >= 0) return kept;
	}
	return focusAfterRemoval(prev.index, keys.length);
}

/**
 * The row to refocus after a redraw that may also have changed the page.
 * The same row when it is shown. When its keyed row is gone, the row now in
 * its place in the whole row order, else the row before, as long as that row
 * is shown: a removal on a later page can send the grid back a page, so the
 * neighbour is found in the whole order rather than on the page. While the
 * page shown is empty but rows remain, Tabulator is about to fall back a
 * page, so the answer is to wait for that render. Otherwise the neighbour by
 * position on the page shown.
 *
 * @param prev - The focused row before the redraw.
 * @param shownKeys - Keys of the rows shown after it (the current page).
 * @param allKeys - Keys of all the grid's rows after it, in display order, across pages.
 * @returns The index into the rows shown, -1 when no rows are left, or 'wait'.
 */
export function resolveRefocus(prev: IRowFocus, shownKeys: readonly unknown[], allKeys: readonly unknown[]): number | 'wait' {
	if (prev.key != null) {
		const kept = shownKeys.indexOf(prev.key);
		if (kept >= 0) return kept;
		if (prev.order !== undefined && prev.order >= 0 && allKeys.length > 0 && !allKeys.includes(prev.key)) {
			const neighbour = allKeys[Math.min(prev.order, allKeys.length - 1)];
			const shown = neighbour == null ? -1 : shownKeys.indexOf(neighbour);
			if (shown >= 0) return shown;
		}
	}
	if (shownKeys.length === 0 && allKeys.length > 0) return 'wait';
	return focusAfterRemoval(prev.index, shownKeys.length);
}

/**
 * The rows that stay selected after a data replace: those whose key was
 * selected before. Rows without a key cannot be matched and are dropped.
 *
 * @param selectedKeys - Keys of the rows selected before the replace.
 * @param keys - Keys of every row after it.
 * @returns Indexes into `keys`, in row order.
 */
export function retainedRowIndexes(selectedKeys: readonly unknown[], keys: readonly unknown[]): number[] {
	const wanted = new Set(selectedKeys.filter((key) => key != null));
	const kept: number[] = [];
	keys.forEach((key, index) => {
		if (key != null && wanted.has(key)) kept.push(index);
	});
	return kept;
}
