// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * FolderRail: the folders of a store's documents, beside their list. A path
 * that documents are stored under lists them; a folder that only leads to such
 * paths opens and closes, because the store is asked for one exact path.
 */

import React, { useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import { BxChevronDown, BxChevronRight, Button } from 'shell';
import { foldersOf } from './folders';
import type { Folder } from './folders';

const styles = {
	rail: { flex: '0 0 230px', minWidth: 0, overflow: 'auto', paddingRight: 8, borderRight: '1px solid var(--rr-border)' } as CSSProperties,
	list: { listStyle: 'none', margin: 0, padding: 0 } as CSSProperties,
	row: (depth: number, chosen: boolean): CSSProperties => ({
		display: 'flex',
		alignItems: 'center',
		paddingLeft: depth * 12,
		borderRadius: 5,
		color: chosen ? 'var(--rr-fg-list-active)' : 'var(--rr-text-primary)',
		background: chosen ? 'var(--rr-bg-list-active)' : 'transparent',
	}),
	button: {
		display: 'flex',
		alignItems: 'center',
		gap: 4,
		minWidth: 0,
		padding: '3px 4px',
		border: 'none',
		background: 'transparent',
		color: 'inherit',
		font: 'inherit',
		fontSize: 13,
		textAlign: 'left',
		cursor: 'pointer',
	} as CSSProperties,
	wide: { flex: 1 } as CSSProperties,
	// Where a folder has its arrow, so names line up.
	noArrow: { paddingLeft: 24 } as CSSProperties,
	name: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } as CSSProperties,
	note: { padding: '8px 4px', fontSize: 12, overflowWrap: 'anywhere' } as CSSProperties,
};

/** What the rail shows and does. */
export interface FolderRailProps {
	/** The paths documents are stored under, as far as they were read. */
	paths: string[];
	/** Whether the store may hold more paths. */
	more: boolean;
	/** Why the last read of the paths failed, or empty. */
	error: string;
	/** Whether the paths are being read. */
	reading: boolean;
	/** The path whose documents are listed; undefined for all. */
	chosen: string | undefined;
	/** Lists the documents of a path, or all of them. */
	onChoose: (path: string | undefined) => void;
	/** Reads more paths. */
	onMore: () => void;
}

/**
 * The rail.
 *
 * @param props - {@link FolderRailProps}.
 */
const FolderRail: React.FC<FolderRailProps> = ({ paths, more, error, reading, chosen, onChoose, onMore }) => {
	const folders = useMemo(() => foldersOf(paths), [paths]);
	const [open, setOpen] = useState<ReadonlySet<string>>(new Set());

	const toggle = (key: string): void => setOpen((was) => {
		const now = new Set(was);
		if (!now.delete(key)) now.add(key);
		return now;
	});

	const entry = (folder: Folder, depth: number): React.ReactNode => {
		const isFolder = folder.children.length > 0;
		const expanded = isFolder && open.has(folder.key);
		const arrow = expanded ? <BxChevronDown size={16} /> : <BxChevronRight size={16} />;
		const name = <span style={styles.name}>{folder.name}</span>;
		const active = folder.stored && folder.key === chosen;
		return (
			<li key={folder.key}>
				<div style={styles.row(depth, active)}>
					{isFolder && (
						<button type="button" style={folder.stored ? styles.button : { ...styles.button, ...styles.wide }} title={folder.key} aria-expanded={expanded} aria-label={folder.stored ? `Folders in ${folder.name}` : undefined} onClick={() => toggle(folder.key)}>
							{arrow}
							{!folder.stored && name}
						</button>
					)}
					{folder.stored && (
						<button type="button" style={{ ...styles.button, ...styles.wide, ...(!isFolder && styles.noArrow) }} title={folder.key} aria-current={active || undefined} onClick={() => onChoose(folder.key)}>{name}</button>
					)}
				</div>
				{expanded && <ul style={styles.list}>{folder.children.map((child) => entry(child, depth + 1))}</ul>}
			</li>
		);
	};

	return (
		<nav aria-label="Folders" style={styles.rail}>
			<ul style={styles.list}>
				<li>
					<div style={styles.row(0, chosen === undefined)}>
						<button type="button" style={{ ...styles.button, ...styles.wide }} aria-current={chosen === undefined || undefined} onClick={() => onChoose(undefined)}>All documents</button>
					</div>
				</li>
				{folders.map((folder) => entry(folder, 0))}
			</ul>
			{error && <div role="alert" style={styles.note}>The folders could not be read. {error}</div>}
			{more && (
				<div style={styles.note}>
					<div>The first {paths.length.toLocaleString()} paths are shown.</div>
					<Button small variant="secondary" disabled={reading} disabledReason="Loading…" onClick={onMore}>Show more</Button>
				</div>
			)}
		</nav>
	);
};

export default FolderRail;
