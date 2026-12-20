// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ShareMenu: the teams a Desktop app can be shared with, under the tile's
 * "Share with a team" button. Pressing a team shares at once: no confirm
 * box, no note, no version picker.
 *
 * Keyboard: focus goes to the first team on open; Arrow Up and Down, Home
 * and End move it; Escape (AnchoredPopup) closes the menu, and focus goes
 * back to the button.
 */

import React, { useEffect, useRef, type CSSProperties } from 'react';
import { Users } from 'lucide-react';
import { AnchoredPopup } from '../../components/AnchoredPopup';
import { SHARE_COPY, type ShareTeam } from './teamShare';

// =============================================================================
// TYPES
// =============================================================================

/** Props for the share menu. */
export interface ShareMenuProps {
	/** The element the menu opens under; focus goes back into it on close. */
	anchorRef: React.RefObject<HTMLElement | null>;
	/** Whether the menu is open. */
	open: boolean;
	/** Closes the menu. */
	onClose: () => void;
	/** The app's name, for the header. */
	appName: string;
	/** The teams the app can be shared with. */
	teams: ShareTeam[];
	/** Called with the team picked. */
	onShare: (team: ShareTeam) => void;
}

// =============================================================================
// STYLES
// =============================================================================

const S: Record<string, CSSProperties> = {
	menu: {
		minWidth: 200,
		maxWidth: 320,
		padding: '6px 0',
		borderRadius: 10,
		backgroundColor: 'var(--rr-bg-paper)',
		border: '1px solid var(--rr-border)',
		boxShadow: '0 8px 24px rgba(0,0,0,0.18)',
		fontFamily: 'var(--rr-font-family)',
	},
	header: {
		padding: '6px 14px 4px',
		fontSize: 11,
		fontWeight: 600,
		color: 'var(--rr-text-secondary)',
		whiteSpace: 'nowrap',
		overflow: 'hidden',
		textOverflow: 'ellipsis',
	},
	item: {
		display: 'flex',
		alignItems: 'center',
		width: '100%',
		padding: '7px 14px',
		border: 'none',
		backgroundColor: 'transparent',
		color: 'var(--rr-text-primary)',
		fontSize: 13,
		fontWeight: 600,
		fontFamily: 'inherit',
		textAlign: 'left',
		cursor: 'pointer',
		boxSizing: 'border-box',
	},
	icon: { flexShrink: 0, marginRight: 8, color: 'var(--rr-text-secondary)' },
	name: { minWidth: 0, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' },
};

/** The row's surface under the pointer or focus. */
const ITEM_HOVER = 'var(--rr-bg-list-hover, var(--rr-bg-surface-alt))';

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The share menu.
 *
 * @param props - See {@link ShareMenuProps}.
 * @returns The menu while open.
 */
export function ShareMenu({ anchorRef, open, onClose, appName, teams, onShare }: ShareMenuProps): React.ReactElement {
	const listRef = useRef<HTMLDivElement>(null);

	// Focus the first team on open (on the next tick: the popup stays hidden
	// until it is measured, and a hidden button takes no focus); give focus
	// back to the button on close.
	useEffect(() => {
		if (!open) return;
		const tick = setTimeout(() => listRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus(), 0);
		const anchor = anchorRef.current;
		return () => {
			clearTimeout(tick);
			(anchor?.querySelector<HTMLElement>('button') ?? anchor)?.focus();
		};
	}, [open, anchorRef]);

	/** Arrow Up and Down, Home and End move focus through the teams. */
	const onKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
		const items = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitem"]'));
		if (items.length === 0) return;
		const at = items.indexOf(document.activeElement as HTMLButtonElement);
		let next = -1;
		if (e.key === 'ArrowDown') next = at < 0 ? 0 : (at + 1) % items.length;
		else if (e.key === 'ArrowUp') next = at < 0 ? items.length - 1 : (at - 1 + items.length) % items.length;
		else if (e.key === 'Home') next = 0;
		else if (e.key === 'End') next = items.length - 1;
		if (next < 0) return;
		e.preventDefault();
		items[next].focus();
	};

	const header = SHARE_COPY.header(appName);
	return (
		<AnchoredPopup anchorRef={anchorRef} open={open} onClose={onClose} align="end" style={S.menu}>
			<div ref={listRef} role="menu" aria-label={header} onKeyDown={onKeyDown}>
				<div style={S.header} aria-hidden="true">{header}</div>
				{teams.map((team) => (
					<button
						key={team.id}
						type="button"
						role="menuitem"
						style={S.item}
						onMouseEnter={(e) => { e.currentTarget.style.backgroundColor = ITEM_HOVER; }}
						onMouseLeave={(e) => { e.currentTarget.style.backgroundColor = 'transparent'; }}
						onFocus={(e) => { e.currentTarget.style.backgroundColor = ITEM_HOVER; }}
						onBlur={(e) => { e.currentTarget.style.backgroundColor = 'transparent'; }}
						onClick={() => onShare(team)}
					>
						<Users size={14} style={S.icon} aria-hidden="true" />
						<span style={S.name}>{team.name}</span>
					</button>
				))}
			</div>
		</AnchoredPopup>
	);
}
