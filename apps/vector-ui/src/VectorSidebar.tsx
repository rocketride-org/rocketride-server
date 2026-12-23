// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Sidebar: the saved-connection list, with add, edit and delete.
 */

import React, { useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, BxEditAlt, BxPlus, BxTrash, Button, ConfirmDialog, SidebarMenu } from 'shell';
import type { ViewMenu } from 'shell';
import { deleteSavedConnection, useSavedConnections, useSavedConnectionsStatus } from './connect';
import type { SavedVectorConnection } from './connect';
import { openConnection, openConnectionEditor } from './docs';
import { VectorIcon } from './icons';
import { activeConnection } from './navigation';

const styles = {
	navSection: { padding: '8px 0 12px', flexShrink: 0 } as CSSProperties,
	section: { padding: '2px 6px' } as CSSProperties,
	sectionLabel: { padding: '6px 8px 4px', fontSize: 11, fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.5px', color: 'var(--rr-text-secondary)' } as CSSProperties,
	notice: { padding: '2px 8px 4px 18px', fontSize: 12, color: 'var(--rr-text-secondary)' } as CSSProperties,
	row: (active: boolean): CSSProperties => ({
		display: 'flex',
		alignItems: 'center',
		paddingRight: 4,
		borderRadius: 5,
		color: active ? 'var(--rr-fg-list-active)' : 'var(--rr-text-primary)',
		background: active ? 'var(--rr-bg-list-active)' : 'transparent',
	}),
	open: {
		display: 'flex',
		alignItems: 'center',
		gap: 6,
		flex: 1,
		minWidth: 0,
		padding: '3px 4px 3px 18px',
		border: 'none',
		background: 'transparent',
		color: 'inherit',
		font: 'inherit',
		fontSize: 13,
		textAlign: 'left',
		cursor: 'pointer',
	} as CSSProperties,
	icon: { display: 'inline-flex', width: 17, height: 17, flexShrink: 0 } as CSSProperties,
	name: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } as CSSProperties,
	banner: { marginBottom: 12 } as CSSProperties,
};

/** The add entry. */
const MENU: ViewMenu = { entries: [{ id: 'newConnection', label: 'New Connection', icon: <BxPlus size={16} /> }] };

/** The delete dialog: whose it is, and what its write has said so far. */
interface DeleteDialog {
	/** The connection to delete. */
	conn: SavedVectorConnection;
	/** The write is on its way. */
	busy?: boolean;
	/** Why the last try failed. */
	error?: string;
}

/** Vector Explorer's sidebar. */
const VectorSidebar: React.FC = () => {
	const connections = useSavedConnections();
	const status = useSavedConnectionsStatus();
	const activeId = activeConnection.useActiveKey();
	const [deleting, setDeleting] = useState<DeleteDialog | null>(null);

	// Cancel only hides a dialog whose write is on its way (a write has no deadline), so a failure opens it again.
	const confirmDelete = async (conn: SavedVectorConnection): Promise<void> => {
		setDeleting({ conn, busy: true });
		try {
			await deleteSavedConnection(conn.id);
		} catch (err) {
			setDeleting({ conn, error: `"${conn.name}" could not be deleted: ${err instanceof Error ? err.message : String(err)}` });
			return;
		}
		setDeleting((current) => (current?.conn.id === conn.id ? null : current));
	};

	let notice: string | null = null;
	if (status === 'loading') notice = 'Loading connections…';
	else if (status === 'idle') notice = 'Connections are not loaded.';
	else if (connections.length === 0) notice = 'No connections yet.';

	return (
		<>
			<div style={styles.navSection}>
				<SidebarMenu menu={MENU} activeId="" onSelect={() => openConnectionEditor(null)} />
			</div>

			<div style={styles.section}>
				<div style={styles.sectionLabel}>Connections</div>
				{notice && <div style={styles.notice}>{notice}</div>}
				{connections.map((conn) => {
					const active = conn.id === activeId;
					return (
						<div key={conn.id} style={styles.row(active)}>
							<button type="button" style={styles.open} title={`${conn.storeNodeId} on ${conn.address}`} aria-current={active || undefined} onClick={() => openConnection(conn)}>
								<span style={styles.icon}><VectorIcon /></span>
								<span style={styles.name}>{conn.name}</span>
							</button>
							<Button variant="ghost" small iconOnly ariaLabel={`Edit ${conn.name}`} title="Edit connection" onClick={() => openConnectionEditor(conn)}><BxEditAlt size={14} /></Button>
							{/* The store refuses a delete made before the list is loaded, so none is offered then. */}
							<Button variant="ghost" small iconOnly ariaLabel={`Delete ${conn.name}`} title="Delete connection" disabled={status !== 'ready'} onClick={() => setDeleting({ conn })}><BxTrash size={14} /></Button>
						</div>
					);
				})}
			</div>

			{deleting && (
				<ConfirmDialog
					title="Delete connection?"
					message={
						<>
							{deleting.error && <div style={styles.banner}><Banner variant="error">{deleting.error}</Banner></div>}
							{`"${deleting.conn.name}" is removed from your list. The store and its documents are not touched.`}
						</>
					}
					confirmLabel={deleting.busy ? 'Deleting…' : 'Delete'}
					destructive
					confirmDisabled={deleting.busy || status !== 'ready'}
					onCancel={() => setDeleting(null)}
					onConfirm={() => { void confirmDelete(deleting.conn); }}
				/>
			)}
		</>
	);
};

export default VectorSidebar;
