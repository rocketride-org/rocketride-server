// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// NOT ON YOUR DESKTOP: team and workspace apps a search found outside the groups
// =============================================================================
//
// Under the tiles while a search is on: each app's icon, name and where it
// reaches the person from, then its one button. "Add to my Desktop" adds it;
// a paid app that does not reach the person yet gets the host's Request
// permission instead, and is left out when the host draws none (never an Add
// the server would refuse). Which button a row gets is worked out in
// findDesktop.ts.

import React, { useState, type CSSProperties } from 'react';
import { Button } from '../../components/button/Button';
import { showToast } from '../../components/toast/Toast';
import { sourceLine, type FindEntry, type OffDesktopRow } from './findDesktop';
import type { DesktopApp } from './types';

// =============================================================================
// STYLES
// =============================================================================

/** The icon's side, in pixels. */
const ICON_SIZE = 40;

const S = {
	section: {
		width: '100%',
		maxWidth: 1080,
		textAlign: 'left' as const,
	} as CSSProperties,

	heading: {
		margin: '0 0 8px',
		fontSize: 16,
		fontWeight: 700,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	list: {
		listStyle: 'none',
		margin: 0,
		padding: 0,
	} as CSSProperties,

	row: {
		display: 'flex',
		alignItems: 'center',
		padding: '8px 0',
		borderTop: '1px solid var(--rr-border)',
	} as CSSProperties,

	icon: {
		flex: `0 0 ${ICON_SIZE}px`,
		width: ICON_SIZE,
		height: ICON_SIZE,
		borderRadius: 10,
		overflow: 'hidden',
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		backgroundColor: 'var(--rr-bg-surface-alt)',
		color: 'var(--rr-text-secondary)',
		fontSize: 16,
		fontWeight: 700,
		marginRight: 12,
	} as CSSProperties,

	iconImg: {
		width: '100%',
		height: '100%',
		objectFit: 'cover' as const,
	} as CSSProperties,

	text: {
		flex: 1,
		minWidth: 0,
		marginRight: 12,
	} as CSSProperties,

	name: {
		fontSize: 14,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
		whiteSpace: 'nowrap' as const,
		overflow: 'hidden',
		textOverflow: 'ellipsis',
	} as CSSProperties,

	source: {
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	action: {
		flexShrink: 0,
	} as CSSProperties,
};

// =============================================================================
// COMPONENTS
// =============================================================================

/** Props for {@link FindOffDesktop}. */
export interface IFindOffDesktopProps {
	/** The rows, from offDesktopRows. */
	rows: readonly OffDesktopRow[];
	/** The workspace's name, for "In <workspace>". */
	workspaceName?: string;
	/** The Desktop's icon override, passed through. */
	resolveIcon?: (app: DesktopApp) => string | undefined;
	/** Adds an app to the person's Desktop. */
	onAdd: (appId: string) => Promise<void> | void;
	/** Draws Request permission for a row that needs it; absent, those rows are left out. */
	renderRequest?: (entry: FindEntry) => React.ReactNode;
}

/** Props for {@link AddButton}. */
interface IAddButtonProps {
	entry: FindEntry;
	onAdd: (appId: string) => Promise<void> | void;
}

/**
 * "Add to my Desktop": disabled while the add is on its way, and again
 * usable if it fails. The row goes away by itself once the app is on the
 * Desktop.
 *
 * @param props - {@link IAddButtonProps}.
 * @returns The button.
 */
function AddButton({ entry, onAdd }: IAddButtonProps): React.ReactElement {
	const [busy, setBusy] = useState(false);
	const add = () => {
		setBusy(true);
		new Promise<void>((resolve) => resolve(onAdd(entry.id))).catch((err) => {
			console.log(`[desktop] add ${entry.id} failed:`, err);
			showToast(`Couldn't add ${entry.name}. Try again.`);
			setBusy(false);
		});
	};
	return (
		<Button variant="secondary" small disabled={busy} onClick={add} ariaLabel={`Add ${entry.name} to my Desktop`}>
			Add to my Desktop
		</Button>
	);
}

/**
 * The "Not on your Desktop" list.
 *
 * @param props - {@link IFindOffDesktopProps}.
 * @returns The list, or null when no row is left to draw.
 */
export function FindOffDesktop({ rows, workspaceName, resolveIcon, onAdd, renderRequest }: IFindOffDesktopProps): React.ReactElement | null {
	const drawn = rows.filter((row) => row.action === 'add' || !!renderRequest);
	if (drawn.length === 0) return null;

	return (
		<section aria-label="Not on your Desktop" style={S.section}>
			<h2 style={S.heading}>Not on your Desktop</h2>
			<ul role="list" style={S.list}>
				{drawn.map(({ entry, source, action }) => {
					const icon = resolveIcon?.({ id: entry.id, moduleId: entry.moduleId ?? '', name: entry.name, icon: entry.icon }) ?? entry.icon;
					return (
						<li key={entry.id} style={S.row}>
							<div style={S.icon}>{icon ? <img src={icon} alt="" loading="lazy" decoding="async" style={S.iconImg} /> : entry.name[0]}</div>
							<div style={S.text}>
								<div style={S.name}>{entry.name}</div>
								<div style={S.source}>{sourceLine(source, workspaceName)}</div>
							</div>
							<div style={S.action}>{action === 'add' ? <AddButton entry={entry} onAdd={onAdd} /> : renderRequest?.(entry)}</div>
						</li>
					);
				})}
			</ul>
		</section>
	);
}
