// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// RESULT TABLE — every returned row, in the shell grid
// =============================================================================
//
// Columns are keyed by position (graph/rowInspect.ts) and titled as the query
// named them, in their own case (Cypher names are case-sensitive). Clicking a
// row hands its position to the caller, which opens it in the row inspector.
// =============================================================================

import React, { useMemo } from 'react';
import { Card, CardDataGrid, monoEl, mutedEl } from 'shell';
import type { GridCellComponent, GridColumnDefinition, IDataGridPersistence } from 'shell';
import { gridColumns, gridRows } from '../graph/rowInspect';
import { emptyText } from '../graph/results';
import type { IResolvedResult } from '../graph/results';

/** Props for {@link ResultTable}. */
export interface IResultTableProps {
	result: IResolvedResult;
	/** Fired with a clicked row's position. */
	onRowOpen(index: number): void;
}

/**
 * Layout kept in memory for one result only. Columns are keyed by position
 * (c0, c1 ...), so a layout saved for one query would hide or sort the wrong
 * column of the next; the grid keeps its id (it names the export file), and
 * Clear still leaves the display settings as the shell grid promises.
 *
 * @returns A persistence adapter that forgets everything with the result.
 */
function resultLayout(): IDataGridPersistence {
	const saved = new Map<string, unknown>();
	return {
		read: (tableId, type) => (saved.has(`${tableId}:${type}`) ? saved.get(`${tableId}:${type}`) : false),
		write: (tableId, type, data) => void saved.set(`${tableId}:${type}`, data),
		clear: (tableId) => {
			for (const key of [...saved.keys()]) if (key.startsWith(`${tableId}:`)) saved.delete(key);
		},
	};
}

/**
 * A grid cell: null muted, anything else in the mono face.
 *
 * @param value - The cell's grid value.
 * @returns The element.
 */
function cellEl(value: unknown): HTMLElement {
	return value === null || value === undefined ? mutedEl('null') : monoEl(String(value));
}

/**
 * The result grid.
 *
 * @param props - {@link IResultTableProps}.
 * @returns The grid inside a card.
 */
export const ResultTable: React.FC<IResultTableProps> = ({ result, onRowOpen }) => {
	const rows = useMemo(() => gridRows(result), [result]);
	const layout = useMemo(resultLayout, [result]);
	const columns = useMemo<GridColumnDefinition[]>(
		() =>
			gridColumns(result).map((column, i) => ({
				title: column.title,
				titleFormatter: () => {
					const span = document.createElement('span');
					span.textContent = column.title;
					span.style.textTransform = 'none';
					return span;
				},
				field: column.key,
				rrType: column.numeric ? 'number' : 'string',
				rrDefault: true,
				rrDescription: `Result column ${i + 1}: ${column.title}.`,
				headerSort: true,
				hozAlign: column.numeric ? 'right' : undefined,
				formatter: (cell: GridCellComponent) => cellEl(cell.getValue()),
			})),
		[result],
	);

	return (
		<Card noBodyPadding fill>
			<CardDataGrid<Record<string, unknown>>
				title="Results"
				columns={columns}
				data={rows}
				tableId="graph-query-results"
				persistence={layout}
				// Export waits for the shell's formula guard (SH-4).
				noExport
				paginate={false}
				height="100%"
				emptyTitle="No rows"
				emptyDescription={emptyText(result.truncation)}
				onRowClick={(row) => onRowOpen(Number(row.__row))}
			/>
		</Card>
	);
};
