// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Sidebar: the saved-connection list, with add, edit and delete.
 */

import React, { useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, BxEditAlt, BxPlus, BxTrash, Button, ConfirmDialog, SidebarMenu } from 'shell';
import type { ViewMenu } from 'shell';
import { deleteSavedConnection, useDeletingConnections, useSavedConnections, useSavedConnectionsStatus } from './connect';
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
	failures: { padding: '0 6px 8px', overflowWrap: 'anywhere' } as CSSProperties,
};

/** The add entry. */
const MENU: ViewMenu = { entries: [{ id: 'newConnection', label: 'New Connection', icon: <BxPlus size={16} /> }] };

/** A delete that failed: whose it was, and the sentence that says why. */
interface FailedDelete {
	/** The connection's id. */
	id: string;
	/** What to tell the user. */
	message: string;
}

/** What a dev-tool host's sidebar does itself. */
interface ToolSidebar {
	/** The connection whose document is in front. */
	activeId: string | null;
	/** Opens a connection in the host's own document. */
	onOpen: (conn: SavedVectorConnection) => void;
}

/**
 * Vector Explorer's sidebar.
 *
 * @param props.tool - Set in a dev-tool host, where the list can only be read.
 */
const VectorSidebar: React.FC<{ tool?: ToolSidebar }> = ({ tool }) => {
	const connections = useSavedConnections();
	const status = useSavedConnectionsStatus();
	const ownActiveId = activeConnection.useActiveKey();
	const activeId = tool ? tool.activeId : ownActiveId;
	const deletes = useDeletingConnections();
	// The connection whose delete dialog is open.
	const [asking, setAsking] = useState<SavedVectorConnection | null>(null);
	const [failures, setFailures] = useState<FailedDelete[]>([]);
	const dialogError = useRef<HTMLDivElement>(null);

	// A failure shows in its own dialog while that is open, else in the sidebar: it never opens or replaces a dialog.
	const askingFailure = failures.find((f) => f.id === asking?.id);
	const otherFailures = failures.filter((f) => f !== askingFailure);

	// The Delete button lost the focus when the write disabled it. Cancel takes it, so a stray Enter deletes nothing.
	useEffect(() => {
		if (askingFailure) dialogError.current?.closest('[role="dialog"]')?.querySelector('button')?.focus();
	}, [askingFailure]);

	/** Opens a connection's delete dialog, or closes the open one, and drops what its last try said. */
	const ask = (conn: SavedVectorConnection | null): void => {
		const id = (conn ?? asking)?.id;
		setFailures((all) => all.filter((f) => f.id !== id));
		setAsking(conn);
	};

	const confirmDelete = async (conn: SavedVectorConnection): Promise<void> => {
		const others = (all: FailedDelete[]): FailedDelete[] => all.filter((f) => f.id !== conn.id);
		setFailures(others);
		try {
			await deleteSavedConnection(conn.id);
		} catch (err) {
			const message = `"${conn.name}" could not be deleted: ${err instanceof Error ? err.message : String(err)}`;
			setFailures((all) => [...others(all), { id: conn.id, message }]);
			return;
		}
		setAsking((current) => (current?.id === conn.id ? null : current));
	};

	let notice: string | null = null;
	if (status === 'loading') notice = 'Loading connections…';
	else if (status === 'idle') notice = 'Connections are not loaded.';
	else if (connections.length === 0) notice = 'No connections yet.';

	return (
		<>
			{!tool && (
				<div style={styles.navSection}>
					<SidebarMenu menu={MENU} activeId="" onSelect={() => openConnectionEditor(null)} />
				</div>
			)}

			{otherFailures.length > 0 && (
				<div style={styles.failures}>
					<Banner variant="error">
						{otherFailures.map((f) => <div key={f.id}>{f.message}</div>)}
						<Button variant="ghost" small onClick={() => setFailures((all) => all.filter((f) => !otherFailures.includes(f)))}>Dismiss</Button>
					</Banner>
				</div>
			)}

			<div style={styles.section}>
				<div style={styles.sectionLabel}>Connections</div>
				{notice && <div style={styles.notice}>{notice}</div>}
				{connections.map((conn) => {
					const active = conn.id === activeId;
					return (
						<div key={conn.id} style={styles.row(active)}>
							<button type="button" style={styles.open} title={`${conn.storeNodeId} on ${conn.address}`} aria-current={active || undefined} onClick={() => (tool ? tool.onOpen(conn) : openConnection(conn))}>
								<span style={styles.icon}><VectorIcon /></span>
								<span style={styles.name}>{conn.name}</span>
							</button>
							{!tool && <Button variant="ghost" small iconOnly ariaLabel={`Edit ${conn.name}`} title="Edit connection" onClick={() => openConnectionEditor(conn)}><BxEditAlt size={14} /></Button>}
							{/* The store refuses a delete made before the list is loaded, so none is offered then. */}
							{!tool && <Button variant="ghost" small iconOnly ariaLabel={`Delete ${conn.name}`} title="Delete connection" disabled={status !== 'ready' || deletes.has(conn.id)} onClick={() => ask(conn)}><BxTrash size={14} /></Button>}
						</div>
					);
				})}
				{tool && <div style={styles.notice}>Add, edit and delete connections in the Vector Explorer app.</div>}
			</div>

			{asking && (
				<ConfirmDialog
					title="Delete connection?"
					message={
						<>
							{askingFailure && <div ref={dialogError} style={styles.banner}><Banner variant="error">{askingFailure.message}</Banner></div>}
							{`"${asking.name}" is removed from your list. The store and its documents are not touched.`}
						</>
					}
					confirmLabel={deletes.has(asking.id) ? 'Deleting…' : 'Delete'}
					destructive
					confirmDisabled={deletes.has(asking.id) || status !== 'ready'}
					onCancel={() => ask(null)}
					onConfirm={() => { void confirmDelete(asking); }}
				/>
			)}
		</>
	);
};

export default VectorSidebar;
