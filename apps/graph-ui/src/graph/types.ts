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
// GRAPH — ELEMENT TYPES (the entities read_query lists in `nodes` and `relationships`)
// =============================================================================
//
// Ids and relationship ends are opaque strings: they are never parsed as numbers
// (AGE ids pass 2^53) and never compared across connections. They are live
// handles, not durable keys: an engine may reuse an id after a delete.
// =============================================================================

/** An opaque element id. */
export type GraphId = string;

/** A property value as the node sends it (plain JSON). */
export type GraphValue = null | boolean | number | string | GraphValue[] | { [key: string]: GraphValue };

/** A node, as listed once in read_query's `nodes`. */
export interface GraphNode {
	id: GraphId;
	labels: string[];
	properties: { [key: string]: GraphValue };
}

/** A relationship, as listed once in read_query's `relationships`. */
export interface GraphRelationship {
	id: GraphId;
	type: string;
	/** Start node id, direction as stored (even for a path walked backwards). */
	start: GraphId;
	/** End node id, direction as stored. */
	end: GraphId;
	properties: { [key: string]: GraphValue };
}

/** A path with its references resolved: `relationships[i]` joins `nodes[i]` and `nodes[i + 1]`, in traversal order. */
export interface GraphPath {
	nodes: GraphNode[];
	relationships: GraphRelationship[];
}

/** The distinct entities of one answer, keyed by id, in the order the answer lists them. */
export interface IEntities {
	nodes: ReadonlyMap<GraphId, GraphNode>;
	relationships: ReadonlyMap<GraphId, GraphRelationship>;
	/** Nodes the answer did not list, added id-only as relationship ends; their labels are unknown. */
	stubs?: ReadonlySet<GraphId>;
}
