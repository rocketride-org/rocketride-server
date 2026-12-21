// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * MoveToMenu: the groups a Desktop app can move to, under the tile's
 * "Move to" button. The group it is in is ticked and cannot be picked;
 * "New group" makes a group holding it. Picking moves it at once.
 *
 * Keyboard: focus goes to the first group it can move to on open; Arrow Up
 * and Down, Home and End move it; Escape (AnchoredPopup) closes the menu,
 * and focus goes back to the button.
 */

import React, { useRef } from 'react';
import { Check, Folder, FolderPlus } from 'lucide-react';
import { AnchoredPopup } from '../../components/AnchoredPopup';
import { ITEM_PAINT, MENU_S } from './GroupMenu';
import { COPY } from './groups';
import { moveMenuFocus, useMenuFocus } from './menuKeys';

/** Props for the Move to menu. */
export interface MoveToMenuProps {
	/** The button the menu opens under (or an element holding it); focus goes back to it on close. */
	anchorRef: React.RefObject<HTMLElement | null>;
	/** Whether the menu is open. */
	open: boolean;
	/** Closes the menu. */
	onClose: () => void;
	/** The app's name, for the header. */
	appName: string;
	/** Every group, in order. */
	groups: { id: string; name: string }[];
	/** The group the app is in. */
	current: string;
	/** Called with the group picked. */
	onMove: (gid: string) => void;
	/** Called when "New group" is picked. */
	onNew: () => void;
}

/**
 * The Move to menu.
 *
 * @param props - See {@link MoveToMenuProps}.
 * @returns The menu while open.
 */
export function MoveToMenu({ anchorRef, open, onClose, appName, groups, current, onMove, onNew }: MoveToMenuProps): React.ReactElement {
	const listRef = useRef<HTMLDivElement>(null);
	useMenuFocus(open, listRef, anchorRef);
	const header = `Move ${appName} to`;

	return (
		<AnchoredPopup anchorRef={anchorRef} open={open} onClose={onClose} align="end" style={MENU_S.menu}>
			<div ref={listRef} role="menu" aria-label={header} onKeyDown={moveMenuFocus}>
				<div style={MENU_S.header} aria-hidden="true">
					{header}
				</div>
				{groups.map((group) => {
					const here = group.id === current;
					return (
						<button
							key={group.id}
							type="button"
							role="menuitemradio"
							aria-checked={here}
							disabled={here}
							style={here ? { ...MENU_S.item, cursor: 'default' } : MENU_S.item}
							{...ITEM_PAINT}
							onClick={() => {
								onClose();
								onMove(group.id);
							}}
						>
							{here ? <Check size={14} style={MENU_S.icon} aria-hidden="true" /> : <Folder size={14} style={MENU_S.icon} aria-hidden="true" />}
							<span style={MENU_S.name}>{group.name}</span>
						</button>
					);
				})}
				<div role="separator" style={MENU_S.separator} />
				<button
					type="button"
					role="menuitem"
					style={MENU_S.item}
					{...ITEM_PAINT}
					onClick={() => {
						onClose();
						onNew();
					}}
				>
					<FolderPlus size={14} style={MENU_S.icon} aria-hidden="true" />
					<span style={MENU_S.name}>{COPY.newGroup}</span>
				</button>
			</div>
		</AnchoredPopup>
	);
}
