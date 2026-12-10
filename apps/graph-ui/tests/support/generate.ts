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
// TEST SUPPORT — graph builders and a seeded generator
// =============================================================================

import type { GraphNode, GraphRelationship, GraphValue, IEntities } from '../../src/graph/types';

/** A node as read_query lists it. */
export function node(id: string, labels: string[] = ['Person'], properties: Record<string, GraphValue> = {}): GraphNode {
	return { id, labels, properties };
}

/** A relationship as read_query lists it, ends in stored direction. */
export function rel(id: string, type: string, start: string, end: string, properties: Record<string, GraphValue> = {}): GraphRelationship {
	return { id, type, start, end, properties };
}

/** The distinct entities of a hand-built graph, in the order given. */
export function entitiesOf(nodes: GraphNode[], relationships: GraphRelationship[]): IEntities {
	return { nodes: new Map(nodes.map((n) => [n.id, n])), relationships: new Map(relationships.map((r) => [r.id, r])) };
}

/**
 * Deep-freeze a value so any mutation throws in strict mode. Object.freeze does
 * not stop Map and Set methods, so their mutators are shadowed with ones that throw.
 */
export function deepFreeze<T>(value: T): T {
	if (typeof value === 'object' && value !== null && !Object.isFrozen(value)) {
		if (value instanceof Map || value instanceof Set) {
			const refuse = () => {
				throw new TypeError('frozen collection');
			};
			for (const method of ['set', 'add', 'delete', 'clear']) Object.defineProperty(value, method, { value: refuse });
			for (const entry of value.values()) deepFreeze(entry);
		}
		Object.freeze(value);
		for (const key of Object.keys(value as object)) deepFreeze((value as Record<string, unknown>)[key]);
	}
	return value;
}

/** Deterministic PRNG (mulberry32). */
export function prng(seed: number): () => number {
	let state = seed | 0;
	return () => {
		state = (state + 0x6d2b79f5) | 0;
		let t = Math.imul(state ^ (state >>> 15), 1 | state);
		t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
		return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
	};
}

/** A reproducible random graph. Ids are strings beyond 2^53, as on AGE. */
export function generateGraph(options: { nodes: number; relationships: number; seed: number }): { nodes: GraphNode[]; relationships: GraphRelationship[] } {
	const random = prng(options.seed);
	const labels = ['Person', 'Company', 'City', 'Product'];
	const nodes: GraphNode[] = [];
	for (let i = 0; i < options.nodes; i++) nodes.push(node(String(11821949021847553n + BigInt(i)), [labels[Math.floor(random() * labels.length)]], { i }));
	const relationships: GraphRelationship[] = [];
	for (let i = 0; i < options.relationships; i++) {
		const from = nodes[Math.floor(random() * options.nodes)];
		const to = nodes[Math.floor(random() * options.nodes)];
		relationships.push(rel(String(900000000000000001n + BigInt(i)), `R${i % 5}`, from.id, to.id));
	}
	return { nodes, relationships };
}
