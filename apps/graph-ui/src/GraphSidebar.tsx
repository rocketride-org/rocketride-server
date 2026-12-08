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
// GRAPH-UI — SIDEBAR (the saved-connection list: the tool's CONTROLLER)
// =============================================================================
//
// "New Connection" opens the editor document; each connection is a row that
// opens its document, with hover edit and an inline two-step delete (no
// dialog: a drawer or a tool webview has no overlay-safe place for one).
// Frame-owned effects go through the GraphSidebarBridge: direct calls in the
// full app, the tool channel in the host-mounted devToolSidebar.
// =============================================================================

import React, { useEffect, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import { useShellConnection, SidebarMenu, BxPlus, BxCheck, BxEditAlt, BxTrash } from 'shell';
import type { DevToolProps, ViewMenu } from 'shell';
import { deleteSavedConnection, endpointForConnection, loadSavedConnections, useSavedConnections, useSavedConnectionsStatus } from './connect';
import type { SavedGraphConnection } from './connect';
import { createSidebarToolBridge, localSidebarBridge } from './graphBridge';
import type { GraphOpenFailure, GraphSidebarBridge } from './graphBridge';
import { GraphIcon } from './icons';

const styles = {
	navSection: { padding: '8px 0 12px', flexShrink: 0 } as CSSProperties,
	section: { padding: '2px 6px' } as CSSProperties,
	sectionLabel: { padding: '6px 8px 4px', fontSize: 11, fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.5px', color: 'var(--rr-text-secondary)' } as CSSProperties,
	row: (active: boolean, hovered: boolean): CSSProperties => ({
		display: 'flex',
		alignItems: 'center',
		gap: 6,
		padding: '1px 8px',
		paddingLeft: 18,
		borderRadius: 5,
		fontSize: 13,
		lineHeight: '22px',
		cursor: 'pointer',
		color: active ? 'var(--rr-fg-list-active)' : 'var(--rr-text-primary)',
		...(active ? { background: 'var(--rr-bg-list-active)' } : null),
		...(!active && hovered ? { background: 'var(--rr-bg-list-hover)' } : null),
	}),
	rowIcon: (active: boolean): CSSProperties => ({ display: 'inline-flex', width: 17, height: 17, flexShrink: 0, color: active ? 'inherit' : 'var(--rr-text-secondary)' }),
	rowLabel: { flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } as CSSProperties,
	rowAction: {
		display: 'inline-flex',
		alignItems: 'center',
		justifyContent: 'center',
		width: 20,
		height: 20,
		flexShrink: 0,
		border: 'none',
		borderRadius: 4,
		background: 'transparent',
		color: 'var(--rr-text-secondary)',
		cursor: 'pointer',
		padding: 0,
	} as CSSProperties,
	empty: { padding: '2px 8px 4px 18px', fontSize: 12, color: 'var(--rr-text-secondary)' } as CSSProperties,
	error: { padding: '2px 8px 4px 18px', fontSize: 12, color: 'var(--rr-error, #f44747)' } as CSSProperties,
};

/** Props for {@link GraphSidebar}. */
export interface GraphSidebarProps {
	/** The frame bridge (in-document calls by default; the channel in a tool mount). */
	bridge?: GraphSidebarBridge;
	/**
	 * Host-tracked selection (DevToolProps.activeDocKey): a saved connection id
	 * highlights that row, any other value clears it; undefined = the host
	 * cannot tell, so the frames' own active pushes decide.
	 */
	hostActiveDoc?: string | null;
}

/**
 * Graph Explorer sidebar: the saved-connection list, with add, edit and delete.
 *
 * @param props - {@link GraphSidebarProps}.
 */
const GraphSidebar: React.FC<GraphSidebarProps> = ({ bridge = localSidebarBridge, hostActiveDoc }) => {
	const { isConnected } = useShellConnection();
	const connections = useSavedConnections();
	const status = useSavedConnectionsStatus();
	const [hoveredId, setHoveredId] = useState<string | null>(null);
	const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
	const [openError, setOpenError] = useState<GraphOpenFailure | null>(null);
	const [peerActiveKey, setPeerActiveKey] = useState<string | null>(null);

	useEffect(() => bridge.subscribeActive(setPeerActiveKey), [bridge]);
	useEffect(() => bridge.subscribeError(setOpenError), [bridge]);

	// The host's selection wins when it has one: a saved id maps to its endpoint key.
	const hostConnection = useMemo(
		() => (typeof hostActiveDoc === 'string' ? connections.find((c) => c.id === hostActiveDoc) ?? null : null),
		[connections, hostActiveDoc],
	);
	const activeKey = hostActiveDoc === undefined ? peerActiveKey : hostConnection ? endpointForConnection(hostConnection).key : null;

	const open = (conn: SavedGraphConnection): void => {
		if (!isConnected) { setOpenError({ message: 'Not connected to a server.', connId: conn.id, chooseConnections: false }); return; }
		setOpenError(null);
		bridge.openConnection(conn);
	};

	const navMenu: ViewMenu = { entries: [{ id: 'newConnection', label: 'New Connection', icon: <BxPlus size={16} /> }] };

	return (
		<>
			<div style={styles.navSection}>
				<SidebarMenu menu={navMenu} activeId="" onSelect={(id) => { if (id === 'newConnection') bridge.openConnectionEditor(null); }} />
			</div>

			<div style={styles.section}>
				<div style={styles.sectionLabel}>Connections</div>
				{connections.length === 0 && <div style={styles.empty}>{status === 'ready' ? 'No connections yet.' : 'Loading connections…'}</div>}

				{connections.map((conn) => {
					const isActive = endpointForConnection(conn).key === activeKey;
					const isHovered = hoveredId === conn.id;
					const isConfirming = confirmDeleteId === conn.id;
					return (
						<div
							key={conn.id}
							role="button"
							tabIndex={0}
							title={`${conn.name} — pipeline: ${conn.pipelineName}`}
							style={styles.row(isActive, isHovered)}
							onClick={() => { if (!isConfirming) open(conn); }}
							// Only the row itself opens: a nested button's Enter/Space keeps its own meaning.
							onKeyDown={(e) => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ') && !isConfirming) { e.preventDefault(); open(conn); } }}
							onMouseEnter={() => setHoveredId(conn.id)}
							onMouseLeave={() => setHoveredId(null)}
							// Focus mirrors hover so keyboard users reach the row actions.
							onFocus={() => setHoveredId(conn.id)}
							onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setHoveredId((prev) => (prev === conn.id ? null : prev)); }}
						>
							<span style={styles.rowIcon(isActive)}><GraphIcon /></span>
							{isConfirming ? (
								<>
									<span style={{ ...styles.rowLabel, color: 'var(--rr-error, #f44747)' }}>Delete {conn.name}?</span>
									<button type="button" style={styles.rowAction} title="Confirm delete" aria-label={`Confirm delete ${conn.name}`} onClick={(e) => { e.stopPropagation(); deleteSavedConnection(conn.id); setConfirmDeleteId(null); }}>
										<BxCheck size={14} />
									</button>
									<button type="button" style={styles.rowAction} title="Cancel delete" aria-label="Cancel delete" onClick={(e) => { e.stopPropagation(); setConfirmDeleteId(null); }}>✕</button>
								</>
							) : (
								<>
									<span style={styles.rowLabel}>{conn.name}</span>
									{isHovered && (
										<>
											<button type="button" style={styles.rowAction} title="Edit connection" aria-label={`Edit ${conn.name}`} onClick={(e) => { e.stopPropagation(); bridge.openConnectionEditor(conn); }}>
												<BxEditAlt size={14} />
											</button>
											<button type="button" style={styles.rowAction} title="Delete connection" aria-label={`Delete ${conn.name}`} onClick={(e) => { e.stopPropagation(); setConfirmDeleteId(conn.id); }}>
												<BxTrash size={14} />
											</button>
										</>
									)}
								</>
							)}
						</div>
					);
				})}

				{openError && <div style={styles.error}>{openError.message}</div>}
			</div>
		</>
	);
};

/**
 * The sidebar as a host-mounted devToolSidebar — the tool's CONTROLLER: it
 * owns the list (loads it with the writer installed, commits every mutation,
 * publishes it as retained channel state) and follows the host's activeDocKey.
 */
export const GraphDevToolSidebar: React.FC<DevToolProps> = ({ channel, documents, activeDocKey }) => {
	const { client, isConnected } = useShellConnection();
	const bridge = useMemo(() => createSidebarToolBridge({ channel, ...(documents ? { documents } : {}) }), [channel, documents]);

	useEffect(() => {
		if (isConnected && client) void loadSavedConnections(client);
	}, [isConnected, client]);

	return <GraphSidebar bridge={bridge} {...(activeDocKey !== undefined ? { hostActiveDoc: activeDocKey } : {})} />;
};

export default GraphSidebar;
