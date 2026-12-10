// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The DataGrid's keyboard-row handlers: the keydown dispatch, the row focus
 * kept across a redraw and the selection kept and reported across a data
 * replace.
 *
 * They are written against the few row and element members they use, not
 * against Tabulator or the DOM, so node:test drives them with fake rows the
 * way DataGrid drives them with Tabulator's. DataGrid only gathers the
 * inputs (displayed rows, event target, active element) and wires the
 * handlers to Tabulator's events. The key rules themselves are in
 * rowKeyboard.ts.
 */

import { classifyRowKey, nextRowIndex, resolveFocusIndex, resolveRefocus, retainedRowIndexes } from './rowKeyboard';
import type { IRowFocus, IRowKeyEvent } from './rowKeyboard';

/** The parts of a Tabulator row component the handlers use. */
export interface IKeyRow {
	/** The row element; compared by identity only. */
	getElement(): unknown;
	/** The row's Tabulator index value (`id` by default). */
	getIndex(): unknown;
	getData(): unknown;
	toggleSelect(): void;
}

/** The row that last took focus: its position, key and element. */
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
	/** Space toggles selection. */
	selectable: boolean;
	/** Rows per Page Up/Down. */
	step: number;
}

/** What a key press does: focus, activate or toggle a displayed row (index -1: none). */
export type RowKeyDecision = { kind: 'focus' | 'activate' | 'toggle'; index: number } | null;

/**
 * Decide what a key press on the grid does. Keys count only on a focused row
 * or on the row holder, never on a control inside a row. From the holder (the
 * grid's tab stop, so where focus lands when the user tabs back in), move
 * keys continue from the row focused last; Enter and Space need a focused
 * row.
 *
 * @param event - The key and its modifiers.
 * @param ctx - The rows, the target and the grid's options.
 * @returns The decision, or null to leave the key to the browser.
 */
export function decideRowKey<R extends IKeyRow>(event: IRowKeyEvent, ctx: IRowKeyContext<R>): RowKeyDecision {
	if (!ctx.isRow && !ctx.isHolder) return null;
	const action = classifyRowKey(event, { activatable: ctx.activatable, selectable: ctx.selectable });
	if (!action) return null;
	let current = -1;
	if (ctx.isRow) {
		current = ctx.rows.findIndex((row) => row.getElement() === ctx.target);
		if (current < 0) return null;
	} else if (ctx.remembered) {
		current = resolveFocusIndex(
			ctx.remembered,
			ctx.rows.map((row) => row.getIndex())
		);
	}
	if (action.kind === 'move') return { kind: 'focus', index: nextRowIndex(action.key, current, ctx.rows.length, ctx.step) };
	if (!ctx.isRow) return null;
	return { kind: action.kind, index: current };
}

/**
 * Run a key press: decide it, keep its default (scrolling, a click) when
 * the grid handles it, and focus, activate or toggle the row.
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
	else if (decision.kind === 'activate') effects.activate(row);
	else row.toggleSelect();
	return decision;
}

/**
 * The remembered focus for an element that took focus.
 *
 * @param target - The element that took focus.
 * @param rows - The displayed rows.
 * @param all - All the grid's rows in display order, across pages.
 * @returns The row's focus, or null when the element is not a displayed row.
 */
export function rowFocusOf<R extends IKeyRow>(target: unknown, rows: readonly R[], all: readonly R[]): RememberedRowFocus | null {
	const index = rows.findIndex((row) => row.getElement() === target);
	return index < 0 ? null : { el: target, index, key: rows[index].getIndex(), order: all.indexOf(rows[index]) };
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
	/** All the grid's rows in display order, across pages. */
	activeRows(): readonly R[];
	/** Focus a row; the keeper passes `{ scroll: false }`. */
	focusRow(row: R, options: IFocusRowOptions): void;
	focusHolder(): void;
}

/**
 * Keep a focused row focused across redraws. A redraw detaches row elements,
 * so the focused row loses DOM focus on every data replace, sort, filter,
 * page turn or deleteRow. The keeper remembers it when processing or a render
 * starts and, once the outermost render completes, refocuses the same row by
 * key or its neighbour (resolveRefocus), or the row holder when no rows are
 * left. When that render shows an empty page while rows remain (deleteRow of
 * the last page's only row, before Tabulator falls back a page), it waits
 * for the next render, once. It leaves focus alone when it has moved
 * elsewhere meanwhile, and it never scrolls: the viewport stays where the
 * user left it.
 *
 * @param host - The grid.
 * @returns Handlers for Tabulator's dataProcessing (capture), renderStarted and renderComplete.
 */
