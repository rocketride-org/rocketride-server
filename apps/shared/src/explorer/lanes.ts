// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The lanes an explorer looks for in what `interfaces()` says of a pipeline's
 * sources and of the stores each one feeds. The SDK describes them in words
 * and exports no names for them.
 */
export const LANES = {
	/** A source's lane any file can enter on: its parser reads it. */
	anyFile: 'tags',
	/** A vector store's lane for what it is to keep. */
	storeAdd: 'documents',
	/** A store's lane for searches. A store of files keeps what comes on any other. */
	storeSearch: 'questions',
} as const;
