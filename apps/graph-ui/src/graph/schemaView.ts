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
// GRAPH — THE get_schema ANSWER AS THE APP READS IT (pure)
// =============================================================================
//
// The graph base answers `{ labels, nodes: { [label]: [{ property, type }] },
// relationships: [{ type, start, end }] }`, with one relationships entry per
// (type, start, end), so a type can repeat. Relationship properties are not in
// the answer. Anything of another shape reads as an empty schema.
// =============================================================================

/** One property key of a label, and the type the node reports for it. */
export interface SchemaProperty {
	name: string;
	type: string;
}

/** One label and its property keys, in the answer's order. */
export interface SchemaLabel {
	name: string;
	properties: SchemaProperty[];
}

/** One relationship type and the label pairs it joins, as `Start -> End`. */
export interface SchemaRelationship {
	type: string;
	ends: string[];
}

/** A node's schema: labels and relationship types, each once. */
export interface SchemaView {
	labels: SchemaLabel[];
	relationshipTypes: SchemaRelationship[];
	/** Relationship entries in the answer, those with an unlabelled end included. */
	relationshipRows: number;
}

const isObject = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);

const isName = (value: unknown): value is string => typeof value === 'string' && value !== '';

/**
 * Read a `get_schema` answer. Never throws.
 *
 * @param answer - The answer, as sent.
 * @returns The schema; empty for an answer of another shape.
 */
export function parseSchema(answer: unknown): SchemaView {
	if (!isObject(answer)) return { labels: [], relationshipTypes: [], relationshipRows: 0 };
	const nodes = isObject(answer.nodes) ? answer.nodes : {};
	const labels: SchemaLabel[] = [];
	for (const name of Array.isArray(answer.labels) ? answer.labels : []) {
		if (!isName(name) || labels.some((l) => l.name === name)) continue;
		const props = Object.hasOwn(nodes, name) && Array.isArray(nodes[name]) ? (nodes[name] as unknown[]) : [];
		const properties = props.flatMap((p) => (isObject(p) && isName(p.property) ? [{ name: p.property, type: typeof p.type === 'string' ? p.type : '' }] : []));
		labels.push({ name, properties });
	}
	const byType = new Map<string, string[]>();
	let relationshipRows = 0;
	for (const rel of Array.isArray(answer.relationships) ? answer.relationships : []) {
		if (!isObject(rel) || !isName(rel.type)) continue;
		relationshipRows += 1;
		const ends = byType.get(rel.type) ?? [];
		if (isName(rel.start) && isName(rel.end)) {
			const pair = `${rel.start} -> ${rel.end}`;
			if (!ends.includes(pair)) ends.push(pair);
		}
		byType.set(rel.type, ends);
	}
	return { labels, relationshipTypes: [...byType].map(([type, ends]) => ({ type, ends })), relationshipRows };
}
