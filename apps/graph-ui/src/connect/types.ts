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
// CONNECT — TYPES (the graph tool surface as the app sees it)
// =============================================================================

import type { ExplorerEndpoint } from 'shared/explorer';

/** One graph node of a pipe the caller can reach, keyed `${address}:${nodeId}`. */
export type GraphEndpoint = ExplorerEndpoint;

/** The `dialect` answers of the nodes that run Cypher. */
export type CypherDialect = 'neo4j' | 'falkordb' | 'age';

/**
 * What `read_query` answers. A refusal or a Cypher error comes back as a value
 * (`valid: false` with `error`), never as a thrown call.
 */
export interface ReadQueryResult {
	valid: boolean;
	/** The node's sentence when `valid` is false. */
	error?: string;
	query: string;
	/** Result rows; a node, relationship or path cell is a reference (`{ kind, id }`) into the lists below. */
	rows: Array<Record<string, unknown>>;
	nodes: Array<Record<string, unknown>>;
	relationships: Array<Record<string, unknown>>;
	/** The row limit the node applied. */
	row_limit?: number;
	/** True when the result was cut at a cap. */
	truncated?: boolean;
	/** The cap that cut it: `rows`, `nodes` or `relationships`. */
	truncated_by?: string | null;
}

/**
 * What `get_query` answers: Cypher the node's LLM wrote and checked with
 * EXPLAIN (`valid: true`), the Cypher it refused (`error`), or prose
 * (`answer`). The node never runs the query.
 */
export interface GetQueryResult {
	valid?: boolean;
	query?: string;
	error?: string;
	answer?: string;
}

/**
 * What `execute` answers. Every failure, the `allow_execute` refusal
 * included, is thrown, never sent as a value.
 */
export interface ExecuteResult {
	rows: Array<Record<string, unknown>>;
	affected_rows: number;
	/** True when a saved write returned more rows than the node's cap: only the first rows came back. */
	truncated?: boolean;
}

/** What a connect probe learned about a node. */
export type GraphProbe =
	| { kind: 'cypher'; dialect: CypherDialect }
	/** The node answers but runs no Cypher (Arango, HydraDB, or an unknown dialect). */
	| { kind: 'not-cypher'; dialect: string | null }
	/** The node could not be reached at all. */
	| { kind: 'error'; message: string };

/** The graph tool calls of one endpoint. */
export interface GraphSession {
	readonly endpoint: GraphEndpoint;
	/** Run caller-written Cypher read-only on the node. */
	readQuery(query: string, opts?: { limit?: number; params?: Record<string, unknown> }): Promise<ReadQueryResult>;
	/** The node's `dialect` answer, as sent. */
	dialect(): Promise<string | null>;
	/** The node's `get_schema` answer, as sent. */
	getSchema(): Promise<unknown>;
	/** Ask the node's LLM to write Cypher for a question; nothing runs. */
	getQuery(question: string): Promise<GetQueryResult>;
	/** Run a statement through the node's `execute` tool: it can write, and the node refuses it unless `allow_execute` is on. */
	execute(query: string): Promise<ExecuteResult>;
}
