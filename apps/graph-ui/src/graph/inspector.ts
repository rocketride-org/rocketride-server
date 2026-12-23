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
// GRAPH — INSPECTOR MODEL (what the side panel shows for the selected node)
// =============================================================================
//
// Pure: a node becomes its labels, its properties in the order the reply sent
// them, and the relationships drawn for it, direction as stored. A string is
// shown as it is; any other value as JSON. An id is a live handle, not a
// durable key, and the panel says so.
// =============================================================================

import type { GraphId, GraphNode, GraphRelationship, GraphValue } from './types';

/** One property row. */
export interface IInspectorField {
	label: string;
	value: string;
}

/** What the inspector shows for a node. */
export interface IInspectorView {
	title: string;
	/** `:A:B`, or `no label`. */
	subtitle: string;
	id: GraphId;
	labels: string[];
	fields: IInspectorField[];
	/** The node's drawn relationships, each as one line. */
	relationships: Array<{ id: GraphId; text: string }>;
	/** Sentences qualifying what is shown. */
	notes: string[];
}

/** The note shown next to every id. */
export const ID_NOTE = 'This id is a live handle, not a permanent key: it may point at another element after the data changes, and it only means something on this connection.';

/** The note shown for a node the reply did not list. */
export const STUB_NOTE = 'The reply did not list this node, only a relationship that ends at it, so its labels and properties are unknown.';

/**
 * A property value as text.
 *
 * @param value - The value as sent.
 * @returns A string as it is, anything else as indented JSON.
 */
export function propertyText(value: GraphValue): string {
	return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

/**
 * The inspector view of a node.
 *
 * @param node - The node.
 * @param caption - The caption the canvas shows for it.
 * @param relationships - Its drawn relationships.
 * @param captionFor - The caption of another node id.
 * @param stub - Whether the reply did not list the node.
 * @returns The view.
 */
export function inspectNode(node: GraphNode, caption: string, relationships: readonly GraphRelationship[], captionFor: (id: GraphId) => string, stub = false): IInspectorView {
	return {
		title: caption,
		subtitle: node.labels.length > 0 ? node.labels.map((label) => `:${label}`).join('') : 'no label',
		id: node.id,
		labels: [...node.labels],
		fields: Object.entries(node.properties).map(([label, value]) => ({ label, value: propertyText(value) })),
		relationships: relationships.map((rel) => {
			if (rel.start === rel.end) return { id: rel.id, text: `↻ :${rel.type}` };
			const outgoing = rel.start === node.id;
			return { id: rel.id, text: `${outgoing ? '→' : '←'} :${rel.type} ${captionFor(outgoing ? rel.end : rel.start)}` };
		}),
		notes: stub ? [STUB_NOTE, ID_NOTE] : [ID_NOTE],
	};
}
