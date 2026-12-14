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
// GRAPH — RESULT GRID AND ROW INSPECTOR (pure)
// =============================================================================
//
// The grid keys its columns by position (`c0`, `c1`, …) with the real name as
// the title: the shell grid reads a field name with a dot as a nested path,
// and `RETURN n.name` names its column `n.name`. A scalar cell goes to the
// grid as it is, so it sorts and exports as itself; a node, relationship,
// path, list or map cell goes as its text. The row inspector shows each cell
// in full: an entity with its id, labels or type, and properties.
// =============================================================================

import type { IInspectorField } from 'shared/explorer';
import { cellText } from './results';
import type { IResolvedResult, ResolvedCell } from './results';

/** One grid column. */
export interface IGridColumn {
	/** The positional field key. */
	key: string;
	/** The column name, as the query wrote it. */
	title: string;
	/** True when every non-null cell is a number (and one is). */
	numeric: boolean;
}

/** What the row inspector shows for one row. */
export interface IRowView {
	title: string;
	fields: IInspectorField[];
	json: string;
	note: string;
}

const scalar = (cell: ResolvedCell | undefined): cell is null | boolean | number | string =>
	cell === null || typeof cell === 'boolean' || typeof cell === 'number' || typeof cell === 'string';

/**
 * The grid's columns.
 *
 * @param result - The resolved result.
 * @returns One column per result column, in order.
 */
export function gridColumns(result: Pick<IResolvedResult, 'columns' | 'rows'>): IGridColumn[] {
	return result.columns.map((name, i) => {
		const cells = result.rows.map((row) => row[name]).filter((cell) => cell !== null && cell !== undefined);
		return { key: `c${i}`, title: name === '' ? `(column ${i + 1})` : name, numeric: cells.length > 0 && cells.every((cell) => typeof cell === 'number') };
	});
}

/**
 * The grid's rows: `__row` is the row's position, then one positional field per column.
 *
 * @param result - The resolved result.
 * @returns The rows.
 */
export function gridRows(result: Pick<IResolvedResult, 'columns' | 'rows'>): Array<Record<string, unknown>> {
	return result.rows.map((row, index) => {
		const record: Record<string, unknown> = { __row: index };
		result.columns.forEach((name, i) => {
			const cell = row[name];
			record[`c${i}`] = cell === undefined ? null : scalar(cell) ? cell : cellText(cell);
		});
		return record;
	});
}

/**
 * A cell as plain data: an entity with its id, labels or type, and properties.
 *
 * @param cell - A resolved cell.
 * @returns JSON-ready data.
 */
function plainValue(cell: ResolvedCell | undefined): unknown {
	if (cell === undefined || scalar(cell)) return cell ?? null;
	if (Array.isArray(cell)) return cell.map(plainValue);
	switch (cell.kind) {
		case 'node': return cell.node;
		case 'relationship': return cell.relationship;
		case 'path': return { nodes: cell.path.nodes, relationships: cell.path.relationships };
		case 'missing': return { missing: cell.ref, ids: cell.ids };
		case 'map': return Object.fromEntries(Object.entries(cell.value).map(([key, item]) => [key, plainValue(item)]));
	}
}

/**
 * The inspector content of one row.
 *
 * @param result - The resolved result.
 * @param index - The row's position.
 * @returns The view, or null when there is no such row.
 */
export function inspectRow(result: Pick<IResolvedResult, 'columns' | 'rows'>, index: number): IRowView | null {
	const row = result.rows[index];
	if (!row) return null;
	const fields = result.columns.map((name) => ({ label: name, value: plainValue(row[name]) }));
	return {
		title: `Row ${index + 1} of ${result.rows.length.toLocaleString()}`,
		fields,
		json: JSON.stringify(Object.fromEntries(fields.map((field) => [field.label, field.value])), null, '\t'),
		note: 'Values as the node sent them. Node and relationship ids are live handles, not permanent keys.',
	};
}
