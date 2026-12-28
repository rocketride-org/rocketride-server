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
// SQL-UI — SIDEBAR (the saved-database list: the tool's CONTROLLER)
// =============================================================================
//
// The saved-database list IS the whole sidebar: every database the user
// has made renders as a row with hover edit/delete actions, "+ Add
// database" opens the editor document, and clicking a row opens the
// database's workbench document (direct mode materialises its temp tool
// pipeline). Deliberately NO schema tree here (2026-10-16) — tables belong
// to the workbench documents.
//
// All frame-owned effects (documents, overlays) go through the
// SqlSidebarBridge: straight calls in the full app, the tool channel in the
// host-mounted devToolSidebar (see sqlBridge.ts).
//
// A record saved by an older version is listed after the others with what
// it needs: to be set up again, in the editor, whose save replaces it. An
// open that was refused shows its sentence under the list with what can be
// done about it; the connection screen or the consent dialog it opens is a
// contained panel over this sidebar.
// =============================================================================

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import { useShellConnection, useOptionalWorkspace, useShellEvent } from 'shell';
import { Button, ConnectionPane, ConsentDialog, SidebarMenu, BxPlus, BxCheck, BxEditAlt, BxTrash } from 'shell';
import type { ConnectionPaneRequest, DevToolProps, ViewMenu } from 'shell';
import type { ConsentQuestion } from 'rocketride';
import {
	useSavedDatabases, useSavedDatabasesStatus, useSavedDatabasesFailure, useOutdatedDatabases, loadSavedDatabases, deleteSavedDatabase, upsertSavedDatabase, endpointKeyForDatabase, releaseDirectEndpoint, setDirectAppId,
} from './connect';
import type { DirectDatabase, OutdatedDatabase, SavedDatabase } from './connect';
import { localSidebarBridge, createSidebarToolBridge } from './sqlBridge';
import type { SqlOpenFailure, SqlSidebarBridge } from './sqlBridge';
import RefusalActions from './components/RefusalActions';
import { DatabaseIcon } from './icons';

// =============================================================================
// CONSTANTS
// =============================================================================

/** What an outdated record's row says under its label. */
export const OUTDATED_ROW_TEXT = 'Saved by an older version of SQL Explorer. None of its settings are used: set it up again.';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/**
	 * The sidebar's root: the containing block of the connection screen,
	 * which opens as a panel over the whole sidebar.
	 */
	root: {
		position: 'relative',
		display: 'flex',
		flexDirection: 'column',
		flex: 1,
		minHeight: 0,
		height: '100%',
	} as CSSProperties,

	/**
	 * Nav section above the Databases list — the app-builder sidebar's
	 * geometry. No horizontal padding: the SidebarMenu inside carries its own
	 * tree-list padding (2px 6px), so adding more here would indent the nav
	 * row past the database rows and break the shared left rhythm.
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

	/** One database row (the compact list-row family). */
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
		color: 'var(--rr-color-error)',
	} as CSSProperties,

	/** What a row needs, under it: a sentence and the action. */
	rowNeed: {
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 6,
		padding: '0 8px 4px 41px',
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** An open failure's actions, under its words. */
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
	 * document's key — a saved database id highlights that row and shows
	 * its schema; any other value (an editor doc, null for a non-SQL tab)
	 * clears both. undefined = the host cannot tell; the sidebar falls back
	 * to the frames' own active pushes.
	 */
	hostActiveDoc?: string | null;
}

/**
 * SQL Explorer sidebar: the saved-database list (with add/edit/delete),
 * the records that need to be set up again, and why the last open was
 * refused, with what can be done about it.
 *
 * Two mounts, one sidebar: AppLayout's `sidebar` slot in the full app (local
 * bridge), and the host's sidebar panel as a devToolSidebar (peer bridge).
 * Both are the list's owner realm, so a record is saved here directly.
 */
