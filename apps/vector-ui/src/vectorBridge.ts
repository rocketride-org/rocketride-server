// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The dev tool's bridge: the shared explorer's, over this app's saved list.
 * The sidebar reads the list and publishes it; a document applies it as a
 * read-only copy. No op is served: a connection is always bound to a pipe, so
 * there is no endpoint to start or release, and the list is changed in the app
 * only, so there is no save to take.
 */

import { createExplorerBridge } from 'shared/explorer';
import { savedConnectionsStore } from './connect';
import type { SavedVectorConnection } from './connect';
import { activeConnection } from './navigation';

const bridge = createExplorerBridge<SavedVectorConnection>({
	store: savedConnectionsStore,
	active: activeConnection,
	serveOps: () => () => undefined,
	sendSave: () => Promise.reject(new Error('Connections are saved in the Vector Explorer app.')),
});

/** The sidebar's side: publishes the list and opens documents. Dispose it with the mount. */
export const createSidebarBridge = bridge.createSidebarBridge;

/** A document's side: applies the published list. Returns detach. */
export const attachDocumentHost = bridge.attachDocumentHost;
