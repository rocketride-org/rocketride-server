// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The DataGrid's keyboard-row handlers: the keydown dispatch and the row
 * focus kept across a redraw.
 *
 * They are written against the few row and element members they use, not
 * against Tabulator or the DOM, so node:test drives them with fake rows the
 * way DataGrid drives them with Tabulator's. DataGrid only gathers the
 * inputs (displayed rows, event target, active element) and wires the
 * handlers to Tabulator's events. The key rules themselves are in
 * rowKeyboard.ts.
 */

import { classifyRowKey, nextRowIndex, resolveFocusIndex } from './rowKeyboard';
import type { IRowFocus, IRowKeyEvent } from './rowKeyboard';

/** The parts of a Tabulator row component the handlers use. */
export interface IKeyRow {
	/** The row element; compared by identity only. */
	getElement(): unknown;
	/** The row's Tabulator index value (`id` by default). */
	getIndex(): unknown;
	getData(): unknown;
}

/** The row that last took focus: its position, key, rank and element. */
export type RememberedRowFocus = IRowFocus & { el: unknown };

/** What a key press on the grid sees. */
export interface IRowKeyContext<R extends IKeyRow> {
	/** The displayed rows (current page, filtered and sorted). */
	rows: readonly R[];
	/** The element the key was pressed on. */
	target: unknown;
	/** The target is a row element. */
	isRow: boolean;
	/** The target is the row holder, the grid's one tab stop. */
	isHolder: boolean;
	/** The row that last took focus, or null. */
	remembered: RememberedRowFocus | null;
	/** Enter activates rows. */
	activatable: boolean;
	/** Rows per Page Up/Down. */
	step: number;
}

/** What a key press does: focus or activate a displayed row (index -1: none). */
export type RowKeyDecision = { kind: 'focus' | 'activate'; index: number } | null;

/**
 * Decide what a key press on the grid does. Keys count only on a focused row
 * or on the row holder, never on a control inside a row. From the holder (the
 * grid's tab stop, so where focus lands when the user tabs back in), move
 * keys continue from the row focused last; Enter needs a focused row.
 *
 * @param event - The key and its modifiers.
 * @param ctx - The rows, the target and the grid's options.
 * @returns The decision, or null to leave the key to the browser.
 */
export function decideRowKey<R extends IKeyRow>(event: IRowKeyEvent, ctx: IRowKeyContext<R>): RowKeyDecision {
	if (!ctx.isRow && !ctx.isHolder) return null;
	const action = classifyRowKey(event, { activatable: ctx.activatable });
	if (!action) return null;
	let current = -1;
	if (ctx.isRow) {
		current = ctx.rows.findIndex((row) => row.getElement() === ctx.target);
		if (current < 0) return null;
	} else if (ctx.remembered) current = rememberedRowIndex(ctx.remembered, ctx.rows);
	if (action.kind === 'move') return { kind: 'focus', index: nextRowIndex(action.key, current, ctx.rows.length, ctx.step) };
	if (!ctx.isRow) return null;
	return { kind: action.kind, index: current };
}

/**
 * Run a key press: decide it, keep its default (scrolling, a click) when
 * the grid handles it, and focus or activate the row.
 *
 * @param event - The keyboard event.
 * @param ctx - The rows, the target and the grid's options.
 * @param effects - How to focus a row and what activating one does.
 * @returns The decision taken, or null.
 */
export function runRowKey<R extends IKeyRow>(event: IRowKeyEvent & { preventDefault(): void }, ctx: IRowKeyContext<R>, effects: { focus(row: R): void; activate(row: R): void }): RowKeyDecision {
	const decision = decideRowKey(event, ctx);
	if (!decision) return null;
	event.preventDefault();
	const row = ctx.rows[decision.index];
	if (!row) return decision;
	if (decision.kind === 'focus') effects.focus(row);
	else effects.activate(row);
	return decision;
}

/**
 * The remembered focus for an element that took focus.
 *
 * @param target - The element that took focus.
 * @param rows - The displayed rows.
 * @returns The row's focus, or null when the element is not a displayed row.
 */
export function rowFocusOf<R extends IKeyRow>(target: unknown, rows: readonly R[]): RememberedRowFocus | null {
	const index = rows.findIndex((row) => row.getElement() === target);
	if (index < 0) return null;
	const key = rows[index].getIndex();
	return { el: target, index, key, rank: rows.slice(0, index).filter((row) => row.getIndex() === key).length };
}

/**
 * Where the remembered row is now: the row itself when it is still displayed
 * (Tabulator keeps a row's element across a sort, a filter and another row's
 * removal, and only that tells apart rows that repeat an id), else the same
 * row by key or its neighbour (resolveFocusIndex).
 *
 * @param prev - The row that last took focus.
 * @param rows - The displayed rows.
 * @returns The index, or -1 when no rows are left.
 */
