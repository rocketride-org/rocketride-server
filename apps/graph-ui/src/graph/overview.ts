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
// GRAPH — OVERVIEW OF A NODE'S SCHEMA (pure)
// =============================================================================
//
// Counted from the `get_schema` answer as schemaView.ts reads it, so every
// number is one the node reported: labels, relationship types, property keys
// and (type, start, end) patterns, each once. `get_schema` reports no node or
// relationship counts, so none are shown.
// =============================================================================

import type { SchemaView } from './schemaView';

/** One count tile. */
export interface IOverviewTile {
	id: 'labels' | 'types' | 'keys' | 'patterns';
	label: string;
	value: number;
}

/** What the Overview drawer shows. */
export interface IOverview {
	tiles: IOverviewTile[];
	/** Each label with its property keys as `name (TYPE)`, in the answer's order. */
	labels: Array<{ name: string; properties: string }>;
	/** Each relationship type with the label pairs it joins. */
	types: Array<{ type: string; ends: string }>;
}

/**
 * The overview of a schema.
 *
 * @param schema - The parsed `get_schema` answer.
 * @returns The tiles and rows.
 */
export function overviewOf(schema: SchemaView): IOverview {
	const keys = new Set(schema.labels.flatMap((l) => l.properties.map((p) => p.name)));
	const patterns = schema.relationshipTypes.reduce((sum, t) => sum + t.ends.length, 0);
	return {
		tiles: [
			{ id: 'labels', label: 'Labels', value: schema.labels.length },
			{ id: 'types', label: 'Relationship types', value: schema.relationshipTypes.length },
			{ id: 'keys', label: 'Property keys', value: keys.size },
			{ id: 'patterns', label: 'Patterns', value: patterns },
		],
		labels: schema.labels.map((l) => ({ name: l.name, properties: l.properties.map((p) => (p.type ? `${p.name} (${p.type})` : p.name)).join(', ') })),
		types: schema.relationshipTypes.map((t) => ({ type: t.type, ends: t.ends.join(', ') })),
	};
}
