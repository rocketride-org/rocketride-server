// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Connect: the public surface (the rest of the app imports only this barrel). */

export { STORE_CLASS_TYPE, pickerClient } from './pickerClient';
export { CHUNKS_PER_PAGE, DOCUMENTS_PER_PAGE, PATHS_PER_CALL, failureSentence, isRefusal, moveDocuments, purgeDocuments, readChunkCount, readChunks, readDocuments, readPaths, readPurgeOffer, readStats, readWriteAccess } from './session';
export type { ChunkPage, DocumentFilter, DocumentPage, PathList, VectorChunk, VectorDocument, VectorStats, WriteAccess } from './session';
export { readFeeds } from './feeds';
export type { FeedingSource, Feeds } from './feeds';
export {
	connectionFromChoice, deleteSavedConnection, loadSavedConnections,
	resetSavedConnections, upsertSavedConnection, useDeletingConnections, useSavedConnections, useSavedConnectionsStatus,
} from './savedConnections';
export type { SavedVectorConnection } from './savedConnections';
