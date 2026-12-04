// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * useRowKeyboard — the DataGrid's keyboard rows and row selection, wired to
 * its Tabulator instance and container element.
 *
 * DataGrid calls the hook once per render and uses what it returns at three
 * places: `wire` after it builds the Tabulator instance, `rowClicked` from
 * its rowClick handler, and `containerProps` on the grid element. The
 * handlers themselves are in rowKeyboardWiring.ts and the key rules in
 * rowKeyboard.ts; this module only gathers their inputs from Tabulator and
 * the DOM.
 */

import { useEffect, useRef, type FocusEvent as ReactFocusEvent, type KeyboardEvent as ReactKeyboardEvent, type MutableRefObject, type RefObject } from 'react';
import type { RowComponent, RowRangeLookup, Tabulator } from 'tabulator-tables';
import { keyboardGridAttributes, pageStep } from './rowKeyboard';
import type { IKeyboardGridAttributes } from './rowKeyboard';
import { createRowFocusKeeper, createSelectionSync, focusRow, rowFocusOf, runRowKey, selectableRowFormatter } from './rowKeyboardWiring';
import type { IRowKeyContext, RememberedRowFocus } from './rowKeyboardWiring';

/** What the hook reads from the DataGrid. */
export interface IRowKeyboardOptions<Row> {
	/** The grid element. */
	containerRef: RefObject<HTMLDivElement>;
	/** The current Tabulator instance. */
	tableRef: MutableRefObject<Tabulator | null>;
	/** Whether the instance has fired tableBuilt. */
	builtRef: MutableRefObject<boolean>;
	/** The DataGrid's rebuild counter. */
	epoch: number;
	/** The grid's title, its accessible name. */
	title?: string;
	onRowActivate?: (row: Row) => void;
	selectable: boolean;
	onSelectionChange?: (rows: Row[]) => void;
}

/** What the DataGrid uses from the hook. */
export interface IRowKeyboard {
	/** Attributes and handlers for the grid element (none for a plain grid). */
	containerProps: IKeyboardGridAttributes & { onKeyDown?: (e: ReactKeyboardEvent<HTMLDivElement>) => void; onFocus?: (e: ReactFocusEvent<HTMLDivElement>) => void };
	/** Wire a newly built Tabulator instance; reads `selectable` as of this render. */
	wire(table: Tabulator): void;
	/** A row click outside action buttons: toggle selection and focus the row. */
	rowClicked(row: RowComponent): void;
}

/**
 * The displayed rows: the current page, filtered and sorted. Tabulator's
 * getRows accepts 'display' at runtime; @types 6.2.11 omits it.
 *
 * @param table - The grid's Tabulator instance.
 * @returns The displayed row components.
 */
function displayRows(table: Tabulator): RowComponent[] {
	return table.getRows('display' as RowRangeLookup);
}

/**
 * What a key press on the grid sees, for the keyboard-row dispatch.
 *
 * @param table - The grid's Tabulator instance.
 * @param container - The grid element.
 * @param target - The element the key was pressed on.
 * @param remembered - The row that last took focus.
 * @param opts - Whether Enter activates and Space toggles.
 * @returns The context, or null when the target is neither a row nor the row holder.
 */
function rowKeyContext(table: Tabulator, container: HTMLElement, target: HTMLElement, remembered: RememberedRowFocus | null, opts: { activatable: boolean; selectable: boolean }): IRowKeyContext<RowComponent> | null {
	const holder = container.querySelector<HTMLElement>(':scope > .tabulator-tableholder');
	const isRow = target.classList.contains('tabulator-row');
	if (!isRow && target !== holder) return null;
	const rows = displayRows(table);
	const rowHeight = (isRow ? target : rows[0]?.getElement())?.offsetHeight ?? 0;
	return { rows, target, isRow, isHolder: !isRow, remembered, ...opts, step: pageStep(holder?.clientHeight ?? 0, rowHeight) };
}

/**
 * The Tabulator options a grid needs for selection, spread after the
 * caller's `options`: selectable rows carry aria-selected from their first
 * render (the rowSelected / rowDeselected handlers keep it current), and a
 * caller's rowFormatter still runs.
 *
 * @param selectable - Whether rows are selectable.
 * @param callerFormatter - The rowFormatter from `options`, if any.
 * @returns The options to spread (empty for a grid without selection).
 */
export function rowSelectionOptions(selectable: boolean, callerFormatter: ((row: RowComponent) => unknown) | undefined): { rowFormatter?: (row: RowComponent) => void } {
	return selectable ? { rowFormatter: selectableRowFormatter<RowComponent>(callerFormatter) } : {};
}

