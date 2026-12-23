// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** What the store's `stats` tool answers. */
export interface VectorStats {
	/** Rows (chunks) in the collection. */
	count: number;
	/** Active documents, or null on a store that does not list documents. */
	document_count: number | null;
	/** The embedding model's name; empty until the collection holds something. */
	model: string;
	/** The embedding's dimension; 0 until the collection holds something. */
	vector_size: number;
}

/** The store's tool calls over one connection. */
export interface VectorSession {
	/** The collection's counts, model and vector size. Throws the node's sentence when it refuses. */
	stats(): Promise<VectorStats>;
}
