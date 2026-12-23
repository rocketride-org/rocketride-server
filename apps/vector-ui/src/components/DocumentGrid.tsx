// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * DocumentGrid: one page of documents as rows, in the shell's grid, with a tick
 * box on each when the page offers something to do with several.
 */

import React, { useEffect, useMemo, useRef } from 'react';
import type { CSSProperties } from 'react';
import { Card, DataGrid } from 'shell';
import type { GridCellComponent, GridColumnDefinition } from 'shell';
import type { DocumentPage, VectorDocument } from '../connect';
import { rangeOf } from './paging';
import type { PagePosition } from './paging';

const styles = {
	grid: { flex: 1, minHeight: 200 } as CSSProperties,
};

/** A cell whose tooltip is its whole value, for one the column cuts off. An element, because the grid draws a string as HTML. */
export const whole = (cell: GridCellComponent): HTMLElement => {
	const value = String(cell.getValue() ?? '');
	const el = document.createElement('span');
	el.textContent = value;
	el.title = value;
	return el;
};

// Sorting or filtering here would only reach the rows on the page, so the headers offer neither.
const COLUMNS: GridColumnDefinition[] = [
	{ title: 'Parent path', field: 'parent', formatter: whole, rrDescription: 'The path the document was stored under', widthGrow: 3, headerSort: false, rrNoPopup: true },
	{ title: 'Object ID', field: 'object_id', formatter: whole, rrDescription: 'The id the store knows the document by', widthGrow: 3, headerSort: false, rrNoPopup: true },
	{ title: 'Chunks', field: 'chunk_count', rrDescription: 'The pieces the document was split into', widthGrow: 1, hozAlign: 'right', headerHozAlign: 'right', headerSort: false, rrNoPopup: true },
];

/** The grid tells rows apart by the document's own id. */
const GRID_OPTIONS = { index: 'object_id' };

/** Where a page of documents sits. */
export const positionOf = (page: DocumentPage): PagePosition => ({ offset: page.offset, count: page.documents.length, total: page.total, hasMore: page.has_more });

/** A number of documents in words. */
export const countOf = (n: number): string => `${n.toLocaleString()} ${n === 1 ? 'document' : 'documents'}`;

/** What a page of documents is said to be; null is a store that lists none. */
export const saidOf = (page: DocumentPage | null): string => {
	if (page === null) return 'This store does not list documents.';
	return page.total === 0 ? 'No documents.' : `Documents ${rangeOf(positionOf(page))}.`;
};

/** The ticked rows of a grid. */
export interface Ticks {
	/** The ids of the ticked documents. */
	ids: ReadonlySet<string>;
	/** Ticks a document, or unticks it. */
	onTick: (document: VectorDocument) => void;
	/** Whether the ticks cannot be changed now. */
	disabled?: boolean;
}

/** What the grid shows and does. */
export interface DocumentGridProps {
	title: string;
	/** The page the rows are from. */
	page: DocumentPage;
	/** The rows, when not all of the page's. */
	documents?: VectorDocument[];
	/** What an empty grid says, when it is not that the page is past the end. */
	emptyTitle?: string;
	emptyDescription?: string;
	/** A click or Enter on a row. */
	onOpen: (document: VectorDocument) => void;
	/** Puts a tick box on each row, which Space on the row also ticks. */
	ticks?: Ticks;
}

/**
 * The grid.
 *
 * @param props - {@link DocumentGridProps}.
 */
const DocumentGrid: React.FC<DocumentGridProps> = ({ title, page, documents = page.documents, emptyTitle = 'No documents on this page', emptyDescription = 'The store holds fewer documents than before. Press Previous.', onOpen, ticks }) => {
	const current = useRef(ticks);
	current.current = ticks;
	// The boxes the grid drew, by their document's id. The grid keeps a drawn cell, so a tick is set on its box.
	const boxes = useRef(new Map<string, { box: HTMLInputElement; tick: () => void }>());

	const ticked = ticks !== undefined;
	const columns = useMemo<GridColumnDefinition[]>(() => {
		if (!ticked) return COLUMNS;
		const draw = (cell: GridCellComponent): HTMLElement => {
			const doc = cell.getData() as VectorDocument;
			const box = document.createElement('input');
			const tick = (): void => { if (!current.current?.disabled) current.current?.onTick(doc); };
			box.type = 'checkbox';
			box.checked = current.current?.ids.has(doc.object_id) ?? false;
			box.disabled = current.current?.disabled ?? false;
			// The arrow keys move between the rows and Space ticks one, so a page is not a hundred stops of the Tab key.
			box.tabIndex = -1;
			box.setAttribute('aria-label', `Select ${doc.parent || doc.object_id}`);
			box.addEventListener('change', tick);
			boxes.current.set(doc.object_id, { box, tick });
			// The grid takes a click in here for the box's own, not for one on the row.
			const cellBody = document.createElement('span');
			cellBody.setAttribute('data-rr-actions', 'true');
			cellBody.appendChild(box);
			return cellBody;
		};
		return [{ title: 'Select', field: '__select', formatter: draw, rrDescription: 'The rows to act on', width: 80, hozAlign: 'center', headerSort: false, resizable: false, rrNoPopup: true }, ...COLUMNS];
	}, [ticked]);

	const ids = ticks?.ids;
	const disabled = ticks?.disabled ?? false;
	useEffect(() => {
		for (const [id, { box }] of boxes.current) {
			box.checked = ids?.has(id) ?? false;
			box.disabled = disabled;
		}
	}, [ids, disabled]);

	const onKeyDown = (event: React.KeyboardEvent): void => {
		const target = event.target as HTMLElement;
		if (event.key !== ' ' || target.getAttribute('role') !== 'row') return;
		const drawn = [...boxes.current.values()].find(({ box }) => target.contains(box));
		if (!drawn) return;
		event.preventDefault();
		drawn.tick();
	};

	return (
		<div style={styles.grid} onKeyDown={onKeyDown}>
			<Card noBodyPadding fill>
				{/* Each page is a grid of its own, so it opens at its first row. */}
				<DataGrid<VectorDocument>
					key={page.offset}
					title={title}
					noSearch
					noExport
					paginate={false}
					height="100%"
					columns={columns}
					data={documents}
					options={GRID_OPTIONS}
					emptyTitle={emptyTitle}
					emptyDescription={emptyDescription}
					onRowClick={onOpen}
					onRowActivate={onOpen}
				/>
			</Card>
		</div>
	);
};

export default DocumentGrid;
