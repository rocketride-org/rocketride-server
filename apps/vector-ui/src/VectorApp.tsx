// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Vector Explorer, the app: a Documents instance (DocTabs per editor group)
 * with one document per open connection and the connection editor.
 */

import React, { useEffect, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import { AppLayout, DocSplitLayout, DocTabs, EmptyState, commonStyles, useShellConnection } from 'shell';
import type { Documents, ShellAppProps } from 'shell';
import { LiveRegion, parseEditorDocKey } from 'shared/explorer';
import {
	closeHistory, keepHistoryOf, loadHistory, loadSavedConnections, resetSavedConnections,
	useHistoryLoaded, useSavedConnections, useSavedConnectionsStatus,
} from './connect';
import ConnectionEditor from './components/ConnectionEditor';
import ConnectionView from './components/ConnectionView';
import { activeConnectionId, closeDocument, connectionIdFromUri, createDocs, destroyDocs, openConnection, syncDocuments } from './docs';
import { VectorIcon } from './icons';
import { activeConnection } from './navigation';
import VectorSidebar from './VectorSidebar';

const styles = {
	container: { display: 'flex', flexDirection: 'column', flex: 1, minWidth: 0, height: '100%', overflow: 'hidden' } as CSSProperties,
	groupPane: { ...commonStyles.columnFill, minWidth: 0, overflow: 'hidden' } as CSSProperties,
	content: { flex: 1, display: 'flex', minHeight: 0, minWidth: 0, overflow: 'hidden' } as CSSProperties,
	editorPane: (active: boolean): CSSProperties => ({ display: active ? 'flex' : 'none', flex: 1, minHeight: 0, minWidth: 0, flexDirection: 'column' }),
	centered: { display: 'flex', flex: 1, alignItems: 'center', justifyContent: 'center' } as CSSProperties,
};

/**
 * A centred empty state.
 *
 * @param props.title - Its title.
 * @param props.description - Its sentence.
 */
const Centered: React.FC<{ title: string; description: string }> = ({ title, description }) => (
	<div style={styles.centered}><EmptyState icon={<VectorIcon />} title={title} description={description} /></div>
);

/** The client area: the app's Documents, its sidebar, and the saved list it owns. */
const VectorApp: React.FC<ShellAppProps> = () => {
	const { client, isConnected } = useShellConnection();
	const [docs, setDocs] = useState<Documents | null>(null);

	useEffect(() => {
		setDocs(createDocs());
		return () => {
			resetSavedConnections();
			closeHistory();
			destroyDocs();
			setDocs(null);
		};
	}, []);

	useEffect(() => {
		if (!isConnected || !client) return;
		void loadSavedConnections(client);
		void loadHistory(client);
	}, [isConnected, client]);

	const sidebar = useMemo(() => <VectorSidebar />, []);

	if (!docs) return <AppLayout showStatus>{null}</AppLayout>;
	return <AppLayout sidebar={sidebar} showStatus><EditorGroups docs={docs} /></AppLayout>;
};

/**
 * The editor groups.
 *
 * @param props.docs - The app's Documents instance.
 */
const EditorGroups: React.FC<{ docs: Documents }> = ({ docs }) => {
	const state = docs.useStore();
	const connections = useSavedConnections();
	const status = useSavedConnectionsStatus();
	const historyLoaded = useHistoryLoaded();

	useEffect(() => {
		activeConnection.set(activeConnectionId(state));
	}, [state]);

	useEffect(() => {
		if (status === 'ready') syncDocuments(connections);
	}, [connections, status]);

	useEffect(() => {
		if (status === 'ready' && historyLoaded) keepHistoryOf(connections.map((conn) => conn.id));
	}, [connections, status, historyLoaded]);

	return (
		<div style={styles.container}>
			<LiveRegion />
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
								canClose={state.rootNode.type === 'split'}
								onSplit={(gid, dir) => docs.splitGroupWithDocument(gid, dir)}
								onCloseGroup={(gid) => { void docs.requestCloseGroup(gid); }}
							/>
							<div style={styles.content}>
								{group.editorIds.length === 0 && <Centered title="Vector Explorer" description="Open a connection from the sidebar, or add one with New Connection." />}
								{/* Every editor stays mounted; only the active one shows. */}
								{group.editorIds.map((editorId, idx) => {
									const uri = state.editors[editorId]?.documentUri;
									if (!uri) return null;
									return (
										<div key={editorId} style={styles.editorPane(idx === group.activeEditorIndex)}>
											<DocumentPane uri={uri} />
										</div>
									);
								})}
							</div>
						</div>
					);
				}}
			/>
		</div>
	);
};

/**
 * The view of one document.
 *
 * @param props.uri - The document's URI.
 */
const DocumentPane: React.FC<{ uri: string }> = ({ uri }) => {
	const connections = useSavedConnections();
	const openId = connectionIdFromUri(uri);
	const id = openId ?? parseEditorDocKey(uri)?.connId ?? null;
	const conn = connections.find((c) => c.id === id) ?? null;
	// Its tab closes once the list is loaded; until then a missing connection must not become an add form.
	if (id && !conn) return <Centered title="Connection not found" description="This saved connection is not in your list." />;
	if (openId && conn) return <ConnectionView conn={conn} />;
	return <ConnectionEditor editing={conn} onClose={() => closeDocument(uri)} onSaved={(saved) => { if (!conn) openConnection(saved); }} />;
};

export default VectorApp;
