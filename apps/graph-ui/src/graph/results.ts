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
// GRAPH — RESULT SHAPES (a read_query reply, resolved for the table and the model)
// =============================================================================
//
// read_query lists each node and relationship once, keyed by a string id, and a
// cell holds a reference into those lists: `{kind: 'node' | 'relationship', id}`,
// or `{kind: 'path', nodes: [ids], relationships: [ids]}` in traversal order. A
// map the query returned with its own `kind` key arrives wrapped as
// `{kind: 'map', value}`, so any other object is plain data. Resolving swaps each
// reference for the entity it names; an id the lists do not hold becomes a
// `missing` cell and is counted, never thrown. Node and relationship ids are
// separate namespaces (FalkorDB numbers both from 0) and are never parsed as
// numbers. The reply lists only the entities its rows hold, so `RETURN r` lists
// r without its ends; each unlisted end becomes an id-only node, so the edge can
// be drawn. The reply is read, never changed.
// =============================================================================

import type { ReadQueryResult } from '../connect';
import type { GraphId, GraphNode, GraphPath, GraphRelationship, IEntities } from './types';

// =============================================================================
// TYPES
// =============================================================================

/** One cell with its references resolved. Every object is tagged, so data can never pass for an entity. */
export type ResolvedCell =
	| null
	| boolean
	| number
	| string
	| ResolvedCell[]
	| { kind: 'node'; node: GraphNode }
	| { kind: 'relationship'; relationship: GraphRelationship }
	| { kind: 'path'; path: GraphPath }
	/** A reference whose ids are not in the reply's lists (for a path, each of its ids that is not). */
	| { kind: 'missing'; ref: 'node' | 'relationship' | 'path'; ids: GraphId[] }
	| { kind: 'map'; value: { [key: string]: ResolvedCell } };

/** Whether, and by which cap, the node cut the result. */
export interface ITruncation {
	truncated: boolean;
	/** `rows`, `nodes`, `relationships`, or null when the node did not say. */
	by: string | null;
	/** Rows the reply holds; a server's own reply cap can stop below the row limit. */
	shown: number;
}

/** A read_query reply, resolved. */
export interface IResolvedResult {
	/** Column names in first-seen order. */
	columns: string[];
	rows: Array<Record<string, ResolvedCell>>;
	/** The reply's distinct entities, for modelFromResult. */
	entities: IEntities;
	/** Every path whose ids all resolved, in row order, for mergePath. */
	paths: GraphPath[];
	/** Distinct ids a cell referenced that the lists do not hold. */
	missing: { nodes: number; relationships: number };
	truncation: ITruncation;
}

/** Nesting deeper than this is shown as `…` instead of being walked. */
const MAX_DEPTH = 64;

const isObject = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const list = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);
const properties = (value: unknown): GraphNode['properties'] => (isObject(value) ? (value as GraphNode['properties']) : {});

// =============================================================================
// ENTITIES
// =============================================================================

/**
 * The reply's distinct nodes and relationships; the first listing of an id
 * wins. An entry without a string id (or, for a relationship, string ends) is
 * skipped. A relationship end the reply does not list is added after the listed
 * nodes as an id-only node (no labels, no properties) and named in `stubs`.
 *
 * @param result - The reply.
 * @returns The entities, keyed by id in list order.
 */
export function resultEntities(result: Pick<ReadQueryResult, 'nodes' | 'relationships'>): IEntities {
	const nodes = new Map<GraphId, GraphNode>();
	for (const raw of list(result.nodes)) {
		if (!isObject(raw) || typeof raw.id !== 'string' || nodes.has(raw.id)) continue;
		const labels = list(raw.labels).filter((label): label is string => typeof label === 'string');
		nodes.set(raw.id, { id: raw.id, labels, properties: properties(raw.properties) });
	}
	const relationships = new Map<GraphId, GraphRelationship>();
	for (const raw of list(result.relationships)) {
		if (!isObject(raw) || typeof raw.id !== 'string' || relationships.has(raw.id)) continue;
		if (typeof raw.start !== 'string' || typeof raw.end !== 'string') continue;
		const type = typeof raw.type === 'string' ? raw.type : '';
		relationships.set(raw.id, { id: raw.id, type, start: raw.start, end: raw.end, properties: properties(raw.properties) });
	}
	const stubs = new Set<GraphId>();
	for (const rel of relationships.values()) {
		for (const id of [rel.start, rel.end]) {
			if (nodes.has(id)) continue;
			nodes.set(id, { id, labels: [], properties: {} });
			stubs.add(id);
		}
	}
	return { nodes, relationships, stubs };
}

