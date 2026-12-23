// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Vector Explorer as a dev tool: what a host workbench mounts in its editor
 * area (VectorDevTool) and in its sidebar (VectorDevToolSidebar). Both only
 * read the saved list; it is changed in the app.
 */

import React, { useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, EmptyState, commonStyles, useShellConnection } from 'shell';
import type { DevToolProps } from 'shell';
import { LiveRegion, parseEditorDocKey, routeDocKey } from 'shared/explorer';
import type { ExplorerSidebarBridge } from 'shared/explorer';
import { parseToolDocKey } from 'shared/tools/pipelines/components/pipeline-actions/openTool';
import { loadSavedConnections, savedConnectionsStore, storeNodeName, useSavedConnections, useSavedConnectionsStatus } from './connect';
import type { SavedVectorConnection } from './connect';
import ConnectionView from './components/ConnectionView';
import { VectorIcon } from './icons';
import { attachDocumentHost, createSidebarBridge } from './vectorBridge';
import VectorSidebar from './VectorSidebar';

const styles = {
	root: { ...commonStyles.columnFill, minWidth: 0, height: '100%' } as CSSProperties,
	centered: { display: 'flex', flex: 1, alignItems: 'center', justifyContent: 'center' } as CSSProperties,
	message: { padding: '20px 24px', fontSize: 13, color: 'var(--rr-text-secondary)' } as CSSProperties,
};

/**
 * A pipeline's node, opened from the host: its Overview, once the pipe says
 * the node is a store that answers tool calls.
 *
 * @param props.docKey - The host's key for this document.
 * @param props.address - The address the host gave; every call is made on it.
 * @param props.nodeId - The node's component id.
 */
const NodeDocument: React.FC<{ docKey: string; address: string; nodeId: string }> = ({ docKey, address, nodeId }) => {
	const { client, isConnected } = useShellConnection();
	// The node's name; null when it is no such store, undefined until the pipe answered.
	const [name, setName] = useState<string | null>();
	const [error, setError] = useState('');
	const [attempt, setAttempt] = useState(0);

	useEffect(() => {
		if (!client || !isConnected) return undefined;
		let current = true;
		setName(undefined);
		setError('');
		storeNodeName(client, address, nodeId).then(
			(value) => { if (current) setName(value); },
			(err: unknown) => { if (current) setError(err instanceof Error ? err.message : String(err)); },
		);
		return () => { current = false; };
	}, [client, isConnected, address, nodeId, attempt]);

	const conn = useMemo<SavedVectorConnection | null>(
		() => (name ? { id: docKey, name, address, storeNodeId: nodeId } : null),
		[docKey, name, address, nodeId],
	);

	if (conn) return <ConnectionView conn={conn} />;
	if (!isConnected) return <div style={styles.message}>Not connected to a server.</div>;
	if (error) {
		return (
			<div style={styles.message}>
				<Banner variant="error">{error}</Banner>
				<Button variant="secondary" onClick={() => setAttempt((n) => n + 1)}>Try again</Button>
			</div>
		);
	}
	return <div style={styles.message}>{name === null ? 'This node is not a vector store that answers tool calls, so there is nothing to show.' : 'Loading…'}</div>;
};

/**
 * A saved connection, opened from the tool's sidebar. The sidebar publishes
 * the list. A host can show this document without the sidebar, or after its
 * load failed, so a document that has no list reads it itself; it never writes it.
 *
 * @param props.connId - The connection's id.
 * @param props.channel - The mount's channel; the sidebar publishes the list on it.
 */
const ConnectionDocument: React.FC<{ connId: string; channel: DevToolProps['channel'] }> = ({ connId, channel }) => {
	const conn = useSavedConnections().find((c) => c.id === connId);
	const status = useSavedConnectionsStatus();
	const { client, isConnected } = useShellConnection();
	// Set once this document has asked for the list or found it on its way: no list after that is a failed load.
	const [asked, setAsked] = useState(false);
	useEffect(() => attachDocumentHost({ channel }), [channel]);

	// After the attach, which applies a list that was already published.
	useEffect(() => {
		if (!client || !isConnected) return;
		if (savedConnectionsStore.status() === 'idle') void loadSavedConnections(client);
		setAsked(true);
	}, [client, isConnected]);

	if (conn) return <ConnectionView conn={conn} />;
	if (!client || !isConnected) return <div style={styles.message}>Not connected to a server.</div>;
	if (status === 'idle' && asked) {
		return (
			<div style={styles.message}>
				<Banner variant="error">Your saved connections could not be loaded.</Banner>
				<Button variant="secondary" onClick={() => { void loadSavedConnections(client); }}>Try again</Button>
			</div>
		);
	}
	return <div style={styles.message}>{status === 'ready' ? 'This saved connection is not in your list.' : 'Loading…'}</div>;
};

/**
 * The tool's document. The host's key says what it shows: `<address>/<nodeId>`
 * is a pipeline's node, a saved connection's id is that connection.
 *
 * @param props - What the host gives a tool.
 */
export const VectorDevTool: React.FC<DevToolProps> = ({ channel, docKey }) => {
	const route = routeDocKey(docKey, { parseEditor: parseEditorDocKey, parseNode: parseToolDocKey });
	let body: React.ReactNode;
	// Keyed, so a document given another node or connection starts afresh.
	if (route.kind === 'node') body = <NodeDocument key={route.docKey} docKey={route.docKey} address={route.address} nodeId={route.nodeId} />;
	else if (route.kind === 'connection') body = <ConnectionDocument key={route.connId} connId={route.connId} channel={channel} />;
	else body = <div style={styles.centered}><EmptyState icon={<VectorIcon />} title="Vector Explorer" description="Open a connection from the sidebar." /></div>;
	return <div style={styles.root}><LiveRegion />{body}</div>;
};

/**
 * The tool's sidebar: loads the saved list and publishes it to the documents.
 *
 * @param props - What the host gives a tool.
 */
export const VectorDevToolSidebar: React.FC<DevToolProps> = ({ channel, documents, activeDocKey }) => {
	const { client, isConnected } = useShellConnection();
	const bridge = useRef<ExplorerSidebarBridge<SavedVectorConnection> | null>(null);

	// Made in an effect, not a memo: StrictMode runs the cleanup once and must get a new bridge after it.
	useEffect(() => {
		const made = createSidebarBridge({ channel, ...(documents ? { documents } : {}) });
		bridge.current = made;
		return () => {
			bridge.current = null;
			made.dispose();
		};
	}, [channel, documents]);

	useEffect(() => {
		if (isConnected && client) void loadSavedConnections(client);
	}, [isConnected, client]);

	return <VectorSidebar tool={{ activeId: activeDocKey ?? null, onOpen: (conn) => bridge.current?.openConnection(conn) }} />;
};
