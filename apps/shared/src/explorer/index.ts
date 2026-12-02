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
export { createActiveKeyStore } from './navigation';
export type { IActiveKeyStore } from './navigation';
export { editorDocKey, parseEditorDocKey, createEndpointUriReader } from './docKeys';
export type { EndpointUriSchemes } from './docKeys';
export { needRealmClient, serveEndpointOps, createEndpointOpsClient } from './ops';
export type { EndpointOpNames, EndpointOpHandlers, IEndpointOpsClient } from './ops';
export { createExplorerBridge } from './bridge';
export type {
	ExplorerBridgeOptions,
	ExplorerControllerBridge,
	ExplorerEventMap,
	ExplorerLocalActions,
	ExplorerSidebarBridge,
	ExplorerStateMap,
	ExplorerToolMountContext,
	IExplorerBridge,
} from './bridge';
