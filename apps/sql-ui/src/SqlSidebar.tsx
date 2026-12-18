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
// SQL-UI — SIDEBAR (the saved-connection list: the tool's CONTROLLER)
// =============================================================================
//
// The saved-connection list IS the whole sidebar: every connection the user
// has made renders as a row with hover edit/delete actions, "+ New
// Connection" opens the editor document, and clicking a row opens the
// connection's workbench document (direct mode materialises its temp tool
// pipeline). Deliberately NO schema tree here (2026-10-16) — tables belong
// to the workbench documents.
//
// All frame-owned effects (documents, overlays) go through the
// SqlSidebarBridge: straight calls in the full app, the tool channel in the
// host-mounted devToolSidebar (see sqlBridge.ts).
//
// This is the owner realm of the list, so it is also where a record that
// still holds a password moves into a keyring connection (connect/keyring.ts):
// one record from its row, or every one from the banner shown while any
// record holds a password. Apps run in the shell's realm and can all read
// the user store, so the banner shows whichever record is open.
// =============================================================================

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { useShellConnection, useOptionalWorkspace } from 'shell';
import { Banner, Button, SidebarMenu, BxPlus, BxCheck, BxEditAlt, BxTrash } from 'shell';
import type { DevToolProps, ViewMenu } from 'shell';
import {
	useSavedConnections, useSavedConnectionsStatus, loadSavedConnections, deleteSavedConnection, endpointKeyForConnection, releaseDirectEndpoint, setDirectAppId,
	MOVE_BANNER_TEXT, MOVE_ONE_LABEL, anyHoldsPassword, claimMoves, failuresNeedOwnBanner, connectionNeed, getSavedConnections, keyringFromClient, moveAllToConnections, refreshListedConnections,
	replaceSavedConnectionIfUnchanged, useListedConnectionIds,
} from './connect';
import type { MoveFailure, SavedSqlConnection } from './connect';
import { CHOOSE_CONNECTIONS } from 'shared/tools/pipelines/authRequired';
import { localSidebarBridge, createSidebarToolBridge } from './sqlBridge';
import type { SqlOpenFailure, SqlSidebarBridge } from './sqlBridge';
import { DatabaseIcon } from './icons';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/**
	 * Nav section above the Connections list — the app-builder sidebar's
	 * geometry. No horizontal padding: the SidebarMenu inside carries its own
	 * tree-list padding (2px 6px), so adding more here would indent the nav
	 * row past the connection rows and break the shared left rhythm.
	 */
	navSection: {
		padding: '8px 0 12px',
		flexShrink: 0,
	} as CSSProperties,

	/** Section container padding (the SidebarMenu geometry). */
	section: {
		padding: '2px 6px',
	} as CSSProperties,

	/** Uppercase section header. */
	sectionLabel: {
		padding: '6px 8px 4px',
		fontSize: 11,
		fontWeight: 600,
		textTransform: 'uppercase',
		letterSpacing: '0.5px',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** One connection row (the compact list-row family). */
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

	/** Leading glyph slot. */
	rowIcon: (active: boolean): CSSProperties => ({
		display: 'inline-flex',
		alignItems: 'center',
		justifyContent: 'center',
		width: 17,
		height: 17,
		flexShrink: 0,
		color: active ? 'inherit' : 'var(--rr-text-secondary)',
	}),

	/** Row label (fills so the actions right-align). */
	rowLabel: {
		flex: 1,
		overflow: 'hidden',
		textOverflow: 'ellipsis',
		whiteSpace: 'nowrap',
	} as CSSProperties,

	/** Hover action button (edit / delete). */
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

	/** Muted empty-list line. */
	empty: {
		padding: '2px 8px 4px 18px',
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** Open-failure line under the list. */
	error: {
		padding: '2px 8px 4px 18px',
		fontSize: 12,
		color: 'var(--rr-error, #f44747)',
	} as CSSProperties,

	/** The passwords banner, above the list (prominent: full sidebar width). */
	bannerWrap: {
		padding: '0 8px 12px',
		flexShrink: 0,
	} as CSSProperties,

	/** The banner's action row, under its sentence. */
	bannerAction: {
		marginTop: 8,
	} as CSSProperties,

	/** One record that could not be moved, under the banner's sentence. */
	moveFailure: {
		marginTop: 6,
		fontSize: 12,
	} as CSSProperties,

	/** A record's keyring state under its row: what it needs and the action. */
	rowNeed: {
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 6,
		padding: '0 8px 4px 41px',
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** An open failure's action, beside its words. */
	errorAction: {
		padding: '0 8px 4px 18px',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link SqlSidebar}. */
export interface SqlSidebarProps {
	/** The frame bridge (in-document calls by default; peer in a tool mount). */
	bridge?: SqlSidebarBridge;
	/**
	 * Host-tracked selection (DevToolProps.activeDocKey): the fronted SQL
	 * document's key — a saved connection id highlights that row and shows
	 * its schema; any other value (an editor doc, null for a non-SQL tab)
	 * clears both. undefined = the host cannot tell; the sidebar falls back
	 * to the frames' own active pushes.
	 */
	hostActiveDoc?: string | null;
}

/**
 * SQL Explorer sidebar: the saved-connection list (with add/edit/delete) on
 * top, and — while a connection document is active — the stock Explorer tree
 * showing that connection's tables. Clicking a table opens its record drawer
 * in the active workbench's Overview page.
 *
 * Two mounts, one sidebar: AppLayout's `sidebar` slot in the full app (local
 * bridge), and the host's sidebar panel as a devToolSidebar (peer bridge).
 */
const SqlSidebar: React.FC<SqlSidebarProps> = ({ bridge = localSidebarBridge, hostActiveDoc }) => {
	const { client, isConnected } = useShellConnection();
	const connections = useSavedConnections();
	const connectionsStatus = useSavedConnectionsStatus();

	// Row hover + in-flight open (direct mode starts a pipeline — not instant).
	const [hoveredId, setHoveredId] = useState<string | null>(null);
	const [openingId, setOpeningId] = useState<string | null>(null);
	const [openError, setOpenError] = useState<SqlOpenFailure | null>(null);
	// Two-step inline delete: the row's trash click arms it, check confirms.
	// Inline (not a dialog) so it works identically in every mount — drawers
	// and tool webviews have no overlay-safe place to raise a confirm.
	const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

	// The connection document currently focused in the frame — from the
	// bridge: the navigation store in-app, the frame's pushes as a tool.
	const [peerActiveKey, setPeerActiveKey] = useState<string | null>(null);
	useEffect(() => bridge.subscribeActive((key) => {
		setPeerActiveKey(key);
		// Any focus change settles an in-flight open (success path).
		setOpeningId(null);
	}), [bridge]);

	// Open failures arrive from wherever the resolve ran (frame or local).
	useEffect(() => bridge.subscribeError((failure) => {
		setOpenError(failure);
		setOpeningId(null);
	}), [bridge]);

	// ── Keyring state ────────────────────────────────────────────────────────

	// The person's own connections, re-read on connect and whenever the list
	// changes (a save may have created one), so a record whose connection was
	// deleted shows that it needs one.
	const listedIds = useListedConnectionIds();
	useEffect(() => {
		if (isConnected && client) void refreshListedConnections(keyringFromClient(client));
	}, [isConnected, client, connections]);

	// Moves in flight (one record from its row, or all from the banner) and
	// the records the last moves could not take, each named. The ref is the
	// claim itself, read and written synchronously so a second click before
	// the next render can never start a second move of the same record; the
	// state mirrors it for rendering.
	const inFlight = useRef<Set<string>>(new Set());
	const [movingIds, setMovingIds] = useState<ReadonlySet<string>>(() => new Set());
	const [movingAll, setMovingAll] = useState(false);
	const [moveFailures, setMoveFailures] = useState<MoveFailure[]>([]);
	const showBanner = anyHoldsPassword(connections);

	/**
	 * Moves records into keyring connections, each its own create-and-rewrite
	 * committed in this (the owner) realm, written only over the record the
	 * move began from and counted only once written. A record that fails is
	 * named under the banner; the others go on. No record is in two moves at
	 * once, and "Move all" waits until no row move is in flight.
	 *
	 * @param records - The records to move (those holding no password are skipped).
	 * @param all - True for the banner's "Move all".
	 */
	const moveRecords = useCallback(async (records: readonly SavedSqlConnection[], all: boolean): Promise<void> => {
		if (!isConnected || !client) return;
		// Step 1: claim the records no other move holds, and disable their actions
		const claimed = claimMoves(records, inFlight.current, all);
		if (claimed.length === 0) return;
		const ids = claimed.map((conn) => conn.id);
		setMovingIds(new Set(inFlight.current));
		if (all) setMovingAll(true);
		try {
			// Step 2: each record's create-and-rewrite; failures come back named
			const failures = await moveAllToConnections(keyringFromClient(client), claimed, replaceSavedConnectionIfUnchanged);
			// Step 3: the moved records leave the failure list; the failed ones replace their old entries
			setMoveFailures((prev) => [...prev.filter((f) => !ids.includes(f.id)), ...failures]);
		} finally {
			ids.forEach((id) => inFlight.current.delete(id));
			setMovingIds(new Set(inFlight.current));
			if (all) setMovingAll(false);
		}
	}, [isConnected, client]);

	// The selection this sidebar follows. The host's signal wins when it has
	// one: a saved connection's docKey maps to its endpoint key; anything
	// else fronted (an editor doc, another tool, a text file) clears the
	// selection outright — highlight AND schema tree.
	const hostConnection = useMemo(
		() => (typeof hostActiveDoc === 'string' ? connections.find((c) => c.id === hostActiveDoc) ?? null : null),
		[connections, hostActiveDoc],
	);
	const activeKey = hostActiveDoc === undefined
		? peerActiveKey
		: (hostConnection ? endpointKeyForConnection(hostConnection) : null);

	// A connection coming to front settles an in-flight open (host-signal path).
	useEffect(() => { if (activeKey) setOpeningId(null); }, [activeKey]);

	// ── Open a connection ────────────────────────────────────────────────────

	const openConnection = useCallback((conn: SavedSqlConnection) => {
		if (!isConnected) { setOpenError({ message: 'Not connected to a server.', connId: conn.id, chooseConnections: false }); return; }
		setOpenError(null);
		// A record with no connection it can use cannot open: its editor is
		// where a connection is chosen or created (or its password moved)
		if (connectionNeed(conn, listedIds) !== 'ready') {
			bridge.openConnectionEditor(conn);
			return;
		}
		// An already-active connection raises no focus change, so nothing
		// would clear the opening state — skip it and just re-focus.
		if (endpointKeyForConnection(conn) !== activeKey) setOpeningId(conn.id);
		bridge.openConnection(conn);
	}, [bridge, isConnected, activeKey, listedIds]);

	// "Choose connections" on a refused open: the record's editor, where its
	// connection is chosen. The resolver chooses the record's connection for
	// its node before every start, so a choice made anywhere else would be
	// replaced on the next open.
	const chooseFor = openError?.chooseConnections && openError.connId ? connections.find((c) => c.id === openError.connId) ?? null : null;

	// "+ New Connection" as a stock SidebarMenu entry, mirroring the app-builder
	// sidebar's "+ New app" nav above its MY APPS list. No persistent selection
	// (activeId='').
	const navMenu: ViewMenu = {
		entries: [{ id: 'newConnection', label: 'New Connection', icon: <BxPlus size={16} /> }],
	};

	return (
		<>
			{/* ── Navigation ────────────────────────────────────────────────── */}
			<div style={styles.navSection}>
				<SidebarMenu
					menu={navMenu}
					activeId=""
					onSelect={(id) => {
						if (id === 'newConnection') bridge.openConnectionEditor(null);
					}}
				/>
			</div>

			{/* ── Saved passwords ───────────────────────────────────────────── */}
			{/* Shown whenever ANY record still holds a password, not only an
			    open one: every app the user runs can read the store. */}
			{showBanner && (
				<div style={styles.bannerWrap}>
					<Banner variant="warning">
						<div>{MOVE_BANNER_TEXT}</div>
						{moveFailures.map((failure) => (
							<div key={failure.id} style={styles.moveFailure}>Could not move {failure.name}: {failure.message}</div>
						))}
						<div style={styles.bannerAction}>
							<Button variant="primary" small onClick={() => { void moveRecords(getSavedConnections(), true); }} disabled={movingAll || movingIds.size > 0 || !isConnected}>
								{movingAll ? 'Moving…' : 'Move all'}
							</Button>
						</div>
					</Banner>
				</div>
			)}

			{/* ── Move failures, once no record holds a password ────────────── */}
			{/* The password banner is gone with the last such record, but what
			    its moves could not do must still be seen until dismissed. */}
			{failuresNeedOwnBanner(moveFailures.length, showBanner) && (
				<div style={styles.bannerWrap}>
					<Banner variant="warning">
						{moveFailures.map((failure) => (
							<div key={failure.id} style={styles.moveFailure}>Could not move {failure.name}: {failure.message}</div>
						))}
						<div style={styles.bannerAction}>
							<Button variant="ghost" small onClick={() => setMoveFailures([])}>Dismiss</Button>
						</div>
					</Banner>
				</div>
			)}

			{/* ── Saved connections ─────────────────────────────────────────── */}
			<div style={styles.section}>
				<div style={styles.sectionLabel}>Connections</div>

				{connections.length === 0 && (
					<div style={styles.empty}>{connectionsStatus === 'ready' ? 'No connections yet.' : 'Loading connections…'}</div>
				)}

				{connections.map((conn) => {
					const isActive = endpointKeyForConnection(conn) === activeKey;
					const isHovered = hoveredId === conn.id;
					const isOpening = openingId === conn.id;
					const isConfirming = confirmDeleteId === conn.id;
					const need = connectionNeed(conn, listedIds);
					return (
						<React.Fragment key={conn.id}>
							<div
								role="button"
								tabIndex={0}
								title={conn.mode === 'pipeline' ? `${conn.name} — pipeline: ${conn.pipelineName}` : `${conn.name} — direct (${conn.provider})`}
								style={styles.row(isActive, isHovered)}
								onClick={() => { if (!isOpening && !isConfirming) openConnection(conn); }}
								// Only the ROW itself opens — the nested action buttons'
								// Enter/Space bubbles here and must keep its own meaning.
								onKeyDown={(e) => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ') && !isOpening && !isConfirming) { e.preventDefault(); openConnection(conn); } }}
								onMouseEnter={() => setHoveredId(conn.id)}
								onMouseLeave={() => setHoveredId(null)}
								// Focus mirrors hover so keyboard users reach the revealed
								// actions; blur only clears when focus leaves the row.
								onFocus={() => setHoveredId(conn.id)}
								onBlur={(e) => {
									if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setHoveredId((prev) => (prev === conn.id ? null : prev));
								}}
							>
								<span style={styles.rowIcon(isActive)}><DatabaseIcon /></span>
								{isConfirming ? (
									<>
										<span style={{ ...styles.rowLabel, color: 'var(--rr-error, #f44747)' }}>Delete {conn.name}?</span>
										<button
											type="button"
											style={styles.rowAction}
											title="Confirm delete"
											aria-label={`Confirm delete ${conn.name}`}
											onClick={(e) => {
												e.stopPropagation();
												// Best-effort stop of a direct connection's temp
												// pipeline; the idle TTL reaps it otherwise.
												if (conn.mode === 'direct' && isConnected && client) void releaseDirectEndpoint(client, endpointKeyForConnection(conn));
												deleteSavedConnection(conn.id);
												setConfirmDeleteId(null);
											}}
										>
											<BxCheck size={14} />
										</button>
										<button
											type="button"
											style={styles.rowAction}
											title="Cancel delete"
											aria-label="Cancel delete"
											onClick={(e) => { e.stopPropagation(); setConfirmDeleteId(null); }}
										>
											✕
										</button>
									</>
								) : (
									<>
										<span style={styles.rowLabel}>{isOpening ? `${conn.name}…` : conn.name}</span>
										{/* Hover/focus actions: modify / delete. */}
										{isHovered && !isOpening && (
											<>
												<button
													type="button"
													style={styles.rowAction}
													title="Edit connection"
													aria-label={`Edit ${conn.name}`}
													onClick={(e) => { e.stopPropagation(); bridge.openConnectionEditor(conn); }}
												>
													<BxEditAlt size={14} />
												</button>
												<button
													type="button"
													style={styles.rowAction}
													title="Delete connection"
													aria-label={`Delete ${conn.name}`}
													onClick={(e) => { e.stopPropagation(); setConfirmDeleteId(conn.id); }}
												>
													<BxTrash size={14} />
												</button>
											</>
										)}
									</>
								)}
							</div>
							{/* The record's keyring state, outside the row so its
							    action never also opens the row. */}
							{need === 'move' && conn.mode === 'direct' && (
								<div style={styles.rowNeed}>
									<Button variant="ghost" small title="Create a connection from this record's login and remove its password from your workspace settings" onClick={() => { void moveRecords([conn], false); }} disabled={movingIds.has(conn.id) || !isConnected}>
										{movingIds.has(conn.id) ? 'Moving…' : MOVE_ONE_LABEL}
									</Button>
								</div>
							)}
							{need === 'needs-connection' && (
								<div style={styles.rowNeed}>
									<span>Needs a connection</span>
									<Button variant="ghost" small onClick={() => bridge.openConnectionEditor(conn)}>Choose or create one</Button>
								</div>
							)}
						</React.Fragment>
					);
				})}

				{openError && <div style={styles.error}>{openError.message}</div>}
				{chooseFor && (
					<div style={styles.errorAction}>
						<Button variant="ghost" small onClick={() => { setOpenError(null); bridge.openConnectionEditor(chooseFor); }}>{CHOOSE_CONNECTIONS}</Button>
					</div>
				)}
			</div>

			{/* No schema tree here by design (2026-10-16): the sidebar is the
			    connection list alone — tables live in the workbench documents
			    (Overview, Query autocomplete, Diagram).

			    Add/edit opens the connection-editor DOCUMENT (a top-level tab);
			    delete confirms inline on the row. No overlays are raised from
			    this subtree — it has no overlay-safe host (compact drawer
			    transform in-app, a ~300px webview as a tool). */}
		</>
	);
};

// =============================================================================
// DEV-TOOL SIDEBAR — the same sidebar in the host's sidebar panel
// =============================================================================

/**
 * The host's active app id, or undefined on a host that has no workspace.
 *
 * As a dev tool the SQL surface runs inside a HOST app, and the temp
 * pipelines it starts are attributed to that app (the one the user opened).
 * The VS Code sidebar mounts this component outside a `WorkspaceProvider`,
 * where `useWorkspace()` throws, so the read goes through the shell's
 * `useOptionalWorkspace()`: null there, and a host without a workspace has
 * no active app, which sends no `appId`.
 *
 * @returns The active app id, or undefined.
 */
function useHostAppId(): string | undefined {
	return useOptionalWorkspace()?.activeAppId || undefined;
}

/**
 * The sidebar as a host-mounted devToolSidebar — the tool's CONTROLLER: it
 * owns the saved-connection list (loads it with persistence, commits every
 * mutation, publishes it as retained channel state) and follows the host's
 * activeDocKey to highlight the fronted connection.
 */
export const SqlDevToolSidebar: React.FC<DevToolProps> = ({ channel, documents, activeDocKey }) => {
	const { client, isConnected } = useShellConnection();
	// Controller bridge: commits incoming saves, publishes the list as
	// retained channel state, and carries the sidebar's actions.
	const bridge = useMemo(() => createSidebarToolBridge({ channel, ...(documents ? { documents } : {}) }), [channel, documents]);

	// This realm starts the tool's temp pipelines (the frames resolve their
	// endpoints through it), so the host app's id is set here: a direct
	// connection opened from the tool is attributed to the host app.
	const hostAppId = useHostAppId();
	useEffect(() => {
		setDirectAppId(hostAppId);
		return () => setDirectAppId(undefined);
	}, [hostAppId]);

	// This is the OWNER realm: load the list from the server store with the
	// persistence writer installed. Every mutation — inline delete here,
	// editor saves arriving over the channel — commits in this realm, and
	// each commit republishes the state topic to every document.
	useEffect(() => {
		if (isConnected && client) void loadSavedConnections(client);
	}, [isConnected, client]);

	return <SqlSidebar bridge={bridge} {...(activeDocKey !== undefined ? { hostActiveDoc: activeDocKey } : {})} />;
};

export default SqlSidebar;