// =============================================================================
// RESOLUTION
// =============================================================================

/**
 * Resolve a read_query reply: each reference becomes its entity, and the
 * entities and complete paths are gathered for the model.
 *
 * @param result - The reply (`valid: true`).
 * @returns The resolved rows, entities, paths, missing counts and truncation.
 */
export function resolveResult(result: ReadQueryResult): IResolvedResult {
	const entities = resultEntities(result);
	const paths: GraphPath[] = [];
	const missingNodes = new Set<GraphId>();
	const missingRelationships = new Set<GraphId>();

	const find = <T>(table: ReadonlyMap<GraphId, T>, missing: Set<GraphId>, id: unknown): T | undefined => {
		const found = typeof id === 'string' ? table.get(id) : undefined;
		if (found === undefined) missing.add(String(id));
		return found;
	};

	const resolve = (value: unknown, depth: number): ResolvedCell => {
		if (value === null || typeof value === 'boolean' || typeof value === 'number' || typeof value === 'string') return value;
		if (depth > MAX_DEPTH) return '…';
		if (Array.isArray(value)) return value.map((item) => resolve(item, depth + 1));
		if (!isObject(value)) return null;
		const { kind } = value;
		if (kind === 'node' && typeof value.id === 'string') {
			const node = find(entities.nodes, missingNodes, value.id);
			return node ? { kind, node } : { kind: 'missing', ref: kind, ids: [value.id] };
		}
		if (kind === 'relationship' && typeof value.id === 'string') {
			const relationship = find(entities.relationships, missingRelationships, value.id);
			return relationship ? { kind, relationship } : { kind: 'missing', ref: kind, ids: [value.id] };
		}
		if (kind === 'path' && Array.isArray(value.nodes) && Array.isArray(value.relationships)) {
			const path: GraphPath = { nodes: [], relationships: [] };
			const lost: GraphId[] = [];
			for (const id of value.nodes) {
				const node = find(entities.nodes, missingNodes, id);
				if (node) path.nodes.push(node);
				else lost.push(String(id));
			}
			for (const id of value.relationships) {
				const rel = find(entities.relationships, missingRelationships, id);
				if (rel) path.relationships.push(rel);
				else lost.push(String(id));
			}
			if (lost.length > 0) return { kind: 'missing', ref: 'path', ids: lost };
			paths.push(path);
			return { kind: 'path', path };
		}
		// The driver's wrapper for a returned map with its own `kind` key; any other object is a plain map.
		const fields = kind === 'map' && isObject(value.value) ? value.value : value;
		return { kind: 'map', value: Object.fromEntries(Object.entries(fields).map(([key, item]) => [key, resolve(item, depth + 1)])) };
	};

	const columns = new Set<string>();
	const rows = list(result.rows).filter(isObject).map((row) => {
		for (const key of Object.keys(row)) columns.add(key);
		return Object.fromEntries(Object.entries(row).map(([key, cell]) => [key, resolve(cell, 0)]));
	});
	return {
		columns: [...columns],
		rows,
		entities,
		paths,
		missing: { nodes: missingNodes.size, relationships: missingRelationships.size },
		truncation: truncationOf(result),
	};
}

/**
 * A count with its noun, in the singular for one.
 *
 * @param n - The count.
 * @param noun - The singular noun.
 * @returns For example `1 row` or `2 rows`.
 */
