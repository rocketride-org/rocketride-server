// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * GroupMenu: what a person can do to one of their Desktop groups, under the
 * group's three dots. Rename; Collapse or Expand; for groups they made,
 * Move up, Move down and Delete group. My apps gets Rename and Collapse only.
 *
 * Keyboard: focus goes to the first item on open; Arrow Up and Down, Home
 * and End move it; Escape (AnchoredPopup) closes the menu, and focus goes
 * back to the three dots; Tab closes it and goes on from there.
 */

import React, { useRef } from 'react';
import { ArrowDown, ArrowUp, ChevronDown, ChevronUp, Pencil, Trash2, type LucideIcon } from 'lucide-react';
import { DeskMenu, MENU } from './menuStyles';
import { useMenuFocus } from './menuKeys';

// =============================================================================
// TYPES
// =============================================================================

/** What a group's menu can ask for. */
export type GroupAct = 'rename' | 'collapse' | 'up' | 'down' | 'delete';

/** Props for the group menu. */
export interface GroupMenuProps {
	/** The three dots the menu opens under; focus goes back to it on close. */
	anchorRef: React.RefObject<HTMLElement | null>;
	/** Whether the menu is open. */
	open: boolean;
	/** Closes the menu. */
	onClose: () => void;
	/** The group's name, for the header. */
	name: string;
	/** Whether the group is My apps (Rename and Collapse only). */
	mine: boolean;
	/** Whether the group can be collapsed or expanded (it has apps, or is collapsed). */
	canCollapse: boolean;
	/** Whether it is collapsed now. */
	collapsed: boolean;
	/** Whether it can move up. */
	canUp: boolean;
	/** Whether it can move down. */
	canDown: boolean;
	/** Called with the item picked; the menu closes itself. */
	onAct: (act: GroupAct) => void;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The group menu.
 *
 * @param props - See {@link GroupMenuProps}.
 * @returns The menu while open.
 */
export function GroupMenu({ anchorRef, open, onClose, name, mine, canCollapse, collapsed, canUp, canDown, onAct }: GroupMenuProps): React.ReactElement {
	const listRef = useRef<HTMLDivElement>(null);
	const onKeyDown = useMenuFocus(open, listRef, anchorRef, onClose);

	/** One menu item. */
	const item = (act: GroupAct, label: string, Icon: LucideIcon, disabled = false): React.ReactElement => (
		<button
			key={act}
			type="button"
			role="menuitem"
			className={MENU.row}
			disabled={disabled}
			onClick={() => {
				onClose();
				onAct(act);
			}}
		>
			<Icon size={15} aria-hidden="true" />
			<span>{label}</span>
		</button>
	);

	return (
		<DeskMenu anchorRef={anchorRef} open={open} onClose={onClose} label={name} listRef={listRef} onKeyDown={onKeyDown}>
			<div className={MENU.head} aria-hidden="true">
				{name}
			</div>
			{item('rename', 'Rename', Pencil)}
			{canCollapse && item('collapse', collapsed ? 'Expand' : 'Collapse', collapsed ? ChevronDown : ChevronUp)}
			{!mine && (
				<>
					{item('up', 'Move up', ArrowUp, !canUp)}
					{item('down', 'Move down', ArrowDown, !canDown)}
					<div role="separator" className={MENU.sep} />
					{item('delete', 'Delete group', Trash2)}
				</>
			)}
		</DeskMenu>
	);
}
