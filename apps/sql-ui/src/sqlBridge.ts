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
// SQL BRIDGE — the tool's channel protocol (controller ↔ document views)
// =============================================================================
//
// sql-ui on the ToolChannel (the reference tool for the sidebar-as-controller
// architecture). The protocol is the shared explorer bridge's
// (shared/explorer/bridge.ts): the retained 'connections' state, the
// 'openError' and 'active' events, and the app's ops — here sql.* ENDPOINT
// LIFECYCLE (resolve/release), because refcounted direct-mode temp pipelines
// must be managed in ONE realm, and SAVES (sql.saveConnection: a full
// record, id minted by the editor, answered once its write landed).
// Statement traffic runs on each frame's own realm client (sqlEnv.ts). The
// topics, events and ops are typed in ops/types.ts.
//
// This module creates the app's one bridge over its saved-connection store
// and its active-key store, and keeps the names the app imports.
// =============================================================================

import { createExplorerBridge, needRealmClient } from 'shared/explorer';
import type { ExplorerOpenFailure, ExplorerSidebarBridge, ExplorerToolMountContext } from 'shared/explorer';
import { resolveEndpoint, savedConnectionsStore } from './connect';
import type { SavedSqlConnection } from './connect';
import { createSqlOpsClient, serveSqlOps } from './ops';
import { activeConnection } from './navigation';
import { connectionEditorUri, connectionUri, getDocs } from './docs';

// =============================================================================
// TYPES
// =============================================================================

/**
 * An open that failed, as the sidebar shows it: its words, the connection
 * when known, and whether the run was refused with `TASK_AUTH_REQUIRED` (the
 * sidebar then offers "Choose connections").
 */
export type SqlOpenFailure = ExplorerOpenFailure;

/** The sidebar's frame-facing actions plus the frame's state feeds. */
export type SqlSidebarBridge = ExplorerSidebarBridge<SavedSqlConnection>;

/** What a mount hands the bridge builders — straight from DevToolProps. */
export type SqlToolMountContext = ExplorerToolMountContext;

// =============================================================================
// THE APP'S BRIDGE
// =============================================================================

const bridge = createExplorerBridge<SavedSqlConnection>({
	store: savedConnectionsStore,
	active: activeConnection,
	serveOps: serveSqlOps,
	sendSave: (channel, conn) => createSqlOpsClient(channel).saveConnection(conn),
});

/**
 * Resolves a saved connection (direct mode materialises its temp pipeline)
 * and opens its workbench document. Runs in a realm that owns a Documents
 * instance (the full app, or a legacy single-frame host).
 *
 * @param conn - The saved connection.
 * @throws When resolution fails (no client, pipeline start failure).
 */
async function openSavedConnection(conn: SavedSqlConnection): Promise<void> {
	const endpoint = await resolveEndpoint(needRealmClient(), conn);
	getDocs()?.openStaticDocument(connectionUri(endpoint.key), conn.name, endpoint);
}

/** The in-document bridge (sidebar and frame in the same document: the full app). */
export const localSidebarBridge: SqlSidebarBridge = bridge.createLocalSidebarBridge({
	open: openSavedConnection,
	openEditor: (editing) => {
		getDocs()?.openStaticDocument(connectionEditorUri(editing?.id ?? null), editing ? `Edit ${editing.name}` : 'New Connection');
	},
});

/**
 * Builds the CONTROLLER's bridge and wires its channel duties: serve the
 * sql.* ops (endpoint lifecycle, and saves, committed here because this realm
 * owns the list), and publish
 * the list as retained state on every change. Call once per sidebar mount
 * lifetime.
 */
export const createSidebarToolBridge = bridge.createSidebarBridge;

/**
 * Attaches the DOCUMENT side of the protocol for this realm: apply the
 * controller's retained connection list as a read-only replica, and announce
 * this realm's active endpoint. REF-COUNTED: any number of frames may call
 * it, exactly one wiring exists. Returns detach.
 */
export const attachSqlDocumentHost = bridge.attachDocumentHost;

/**
 * Commits an editor document's save in the controller realm, and waits for
 * it: the reply comes once the store write landed, and a failed write is a
 * rejection carrying its message, so the editor reports a save only once it
 * is durable (R313).
 */
export const sendConnectionSave = bridge.sendConnectionSave;