/**
 * Keyboard rows and row selection for a DataGrid. Opt-in: a grid with
 * neither `onRowActivate` nor `selectable` gets no attributes or handlers.
 *
 * @param opts - The grid's refs and keyboard props.
 * @returns The container props, the instance wiring and the row-click step.
 */
export function useRowKeyboard<Row>(opts: IRowKeyboardOptions<Row>): IRowKeyboard {
	const { containerRef, tableRef, builtRef, epoch, title, onRowActivate, selectable, onSelectionChange } = opts;
	const rowActivateRef = useRef(onRowActivate);
	rowActivateRef.current = onRowActivate;
	const selectionChangeRef = useRef(onSelectionChange);
	selectionChangeRef.current = onSelectionChange;
	// `selectable` as the current instance was built with it.
	const selectableBuiltRef = useRef(selectable);
	// The row that last took focus.
	const rowFocusRef = useRef<RememberedRowFocus | null>(null);
	const keyboardRows = onRowActivate !== undefined || selectable;

	// Focus ring and selected-row styles, via classList: the grid element's
	// className prop stays constant (Tabulator owns its classes).
	useEffect(() => {
		containerRef.current?.classList.toggle('rr-grid--keyboard', keyboardRows);
	}, [containerRef, keyboardRows, epoch]);

	/** Remember the row that took focus, for refocusing after a redraw. */
	const handleRowFocus = (e: ReactFocusEvent<HTMLDivElement>): void => {
		const table = tableRef.current;
		const target = e.target as HTMLElement;
		if (!table || !target.classList.contains('tabulator-row')) return;
		rowFocusRef.current = rowFocusOf(target, displayRows(table), table.getRows('active')) ?? rowFocusRef.current;
	};

	/** Row keys on a focused row or the row holder. */
	const handleRowKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>): void => {
		const table = tableRef.current;
		const container = containerRef.current;
		if (!table || !container || !builtRef.current) return;
		const ctx = rowKeyContext(table, container, e.target as HTMLElement, rowFocusRef.current, { activatable: rowActivateRef.current !== undefined, selectable: selectableBuiltRef.current });
		if (ctx) runRowKey<RowComponent>(e, ctx, { focus: (row) => focusRow(row), activate: (row) => rowActivateRef.current?.(row.getData() as Row) });
	};

	/**
	 * Refocus the focused row (or its neighbour) after a redraw detaches it,
	 * and keep and report the selection across data replaces.
	 *
	 * @param table - The newly built instance.
	 */
	const wire = (table: Tabulator): void => {
		selectableBuiltRef.current = selectable;
		rowFocusRef.current = null;
		const focusKeeper = createRowFocusKeeper<RowComponent>({
			remembered: () => rowFocusRef.current,
			hasFocus: (el) => document.activeElement === el,
			focusIsFree: () => !document.activeElement || document.activeElement === document.body,
			rows: () => displayRows(table),
			activeRows: () => table.getRows('active'),
			focusRow,
			focusHolder: () => containerRef.current?.querySelector<HTMLElement>(':scope > .tabulator-tableholder')?.focus({ preventScroll: true }),
		});
		table.on('dataProcessing', focusKeeper.capture);
		table.on('renderStarted', focusKeeper.renderStarted);
		table.on('renderComplete', focusKeeper.renderComplete);
		if (!selectable) return;
		const selection = createSelectionSync<RowComponent>({
			selectedRows: () => table.getSelectedRows(),
			allRows: () => table.getRows(),
			select: (rows) => table.selectRow(rows),
			report: (rows) => selectionChangeRef.current?.(rows.map((r) => r.getData() as Row)),
		});
		table.on('rowSelectionChanged', selection.selectionChanged);
		table.on('dataProcessing', selection.dataProcessing);
		table.on('dataProcessed', selection.dataProcessed);
		table.on('rowDeleted', selection.rowDeleted);
		table.on('rowSelected', (row) => row.getElement().setAttribute('aria-selected', 'true'));
		table.on('rowDeselected', (row) => row.getElement().setAttribute('aria-selected', 'false'));
	};

	/**
	 * Toggle the clicked row's selection, and make it the focused row unless
	 * the click focused a control inside it.
	 *
	 * @param row - The clicked row.
	 */
	const rowClicked = (row: RowComponent): void => {
		if (selectableBuiltRef.current) row.toggleSelect();
		const rowEl = row.getElement();
		if ((selectableBuiltRef.current || rowActivateRef.current) && !rowEl.contains(document.activeElement)) {
			rowEl.tabIndex = -1;
			rowEl.focus({ preventScroll: true });
		}
	};

	const containerProps = keyboardRows ? { ...keyboardGridAttributes({ activatable: onRowActivate !== undefined, selectable, label: title }), onKeyDown: handleRowKeyDown, onFocus: handleRowFocus } : {};
	return { containerProps, wire, rowClicked };
}