function rememberedRowIndex<R extends IKeyRow>(prev: RememberedRowFocus, rows: readonly R[]): number {
	const same = rows.findIndex((row) => row.getElement() === prev.el);
	if (same >= 0) return same;
	return resolveFocusIndex(
		prev,
		rows.map((row) => row.getIndex())
	);
}

/** How focusRow focuses a row. */
export interface IFocusRowOptions {
	/**
	 * Scroll the row into view first (default true). A key move scrolls; the
	 * focus keeper's refocus after a redraw does not, so a data update never
	 * moves the viewport of a user who scrolled away from the focused row.
	 */
	scroll?: boolean;
}

/**
 * Give a row DOM focus, scrolling it into view first unless `scroll` is
 * false. Rows are focusable but never tab stops (tabIndex -1).
 *
 * @param row - The row to focus.
 * @param options - Whether to scroll the row in.
 */
export function focusRow(row: { scrollTo(position: 'nearest', ifVisible: boolean): Promise<unknown>; getElement(): { tabIndex: number; focus(options?: { preventScroll?: boolean }): void } }, options: IFocusRowOptions = {}): void {
	const focus = (): void => {
		const el = row.getElement();
		el.tabIndex = -1;
		el.focus({ preventScroll: true });
	};
	if (options.scroll === false) focus();
	else void row.scrollTo('nearest', false).then(focus, () => undefined);
}

/** What the focus keeper reads from and does to the grid. */
export interface IRowFocusHost<R extends IKeyRow> {
	/** The row that last took focus. */
	remembered(): RememberedRowFocus | null;
	/** Whether an element has DOM focus. */
	hasFocus(el: unknown): boolean;
	/** Whether nothing has focus (it fell to the document body). */
	focusIsFree(): boolean;
	/** The displayed rows. */
	rows(): readonly R[];
	/** Focus a row; the keeper passes `{ scroll: false }`. */
	focusRow(row: R, options: IFocusRowOptions): void;
	focusHolder(): void;
	/** Whether a row element is still among the drawn rows. */
	isDrawn(el: unknown): boolean;
}

/**
 * Keep a focused row focused across redraws. A redraw detaches row elements,
 * so the focused row loses DOM focus on every data replace, sort, filter,
 * page turn or deleteRow. The keeper remembers it when processing or a render
 * starts and, once the outermost render completes, refocuses that row when
 * it is still displayed, else the same row by key or its neighbour
 * (rememberedRowIndex), or the row holder when no rows are left. It leaves
 * focus alone when it has moved elsewhere meanwhile, and it never scrolls:
 * the viewport stays where the user left it. Focused or not, the remembered
 * row is resolved the same way after every redraw, so the keys resume from
 * it however many redraws pass while focus is on the holder or elsewhere.
 *
 * Scrolling fires no render: the virtual renderer just drops the rows that
 * left its window, the focused one with them. `scrolled` then gives focus to
 * the row holder, where the keys resume from that row. The keeper cannot
 * tell that case from a user who had already left the row for the page
 * body, so the holder takes focus then too; it never takes it from another
 * element.
 *
 * @param host - The grid.
 * @returns Handlers for Tabulator's dataProcessing (capture), renderStarted, renderComplete and scrollVertical (scrolled).
 */
export function createRowFocusKeeper<R extends IKeyRow>(host: IRowFocusHost<R>): { capture(): void; renderStarted(): void; renderComplete(): void; scrolled(): void } {
	let depth = 0;
	let pending: RememberedRowFocus | null = null;
	const capture = (): void => {
		const focused = host.remembered();
		if (pending || !focused || !host.hasFocus(focused.el)) return;
		pending = focused;
	};
	return {
		capture,
		renderStarted: () => {
			depth++;
			capture();
		},
		renderComplete: () => {
			depth = Math.max(0, depth - 1);
			if (depth > 0) return;
			const prev = pending;
			pending = null;
			const focused = host.remembered();
			if (!focused) return;
			const rows = host.rows();
			const index = rememberedRowIndex(focused, rows);
			// Follow the remembered row through every redraw, also while the
			// holder has focus: its position and rank must be the current ones
			// when the next redraw replaces its element. A neighbour standing in
			// for a row that is gone does not replace what is remembered.
			if (index >= 0 && rows[index].getIndex() === focused.key) Object.assign(focused, rowFocusOf(rows[index].getElement(), rows));
			if (!prev || !host.focusIsFree()) return;
			if (index >= 0) {
				// Unscrolled, a row the virtual renderer has not drawn (the user
				// scrolled far away) cannot take focus; the holder then keeps
				// the keys, which resume from the remembered row.
				const row = rows[index];
				host.focusRow(row, { scroll: false });
				if (!host.hasFocus(row.getElement())) host.focusHolder();
			} else host.focusHolder();
		},
		scrolled: () => {
			const focused = host.remembered();
			if (focused && depth === 0 && !pending && host.focusIsFree() && !host.isDrawn(focused.el)) host.focusHolder();
		},
	};
}
