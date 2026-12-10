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
// SQL-UI — ROW RECORD DRAWER (one table row with its foreign-key links)
// =============================================================================
//
// The cell inspector for a row of a known table. Each column in a declared
// foreign key links to the parent row; each key that points at this table
// links to its referencing rows. Declared keys only: a dialect that reports
// none (ClickHouse) shows plain values. Binary keys show no link.
// =============================================================================

import React from 'react';
import { Banner, Button, LabelValue, Section } from 'shell';
import type { SqlSchemaTable } from '../connect';
import { describeHop, rowLinks } from '../schema/relations';
import type { KeyFilter, RelationEdge, RelationGraph } from '../schema/relations';
import CellInspector from './CellInspector';

// =============================================================================
// TYPES
// =============================================================================

/** Props for the {@link RowRecordDrawer} component. */
export interface RowRecordDrawerProps {
	/** The table the row belongs to. */
	table: string;
	/** The row. */
	row: Record<string, unknown>;
	/** Drawer subtitle (where the row came from). */
	subtitle: string;
	/** A note on the last link followed (parent not found, read failed). */
	notice: string | null;
	/** The connection's declared-foreign-key graph. */
	graph: RelationGraph;
	/** The snapshot's tables: a link needs its target table's schema. */
	tables: Record<string, SqlSchemaTable>;
	/** Fired when the drawer is dismissed. */
	onClose: () => void;
	/** Opens the parent row along an outbound key. */
	onOpenParent: (edge: RelationEdge, filter: KeyFilter) => void;
	/** Opens the child table filtered to this row; absent hides the section. */
	onOpenReferencing?: (edge: RelationEdge, filter: KeyFilter) => void;
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The key in its declared direction, e.g. `items.order_id -> orders.id`.
 *
 * @param edge - The foreign key.
 * @returns The one-line description.
 */
function describeKey(edge: RelationEdge): string {
	return describeHop({ edge, from: edge.table, to: edge.refTable, reversed: false });
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * One table row in a drawer, with its foreign-key links.
 *
 * @param props - {@link RowRecordDrawerProps}.
 * @returns The drawer element.
 */
export const RowRecordDrawer: React.FC<RowRecordDrawerProps> = ({ table, row, subtitle, notice, graph, tables, onClose, onOpenParent, onOpenReferencing }) => {
	const parents = rowLinks(graph, tables, table, row, 'parent');
	const children = onOpenReferencing ? rowLinks(graph, tables, table, row, 'children') : [];

	return (
		<CellInspector
			open
			modal
			row={row}
			rowNumber={0}
			rowCount={0}
			title={`${table} row`}
			subtitle={subtitle}
			onClose={onClose}
			renderColumnExtra={(column) =>
				parents
					.filter(({ edge }) => edge.columns.includes(column))
					.map(({ edge, filter }) => (
						<Button key={edge.id} variant="ghost" small title={describeKey(edge)} onClick={() => onOpenParent(edge, filter)}>
							Open parent row in {edge.refTable}
						</Button>
					))
			}
		>
			{notice && <Banner variant="warning">{notice}</Banner>}
			{children.length > 0 && (
				<Section label="Referencing rows">
					{children.map(({ edge, filter }) => (
						<LabelValue key={edge.id} label={describeKey(edge)}>
							<Button variant="secondary" small onClick={() => onOpenReferencing?.(edge, filter)}>
								Referencing rows in {edge.table}
							</Button>
						</LabelValue>
					))}
				</Section>
			)}
		</CellInspector>
	);
};

export default RowRecordDrawer;
