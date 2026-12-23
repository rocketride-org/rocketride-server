// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Connect: the public surface (the rest of the app imports only this barrel). */

export { STORE_CLASS_TYPE, createVectorSession, endpointForConnection } from './session';
export {
	connectionFromChoice, deleteSavedConnection, listSavedConnections, loadSavedConnections,
	resetSavedConnections, upsertSavedConnection, useSavedConnections, useSavedConnectionsStatus,
} from './savedConnections';
export type { SavedVectorConnection } from './savedConnections';
