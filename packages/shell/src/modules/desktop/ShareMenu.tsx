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

import React, { useRef } from 'react';
import { Users } from 'lucide-react';
import { AnchoredPopup } from '../../components/AnchoredPopup';
import { ITEM_PAINT, MENU_S } from './GroupMenu';
import { moveMenuFocus, useMenuFocus } from './menuKeys';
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

	// Focus the first team on open; give focus back to the button on close
	useMenuFocus(open, listRef, anchorRef);

	const header = SHARE_COPY.header(appName);
	return (
		<AnchoredPopup anchorRef={anchorRef} open={open} onClose={onClose} align="end" style={MENU_S.menu}>
			<div ref={listRef} role="menu" aria-label={header} onKeyDown={moveMenuFocus}>
				<div style={MENU_S.header} aria-hidden="true">{header}</div>
				{teams.map((team) => (
					<button
						key={team.id}
						type="button"
						role="menuitem"
						style={MENU_S.item}
						{...ITEM_PAINT}
						onClick={() => onShare(team)}
					>
						<Users size={14} style={MENU_S.icon} aria-hidden="true" />
						<span style={MENU_S.name}>{team.name}</span>
					</button>
				))}
			</div>
		</AnchoredPopup>
	);
}