export function createRowFocusKeeper<R extends IKeyRow>(host: IRowFocusHost<R>): { capture(): void; renderStarted(): void; renderComplete(): void } {
	let depth = 0;
	let pending: IRowFocus | null = null;
	let waited = false;
	const capture = (): void => {
		const focused = host.remembered();
		if (pending || !focused || !host.hasFocus(focused.el)) return;
		// The order now, while the row is still listed; deleteRow unlists it
		// before its render starts, so the order from its focus stands in.
		const order = host.activeRows().findIndex((row) => row.getElement() === focused.el);
		pending = { index: focused.index, key: focused.key, order: order >= 0 ? order : focused.order };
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
			if (!prev || !host.focusIsFree()) {
				waited = false;
				return;
			}
			const rows = host.rows();
			const index = resolveRefocus(
				prev,
				rows.map((row) => row.getIndex()),
				host.activeRows().map((row) => row.getIndex())
			);
			if (index === 'wait' && !waited) {
				waited = true;
				pending = prev;
				return;
			}
			waited = false;
			if (index !== 'wait' && index >= 0) {
				// Unscrolled, a row the virtual renderer has not drawn (the user
				// scrolled far away) cannot take focus; the holder then keeps
				// the keys, which resume from the remembered row.
				const row = rows[index];
				host.focusRow(row, { scroll: false });
				if (!host.hasFocus(row.getElement())) host.focusHolder();
			} else host.focusHolder();
		},
	};
}

/** What the selection sync reads from and does to the grid. */
export interface ISelectionHost<R extends IKeyRow> {
	selectedRows(): readonly R[];
	/** Every row of the table, not only the displayed ones. */
	allRows(): readonly R[];
	/** Select rows (Tabulator fires its selection-changed event from inside). */
	select(rows: R[]): void;
	/** Report the selected rows to the caller. */
	report(selected: readonly R[]): void;
}

/**
 * Keep and report the selection. Tabulator drops the whole selection when the
 * rows are replaced (setData, replaceData, a remote page or refetch), and
 * deleteRow deselects silently. The sync re-selects the rows whose key
 * survived a replace and reports once, only when the selected set changed. A
 * remote page turn is a replace too, so a selection on the old page is
 * reported empty and is not restored on return.
 *
 * @param host - The grid.
 * @returns Handlers for Tabulator's rowSelectionChanged, dataProcessing, dataProcessed and rowDeleted.
 */
export function createSelectionSync<R extends IKeyRow>(host: ISelectionHost<R>): { selectionChanged(): void; dataProcessing(): void; dataProcessed(): void; rowDeleted(): void } {
	let replacedKeys: unknown[] | null = null;
	let reportedCount = 0;
	const report = (): void => {
		const selected = host.selectedRows();
		reportedCount = selected.length;
		host.report(selected);
	};
	return {
		selectionChanged: () => {
			if (replacedKeys === null) report();
		},
		dataProcessing: () => {
			replacedKeys = host.selectedRows().map((row) => row.getIndex());
		},
		dataProcessed: () => {
			const prevKeys = replacedKeys ?? [];
			let kept = 0;
			if (prevKeys.length > 0) {
				const rows = host.allRows();
				const keep = retainedRowIndexes(
					prevKeys,
					rows.map((row) => row.getIndex())
				).map((i) => rows[i]);
				if (keep.length > 0) host.select(keep);
				kept = keep.length;
			}
			replacedKeys = null;
			if (kept !== prevKeys.length) report();
		},
		rowDeleted: () => {
			if (host.selectedRows().length !== reportedCount) report();
		},
	};
}

/**
 * A rowFormatter for selectable grids: rows carry aria-selected from their
 * first render (rowSelected / rowDeselected keep it current), then the
 * caller's rowFormatter runs.
 *
 * @param caller - The rowFormatter from `options`, if any.
 * @returns The formatter.
 */
export function selectableRowFormatter<R extends { getElement(): { setAttribute(name: string, value: string): void }; isSelected(): boolean }>(caller: ((row: R) => unknown) | undefined): (row: R) => void {
	return (row) => {
		row.getElement().setAttribute('aria-selected', String(row.isSelected()));
		caller?.(row);
	};
}
