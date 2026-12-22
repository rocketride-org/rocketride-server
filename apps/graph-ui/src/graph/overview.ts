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
// relationship counts, so none are shown. A count that reaches what the node
// lists at most comes with a sentence saying so.
// =============================================================================

import type { CypherDialect } from '../connect';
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
	/** One sentence per count that reached the most the node lists. */
	capped: string[];
}

/** The most a node's `get_schema` lists of one thing, and what to say at that count. */
interface ISchemaCap {
	count: (schema: SchemaView) => number;
	most: number;
	note: string;
}

const LABEL_CAP: ISchemaCap = { count: (schema) => schema.labels.length, most: 200, note: 'The node lists at most 200 labels, so there may be more.' };

/**
 * The caps, SCHEMA_LABEL_LIMIT and SCHEMA_REL_LIMIT: AGE's are in
 * packages/ai/src/ai/doors/graph.py, FalkorDB's in
 * nodes/src/nodes/graph_falkordb/IGlobal.py. Neo4j has none.
 */
const SCHEMA_CAPS: Record<CypherDialect, ISchemaCap[]> = {
	neo4j: [],
	age: [LABEL_CAP, { count: (schema) => schema.relationshipTypes.length, most: 100, note: 'The node lists at most 100 relationship types, so there may be more.' }],
	// FalkorDB cuts the (type, start, end) rows, which can drop whole types. The
	// rows are counted, not the patterns shown, which leave out unlabelled ends.
	falkordb: [LABEL_CAP, { count: (schema) => schema.relationshipRows, most: 100, note: 'The node lists at most 100 patterns, so there may be more patterns and relationship types.' }],
};

/**
 * The overview of a schema.
 *
 * @param schema - The parsed `get_schema` answer.
 * @param dialect - The node's dialect, which decides its caps.
 * @returns The tiles, rows and cap sentences.
 */
export function overviewOf(schema: SchemaView, dialect: CypherDialect): IOverview {
	const keys = new Set(schema.labels.flatMap((l) => l.properties.map((p) => p.name)));
	let patterns = 0;
	for (const t of schema.relationshipTypes) {
		patterns += t.ends.length;
	}
	return {
		tiles: [
			{ id: 'labels', label: 'Labels', value: schema.labels.length },
			{ id: 'types', label: 'Relationship types', value: schema.relationshipTypes.length },
			{ id: 'keys', label: 'Property keys', value: keys.size },
			{ id: 'patterns', label: 'Patterns', value: patterns },
		],
		labels: schema.labels.map((l) => ({ name: l.name, properties: l.properties.map((p) => (p.type ? `${p.name} (${p.type})` : p.name)).join(', ') })),
		types: schema.relationshipTypes.map((t) => ({ type: t.type, ends: t.ends.join(', ') })),
		capped: SCHEMA_CAPS[dialect].filter((cap) => cap.count(schema) >= cap.most).map((cap) => cap.note),
	};
}