const SqlSidebar: React.FC<SqlSidebarProps> = ({ bridge = localSidebarBridge, hostActiveDoc }) => {
	const { client, isConnected } = useShellConnection();
	const databases = useSavedDatabases();
	const outdated = useOutdatedDatabases();
	const databasesStatus = useSavedDatabasesStatus();
	const loadFailure = useSavedDatabasesFailure();

	// Row hover + in-flight open (direct mode starts a pipeline — not instant).
	const [hoveredId, setHoveredId] = useState<string | null>(null);
	const [openingId, setOpeningId] = useState<string | null>(null);
	const [openError, setOpenError] = useState<SqlOpenFailure | null>(null);
	// Two-step inline delete: the row's trash click arms it, check confirms.
	// Inline (not a dialog) so it works identically in every mount — drawers
	// and tool webviews have no overlay-safe place to raise a confirm.
	const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
	// The connection screen a refused open's button opened, or null
	const [pane, setPane] = useState<ConnectionPaneRequest | null>(null);
	// The consent dialog a refused open's button opened, or null
	const [consent, setConsent] = useState<ConsentQuestion | null>(null);
	// The record whose consent request waits for an admin: opened again once one answers
	const [waitingDatabase, setWaitingDatabase] = useState<SavedDatabase | null>(null);

	// The database document currently focused in the frame — from the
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

	// The selection this sidebar follows. The host's signal wins when it has
	// one: a saved database's docKey maps to its endpoint key; anything
	// else fronted (an editor doc, another tool, a text file) clears the
	// selection outright — highlight AND schema tree.
	const hostDatabase = useMemo(
		() => (typeof hostActiveDoc === 'string' ? databases.find((c) => c.id === hostActiveDoc) ?? null : null),
		[databases, hostActiveDoc],
	);
	const activeKey = hostActiveDoc === undefined
		? peerActiveKey
		: (hostDatabase ? endpointKeyForDatabase(hostDatabase) : null);

	// A database coming to front settles an in-flight open (host-signal path).
	useEffect(() => { if (activeKey) setOpeningId(null); }, [activeKey]);

	// ── Open a database ────────────────────────────────────────────────────

	const openDatabase = useCallback((db: SavedDatabase) => {
		if (!isConnected) { setOpenError({ message: 'Not connected to a server.', databaseId: db.id }); return; }
		setOpenError(null);
		// An already-active database raises no focus change, so nothing
		// would clear the opening state — skip it and just re-focus.
		if (endpointKeyForDatabase(db) !== activeKey) setOpeningId(db.id);
		bridge.openDatabase(db);
	}, [bridge, isConnected, activeKey]);

	/**
	 * Removes a record from the list; one that could not be removed stays, with the reason under the list.
	 *
	 * @param entry - The record: a saved database or an outdated one.
	 * @returns Whether it was removed.
	 */
	const removeEntry = useCallback(async (entry: { id: string; name: string }): Promise<boolean> => {
		setOpenError(null);
		try {
			await deleteSavedDatabase(entry.id);
			return true;
		} catch (err) {
			setOpenError({ message: `${entry.name} could not be removed: ${err instanceof Error ? err.message : String(err)}`, databaseId: null });
			return false;
		}
	}, []);

	// The record a refused open is about, while the list still holds it
	const failedDatabase = openError?.databaseId ? databases.find((c) => c.id === openError.databaseId) : undefined;

	/**
	 * Continues on the connection the record's name finds now: the record is
	 * saved with that connection's owner, then opened again.
	 *
	 * @param updated - The record with the owner it found.
	 */
	const continueOn = useCallback((updated: DirectDatabase) => {
		upsertSavedDatabase(updated).then(
			() => openDatabase(updated),
			(err: unknown) => setOpenError({ message: `${updated.name} could not be saved: ${err instanceof Error ? err.message : String(err)}`, databaseId: updated.id }),
		);
	}, [openDatabase]);

	/** The connection screen saved or deleted a connection: it closes, and the refused record opens again. */
	const afterPaneChange = useCallback(() => {
		setPane(null);
		if (failedDatabase) openDatabase(failedDatabase);
	}, [failedDatabase, openDatabase]);

	/** The consent dialog allowed what was asked (or a connection of the person's own was saved): it closes, and the refused record opens again. */
	const afterConsent = useCallback(() => {
		setConsent(null);
		setWaitingDatabase(null);
		if (failedDatabase) openDatabase(failedDatabase);
	}, [failedDatabase, openDatabase]);

	/** A request was sent to the admins: the line under the list says when and to whom, and the record waits. */
	const consentWaiting = useCallback((words: string) => {
		if (failedDatabase) setWaitingDatabase(failedDatabase);
		setOpenError((failure) => (failure ? { ...failure, message: words } : failure));
	}, [failedDatabase]);

	// An admin's answer refreshes the person's account (the server pushes it to the one who asked):
	// the waiting record opens again, once; the server's start says whether it now runs. While the
	// dialog is still open, it is the dialog's to start again (afterConsent)
	useShellEvent('shell:accountUpdate', () => {
		if (!waitingDatabase || consent) return;
		const db = waitingDatabase;
		setWaitingDatabase(null);
		openDatabase(db);
	});

	// "+ Add database" as a stock SidebarMenu entry, mirroring the app-builder
	// sidebar's "+ New app" nav above its MY APPS list. No persistent selection
	// (activeId='').
	const navMenu: ViewMenu = {
		entries: [{ id: 'newDatabase', label: 'Add database', icon: <BxPlus size={16} /> }],
	};

	/**
	 * The hover and confirm actions of a row: edit (when it has an editor
	 * target) and a two-step delete.
	 *
	 * @param entry - The row's record: a saved database or an outdated one.
	 * @param onDelete - What confirming the delete does.
	 * @param onEdit - What edit does, when the row has it.
	 */
	const renderRowActions = (entry: { id: string; name: string }, onDelete: () => void, onEdit?: () => void): React.ReactNode => {
		if (confirmDeleteId === entry.id) {
			return (
				<>
					<span style={{ ...styles.rowLabel, color: 'var(--rr-color-error)' }}>Remove {entry.name}?</span>
					{/* Raw buttons: the shell's Button hands its click no event, and these sit in a row whose own click must not also fire */}
					<button
						type="button"
						style={styles.rowAction}
						title="Remove it from the list"
						aria-label={`Remove ${entry.name} from the list`}
						onClick={(e) => { e.stopPropagation(); onDelete(); setConfirmDeleteId(null); }}
					>
						<BxCheck size={14} />
					</button>
					<button
						type="button"
						style={styles.rowAction}
						title="Keep it"
						aria-label="Keep it"
						onClick={(e) => { e.stopPropagation(); setConfirmDeleteId(null); }}
					>
						✕
					</button>
				</>
			);
		}
		if (hoveredId !== entry.id || openingId === entry.id) return null;
		return (
			<>
				{/* Raw buttons, as above: inside a clickable row */}
				{onEdit && (
					<button
						type="button"
						style={styles.rowAction}
						title="Edit database"
						aria-label={`Edit ${entry.name}`}
						onClick={(e) => { e.stopPropagation(); onEdit(); }}
					>
						<BxEditAlt size={14} />
					</button>
				)}
				<button
					type="button"
					style={styles.rowAction}
					title="Remove from the list"
					aria-label={`Remove ${entry.name} from the list`}
					onClick={(e) => { e.stopPropagation(); setConfirmDeleteId(entry.id); }}
				>
					<BxTrash size={14} />
				</button>
			</>
		);
	};

	/**
	 * One row: the glyph, the label, and its actions, opening on click and on
	 * Enter or Space.
	 *
	 * @param entry - The row's record.
	 * @param props - Whether it is the active one, its tooltip, what opening it does, and its actions.
	 */
	const renderRow = (entry: { id: string; name: string }, props: { active: boolean; title: string; onOpen: () => void; actions: React.ReactNode }): React.ReactNode => {
		const isOpening = openingId === entry.id;
		const isConfirming = confirmDeleteId === entry.id;
		return (
			<div
				role="button"
				tabIndex={0}
				title={props.title}
				style={styles.row(props.active, hoveredId === entry.id)}
				onClick={() => { if (!isOpening && !isConfirming) props.onOpen(); }}
				// Only the ROW itself opens — the nested action buttons'
				// Enter/Space bubbles here and must keep its own meaning.
				onKeyDown={(e) => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ') && !isOpening && !isConfirming) { e.preventDefault(); props.onOpen(); } }}
				onMouseEnter={() => setHoveredId(entry.id)}
				onMouseLeave={() => setHoveredId(null)}
				// Focus mirrors hover so keyboard users reach the revealed
				// actions; blur only clears when focus leaves the row.
				onFocus={() => setHoveredId(entry.id)}
				onBlur={(e) => {
					if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setHoveredId((prev) => (prev === entry.id ? null : prev));
				}}
			>
				<span style={styles.rowIcon(props.active)}><DatabaseIcon /></span>
				{!isConfirming && <span style={styles.rowLabel}>{isOpening ? `${entry.name}…` : entry.name}</span>}
				{props.actions}
			</div>
		);
	};

	/**
	 * The row of a record saved by an older version: opening it, or its
	 * action, sets it up again in the editor.
	 *
	 * @param entry - The outdated record.
	 */
	const renderOutdated = (entry: OutdatedDatabase): React.ReactNode => (
		<React.Fragment key={entry.id}>
			{renderRow(entry, {
				active: false,
				title: `${entry.name} — needs to be set up again`,
				onOpen: () => bridge.openDatabaseEditor(entry),
				actions: renderRowActions(entry, () => void removeEntry(entry)),
			})}
			{/* Outside the row, so its action never also opens the row */}
			<div style={styles.rowNeed}>
				<span>{OUTDATED_ROW_TEXT}</span>
				<Button variant="ghost" small onClick={() => bridge.openDatabaseEditor(entry)}>Set up again</Button>
			</div>
		</React.Fragment>
	);

	return (
		<div style={styles.root}>
			{/* ── Navigation ────────────────────────────────────────────────── */}
			<div style={styles.navSection}>
				<SidebarMenu
					menu={navMenu}
					activeId=""
					onSelect={(id) => {
						if (id === 'newDatabase') bridge.openDatabaseEditor(null);
					}}
				/>
			</div>

			{/* ── Saved databases ───────────────────────────────────────────── */}
			<div style={styles.section}>
				<div style={styles.sectionLabel}>Databases</div>

				{loadFailure !== null && (
					<>
						<div style={styles.error}>Your saved databases could not be read: {loadFailure}</div>
						<div style={styles.errorAction}>
							<Button variant="ghost" small disabled={!isConnected || !client} onClick={() => { if (client) void loadSavedDatabases(client); }}>Try again</Button>
						</div>
					</>
				)}

				{loadFailure === null && databases.length === 0 && outdated.length === 0 && (
					<div style={styles.empty}>{databasesStatus === 'ready' ? 'No databases yet.' : 'Loading databases…'}</div>
				)}

				{databases.map((db) => (
					<React.Fragment key={db.id}>
						{renderRow(db, {
							active: endpointKeyForDatabase(db) === activeKey,
							title: db.mode === 'pipeline' ? `${db.name} — pipeline: ${db.pipelineName}` : `${db.name} — ${db.connection.name}${db.database ? ` · ${db.database}` : ''}`,
							onOpen: () => openDatabase(db),
							actions: renderRowActions(
								db,
								async () => {
									// Best-effort stop of a direct database's temp pipeline (the idle TTL reaps it
									// otherwise), once the record is gone: one that stays keeps its pipeline.
									if ((await removeEntry(db)) && db.mode === 'direct' && isConnected && client) void releaseDirectEndpoint(client, endpointKeyForDatabase(db));
								},
								() => bridge.openDatabaseEditor(db),
							),
						})}
					</React.Fragment>
				))}

				{outdated.map(renderOutdated)}

				{openError && <div style={styles.error}>{openError.message}</div>}
				{openError && (
					<div style={styles.errorAction}>
						<RefusalActions
							failure={openError}
							db={failedDatabase}
							small
							onOpenPane={setPane}
							onReviewConsent={setConsent}
							onContinue={continueOn}
							onPickAnother={(db) => { setOpenError(null); bridge.openDatabaseEditor(db); }}
						/>
					</div>
				)}
			</div>

			{/* No schema tree here by design (2026-10-16): the sidebar is the
			    database list alone — tables live in the workbench documents
			    (Overview, Query autocomplete, Diagram).

			    Add/edit opens the database-editor DOCUMENT (a top-level tab);
			    delete confirms inline on the row. The connection screen a
			    refused open's button opens is a contained panel over this
			    sidebar, never an overlay. */}
			<ConnectionPane request={pane} onClose={() => setPane(null)} onSaved={afterPaneChange} onDeleted={afterPaneChange} />
			{/* The consent dialog a refused open's button opens: contained over this sidebar too */}
			{consent && <ConsentDialog question={consent} onRun={afterConsent} onClose={() => setConsent(null)} onWaiting={consentWaiting} />}
		</div>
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
 * owns the saved-database list (loads it with persistence, commits every
 * mutation, publishes it as retained channel state) and follows the host's
 * activeDocKey to highlight the fronted database.
 */
export const SqlDevToolSidebar: React.FC<DevToolProps> = ({ channel, documents, activeDocKey }) => {
	const { client, isConnected } = useShellConnection();
	// Controller bridge: commits incoming saves, publishes the list as
	// retained channel state, and carries the sidebar's actions.
	const bridge = useMemo(() => createSidebarToolBridge({ channel, ...(documents ? { documents } : {}) }), [channel, documents]);

	// This realm starts the tool's temp pipelines (the frames resolve their
	// endpoints through it), so the host app's id is set here: a direct
	// database opened from the tool is attributed to the host app.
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
		if (isConnected && client) void loadSavedDatabases(client);
	}, [isConnected, client]);

	return <SqlSidebar bridge={bridge} {...(activeDocKey !== undefined ? { hostActiveDoc: activeDocKey } : {})} />;
};

export default SqlSidebar;
