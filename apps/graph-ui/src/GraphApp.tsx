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
// GRAPH-UI — MAIN APP AND DEV-TOOL FRAME
// =============================================================================
//
// The full app owns a Documents instance (DocTabs per editor group): one
// document per open connection and the connection editor. The dev-tool frame
// is one host document per connection, a node's Explore button, or the
// editor. Both build their env over their OWN realm client, so read_query
// runs where the document is.
// =============================================================================

import React, { useEffect, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import type { DevToolProps, Documents, ShellAppProps } from 'shell';
import { AppLayout, DocSplitLayout, DocTabs, EmptyState, commonStyles, useShellConnection } from 'shell';
import { LiveRegion } from 'shared/explorer';
import { endpointForConnection, endpointForOpenTool, loadSavedConnections, resetSavedConnections, useSavedConnections, useSavedConnectionsStatus } from './connect';
import type { GraphEndpoint, SavedGraphConnection } from './connect';
import { activeGraphEndpointKey, closeDocumentByUri, connectionEditorTarget, createDocs, destroyDocs, endpointKeyFromUri, getDocs, routeGraphDocKey } from './docs';
import { attachGraphDocumentHost, localSidebarBridge, sendConnectionSave } from './graphBridge';
import { GraphEnvProvider, createGraphEnv } from './graphEnv';
import { setActiveConnection } from './navigation';
import ConnectionEditor from './components/ConnectionEditor';
import QueryView from './views/QueryView';
import GraphSidebar from './GraphSidebar';
import { GraphIcon } from './icons';
import { HistoryPrefsBridge } from './userData/history';

const styles = {
	container: { display: 'flex', flexDirection: 'column', flex: 1, minWidth: 0, height: '100%', overflow: 'hidden' } as CSSProperties,
	groupPane: { ...commonStyles.columnFill, minWidth: 0, overflow: 'hidden' } as CSSProperties,
	content: { flex: 1, display: 'flex', minHeight: 0, minWidth: 0, overflow: 'hidden' } as CSSProperties,
	editorPane: (active: boolean): CSSProperties => ({ display: active ? 'flex' : 'none', flex: 1, minHeight: 0, minWidth: 0, flexDirection: 'column' }),
	document: { display: 'flex', flexDirection: 'column', flex: 1, minWidth: 0, minHeight: 0, height: '100%' } as CSSProperties,
	welcome: { display: 'flex', flex: 1, alignItems: 'center', justifyContent: 'center' } as CSSProperties,
};

/** The landing sentence, in the app and in a frame with no document. */
const LANDING = 'Open a connection from the sidebar, or add one with New Connection.';

/**
 * A centred empty state.
 *
 * @param props.title - Its title.
 * @param props.description - Its sentence.
 */
const Centered: React.FC<{ title: string; description: string }> = ({ title, description }) => (
	<div style={styles.welcome}><EmptyState icon={<GraphIcon />} title={title} description={description} /></div>
);

// =============================================================================
// FULL APP
// =============================================================================

/**
 * Graph Explorer — client area: the app-owned Documents instance, the
 * sidebar, and this realm's env.
 */
const GraphApp: React.FC<ShellAppProps> = () => {
	const { client, isConnected } = useShellConnection();
	const [ready, setReady] = useState(false);

	useEffect(() => {
		createDocs();
		setReady(true);
		return () => {
			resetSavedConnections();
			destroyDocs();
			setReady(false);
		};
	}, []);

	// This realm owns the list: load it from the connected server's user store.
	useEffect(() => {
		if (isConnected && client) void loadSavedConnections(client);
	}, [isConnected, client]);

	const sidebar = useMemo(() => <GraphSidebar />, []);
	const env = useMemo(() => createGraphEnv(isConnected ? client : null), [client, isConnected]);

	if (!ready) return <AppLayout showStatus>{null}</AppLayout>;
	return (
		<GraphEnvProvider value={env}>
			<AppLayout sidebar={sidebar} showStatus>
				<GraphAppReady docs={getDocs()!} />
			</AppLayout>
		</GraphEnvProvider>
	);
};

/** The editor groups, once Documents exists (useStore runs unconditionally). */
const GraphAppReady: React.FC<{ docs: Documents }> = ({ docs }) => {
	const state = docs.useStore();

	useEffect(() => {
		setActiveConnection(activeGraphEndpointKey(state));
	}, [state]);

	const canCloseGroups = state.rootNode.type === 'split';

	return (
		<div style={styles.container}>
			<LiveRegion />
			<HistoryPrefsBridge />
			<DocSplitLayout
				docs={docs}
				renderPane={(groupId: string) => {
					const group = state.groups[groupId];
					if (!group) return null;
					return (
						<div style={styles.groupPane} onClick={() => docs.setActiveGroup(groupId)}>
							<DocTabs
								docs={docs}
								groupId={groupId}
								isActive={state.activeGroupId === groupId}
								canClose={canCloseGroups}
								onSplit={(gid, dir) => docs.splitGroupWithDocument(gid, dir)}
								onCloseGroup={(gid) => { void docs.requestCloseGroup(gid); }}
							/>
							{/* Every editor stays mounted; only the active one shows. */}
							<div style={styles.content}>
								{group.editorIds.length === 0 ? (
									<Centered title="Graph Explorer" description={LANDING} />
								) : (
									group.editorIds.map((editorId, idx) => {
										const editor = state.editors[editorId];
										if (!editor) return null;
										return (
											<div key={editorId} style={styles.editorPane(idx === group.activeEditorIndex)}>
												<DocumentPane uri={editor.documentUri} docs={docs} />
											</div>
										);
									})
								)}
							</div>
						</div>
					);
				}}
			/>
		</div>
	);
};

/**
 * The view for one in-app document URI.
 *
 * @param props.uri - The document URI.
 * @param props.docs - The app's Documents instance.
 */
const DocumentPane: React.FC<{ uri: string; docs: Documents }> = ({ uri, docs }) => {
	const editor = connectionEditorTarget(uri);
	if (editor) {
		return <ConnectionEditorBody key={uri} connId={editor.connId} onCloseSelf={() => closeDocumentByUri(uri)} onOpenSaved={(saved) => localSidebarBridge.openConnection(saved)} />;
	}
	const endpoint = endpointKeyFromUri(uri) ? (docs.getState().documents[uri]?.content as GraphEndpoint | undefined) : undefined;
	if (endpoint) return <QueryView key={uri} endpoint={endpoint} />;
	return <EmptyState title="Unknown document" description={uri} />;
};

// =============================================================================
// DOCUMENTS SHARED BY BOTH HOSTS
// =============================================================================

/**
 * The connection editor as a document body: resolves its target from the
 * store; after a NEW connection saves, `onOpenSaved` opens it.
 */
const ConnectionEditorBody: React.FC<{
	/** The connection id being edited, or null to add one. */
	connId: string | null;
	/** Close this editor document. */
	onCloseSelf: () => void;
	/** Open a freshly added connection. */
	onOpenSaved: (saved: SavedGraphConnection) => void;
	/** Where the save is written, for a document in another realm than the list's owner. */
	commit?: (conn: SavedGraphConnection) => Promise<void>;
}> = ({ connId, onCloseSelf, onOpenSaved, commit }) => {
	const connections = useSavedConnections();
	const status = useSavedConnectionsStatus();
	const editing = connId ? connections.find((c) => c.id === connId) ?? null : null;
	// An edit target not in the list (still loading, or deleted) must not become an add form.
	if (connId && !editing) {
		return status === 'ready' ? <Centered title="Connection not found" description="This saved connection no longer exists." /> : <Centered title="Loading…" description="Reading your saved connections." />;
	}
	return <ConnectionEditor editing={editing} onClose={onCloseSelf} onSaved={(saved) => { if (!connId) onOpenSaved(saved); }} {...(commit ? { commit } : {})} />;
};

/**
 * A saved connection as a frame document: the endpoint comes from the
 * replicated list, so nothing is resolved on the controller.
 *
 * @param props.connId - The saved connection's id (the host document key).
 */
const GraphConnectionDocument: React.FC<{ connId: string }> = ({ connId }) => {
	const connections = useSavedConnections();
	const status = useSavedConnectionsStatus();
	const conn = connections.find((c) => c.id === connId);
	const endpoint = useMemo(() => (conn ? endpointForConnection(conn) : null), [conn]);

	useEffect(() => {
		if (endpoint) setActiveConnection(endpoint.key);
	}, [endpoint]);

	if (endpoint) return <QueryView endpoint={endpoint} />;
	return status === 'ready' ? <Centered title="Connection not found" description="This saved connection no longer exists." /> : <Centered title="Loading…" description="Reading your saved connections." />;
};

/**
 * A graph node opened from its Explore button: bound to the running
 * control's address and the node, with no saved connection behind it.
 */
const GraphNodeDocument: React.FC<{ address: string; nodeId: string }> = ({ address, nodeId }) => {
	const endpoint = useMemo(() => endpointForOpenTool(address, nodeId), [address, nodeId]);
	useEffect(() => {
		setActiveConnection(endpoint.key);
	}, [endpoint]);
	return <QueryView endpoint={endpoint} />;
};

// =============================================================================
// DEV-TOOL FRAME
// =============================================================================

/**
 * Dev-tool frame. Its docKey names a saved connection, a node's Explore
 * button (`<address>/<nodeId>`, from `tool:rocketride.graph/<address>/<nodeId>`)
 * or the editor; no docKey is the landing state. The list lives in the host's
 * sidebar (GraphDevToolSidebar); this realm holds a read-only replica.
 */
export const GraphDevTool: React.FC<DevToolProps> = ({ channel, docKey, documents }) => {
	useEffect(() => attachGraphDocumentHost({ channel, ...(documents ? { documents } : {}) }), [channel, documents]);

	// The frame's OWN realm client: read_query runs here, not on the controller.
	const { client, isConnected } = useShellConnection();
	const env = useMemo(() => createGraphEnv(isConnected ? client : null), [client, isConnected]);

	const route = routeGraphDocKey(docKey);
	let body: React.ReactNode;
	if (route.kind === 'editor') {
		body = (
			<ConnectionEditorBody
				connId={route.connId}
				onCloseSelf={() => documents?.close(route.docKey)}
				onOpenSaved={(saved) => documents?.open(saved.id, saved.name)}
				// The save commits in the controller realm, which owns the list.
				commit={(conn) => sendConnectionSave({ channel }, conn)}
			/>
		);
	} else if (route.kind === 'node') {
		body = <GraphNodeDocument address={route.address} nodeId={route.nodeId} />;
	} else if (route.kind === 'connection') {
		body = <GraphConnectionDocument connId={route.connId} />;
	} else {
		body = <Centered title="Graph Explorer" description={LANDING} />;
	}
	return (
		<GraphEnvProvider value={env}>
			<div style={styles.document}>
				<LiveRegion />
				<HistoryPrefsBridge />
				{body}
			</div>
		</GraphEnvProvider>
	);
};

export default GraphApp;