export function countText(n: number, noun: string): string {
	return `${n} ${noun}${n === 1 ? '' : 's'}`;
}

// =============================================================================
// TRUNCATION
// =============================================================================

/**
 * Whether the node cut the result; either field set counts as cut.
 *
 * @param result - The reply.
 * @returns The flag and the cap that cut it.
 */
export function truncationOf(result: Partial<Pick<ReadQueryResult, 'rows' | 'truncated' | 'truncated_by'>>): ITruncation {
	const by = typeof result.truncated_by === 'string' ? result.truncated_by : null;
	return { truncated: result.truncated === true || by !== null, by, shown: list(result.rows).filter(isObject).length };
}

/** The words for each cap the node names. */
const CAP_NOUNS = new Map([['rows', 'row'], ['nodes', 'graph node'], ['relationships', 'relationship']]);
const capNoun = (by: string | null): string => (by === null ? 'size' : (CAP_NOUNS.get(by) ?? by));

/**
 * The sentence for a cut result.
 *
 * @param truncation - From truncationOf.
 * @returns The sentence, or null when nothing was cut.
 */
export function truncationText(truncation: ITruncation): string | null {
	if (!truncation.truncated) return null;
	if (truncation.by === 'rows') return `Only the first ${truncation.shown} rows are shown.`;
	return `The result was cut at the node's ${capNoun(truncation.by)} cap, so the rows after it are not shown.`;
}

/**
 * The sentence for a table without rows. The node drops the row that passes a
 * cap, so a cut reply that kept no rows had a first row that passed it alone.
 *
 * @param truncation - From truncationOf.
 * @returns The sentence.
 */
export function emptyText(truncation: ITruncation): string {
	return truncation.truncated && truncation.shown === 0 ? `The first row alone passed the node's ${capNoun(truncation.by)} cap, so it was dropped.` : 'The query returned no rows.';
}

// =============================================================================
// CELL TEXT
// =============================================================================

const nodeText = (node: GraphNode): string => `(${node.labels.length > 0 ? `${node.labels.join(':')} ` : ''}${node.id})`;
const relText = (rel: GraphRelationship): string => `[${rel.type} ${rel.id}]`;

/**
 * A path in Cypher-like text, each arrow in its relationship's stored direction.
 *
 * @param path - A resolved path.
 * @returns For example `(Person 1)-[KNOWS 5]->(Person 2)`.
 */
function pathText(path: GraphPath): string {
	let out = path.nodes.length > 0 ? nodeText(path.nodes[0]) : '';
	path.relationships.forEach((rel, i) => {
		const next = path.nodes[i + 1];
		const forward = rel.start === path.nodes[i]?.id;
		out += `${forward ? '-' : '<-'}${relText(rel)}${forward ? '->' : '-'}${next ? nodeText(next) : ''}`;
	});
	return out;
}

/**
 * The text of one cell for the table. A top-level string is shown as it is;
 * inside a list or map it is quoted.
 *
 * @param cell - A resolved cell, or undefined for a column the row lacks.
 * @param nested - True inside a list or map.
 * @returns Its text.
 */
export function cellText(cell: ResolvedCell | undefined, nested = false): string {
	if (cell === undefined) return '';
	if (typeof cell === 'string') return nested ? JSON.stringify(cell) : cell;
	if (cell === null || typeof cell !== 'object') return String(cell);
	if (Array.isArray(cell)) return `[${cell.map((item) => cellText(item, true)).join(', ')}]`;
	switch (cell.kind) {
		case 'node': return nodeText(cell.node);
		case 'relationship': return relText(cell.relationship);
		case 'path': return pathText(cell.path);
		case 'missing': return cell.ref === 'path' ? `(path with ${cell.ids.length} missing element${cell.ids.length === 1 ? '' : 's'})` : `(missing ${cell.ref} ${cell.ids[0]})`;
		case 'map': return `{${Object.entries(cell.value).map(([key, item]) => `${key}: ${cellText(item, true)}`).join(', ')}}`;
	}
}
