// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer library — the connection, bridge, history and announcer layers
 * the database explorers share. See docs/development/apps/explorer-library.md.
 */

export type { ExplorerEndpoint, ExplorerClient } from './types';
export { endpointKey, endpointFromChoice } from './discovery';
export { createExplorerSession } from './session';
export type { ExplorerSession, ExplorerSessionOptions, ExplorerInvokeOptions } from './session';
export { createSavedConnectionsStore, newConnectionId } from './savedConnections';
export type { ISavedConnectionsStore, SavedConnectionBase, SavedConnectionsOptions, SavedConnectionsStatus } from './savedConnections';
