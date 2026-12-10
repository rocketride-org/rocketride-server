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
// GRAPH BRIDGE — the tool's channel protocol (controller and document views)
// =============================================================================
//
// The protocol is the shared explorer bridge's (shared/explorer/bridge.ts):
// the retained 'connections' state, the 'openError' and 'active' events, and
// the graph.* ops (ops/index.ts). This module creates the app's one bridge.
// =============================================================================

import { createExplorerBridge } from 'shared/explorer';
import type { ExplorerOpenFailure, ExplorerSidebarBridge } from 'shared/explorer';
import { endpointForConnection, savedConnectionsStore } from './connect';
import type { SavedGraphConnection } from './connect';
import { createGraphOpsClient, serveGraphOps } from './ops';
import { activeConnection } from './navigation';
import { connectionEditorUri, connectionUri, getDocs } from './docs';

/** An open that failed, as the sidebar shows it. */
export type GraphOpenFailure = ExplorerOpenFailure;

/** The sidebar's frame-facing actions plus the frame's state feeds. */
export type GraphSidebarBridge = ExplorerSidebarBridge<SavedGraphConnection>;

const bridge = createExplorerBridge<SavedGraphConnection>({
	store: savedConnectionsStore,
	active: activeConnection,
	serveOps: serveGraphOps,
	sendSave: (channel, conn) => createGraphOpsClient(channel).saveConnection(conn),
});

/** The full app's bridge: sidebar and documents in one realm. */
export const localSidebarBridge: GraphSidebarBridge = bridge.createLocalSidebarBridge({
	open: async (conn) => {
		const endpoint = endpointForConnection(conn);
		getDocs()?.openStaticDocument(connectionUri(endpoint.key), conn.name, endpoint);
	},
	openEditor: (editing) => {
		getDocs()?.openStaticDocument(connectionEditorUri(editing?.id ?? null), editing ? `Edit ${editing.name}` : 'New Connection');
	},
});

/** Builds the controller's bridge (serves the ops, publishes the list). Once per sidebar mount. */
export const createSidebarToolBridge = bridge.createSidebarBridge;

/** Attaches this realm's document side (ref-counted); returns detach. */
export const attachGraphDocumentHost = bridge.attachDocumentHost;

/** Commits an editor document's save in the controller realm; settles with the write. */
export const sendConnectionSave = bridge.sendConnectionSave;
