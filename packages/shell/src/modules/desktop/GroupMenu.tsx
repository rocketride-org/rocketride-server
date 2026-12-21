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
 * back to the three dots.
 */

import React, { useRef, type CSSProperties, type ReactNode } from 'react';
import { ArrowDown, ArrowUp, ChevronDown, ChevronUp, Pencil, Trash2 } from 'lucide-react';
import { AnchoredPopup } from '../../components/AnchoredPopup';
import { moveMenuFocus, useMenuFocus } from './menuKeys';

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
// STYLES
// =============================================================================

/** The row's surface under the pointer or focus. */
export const MENU_ITEM_HOVER = 'var(--rr-bg-list-hover, var(--rr-bg-surface-alt))';

/** The look of the Desktop's small menus. */
export const MENU_S: Record<string, CSSProperties> = {
	menu: {
		minWidth: 200,
		maxWidth: 320,
		padding: '6px 0',
		borderRadius: 10,
		backgroundColor: 'var(--rr-bg-paper)',
		border: '1px solid var(--rr-border)',
		boxShadow: '0 8px 24px var(--rr-shadow-widget)',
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
	disabled: { opacity: 0.4, cursor: 'default' },
	icon: { flexShrink: 0, marginRight: 8, color: 'var(--rr-text-secondary)' },
	name: { minWidth: 0, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' },
	separator: { height: 1, margin: '6px 0', backgroundColor: 'var(--rr-border)' },
};

/** Hover and focus paint an enabled row. */
export const ITEM_PAINT = {
	onMouseEnter: (e: React.MouseEvent<HTMLButtonElement>) => {
		if (!e.currentTarget.disabled) e.currentTarget.style.backgroundColor = MENU_ITEM_HOVER;
	},
	onMouseLeave: (e: React.MouseEvent<HTMLButtonElement>) => {
		e.currentTarget.style.backgroundColor = 'transparent';
	},
	onFocus: (e: React.FocusEvent<HTMLButtonElement>) => {
		e.currentTarget.style.backgroundColor = MENU_ITEM_HOVER;
	},
	onBlur: (e: React.FocusEvent<HTMLButtonElement>) => {
		e.currentTarget.style.backgroundColor = 'transparent';
	},
};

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
	useMenuFocus(open, listRef, anchorRef);

	/**
	 * One item.
	 *
	 * @param act - What it asks for.
	 * @param label - Its words.
	 * @param icon - Its icon.
	 * @param disabled - Whether it cannot be used now.
	 * @returns The item.
	 */
	const item = (act: GroupAct, label: string, icon: ReactNode, disabled = false): React.ReactElement => (
		<button
			key={act}
			type="button"
			role="menuitem"
			disabled={disabled}
			style={disabled ? { ...MENU_S.item, ...MENU_S.disabled } : MENU_S.item}
			{...ITEM_PAINT}
			onClick={() => {
				onClose();
				onAct(act);
			}}
		>
			{icon}
			<span style={MENU_S.name}>{label}</span>
		</button>
	);

	return (
		<AnchoredPopup anchorRef={anchorRef} open={open} onClose={onClose} align="end" style={MENU_S.menu}>
			<div ref={listRef} role="menu" aria-label={name} onKeyDown={moveMenuFocus}>
				<div style={MENU_S.header} aria-hidden="true">
					{name}
				</div>
				{item('rename', 'Rename', <Pencil size={14} style={MENU_S.icon} aria-hidden="true" />)}
				{canCollapse &&
					item(
						'collapse',
						collapsed ? 'Expand' : 'Collapse',
						collapsed ? <ChevronDown size={14} style={MENU_S.icon} aria-hidden="true" /> : <ChevronUp size={14} style={MENU_S.icon} aria-hidden="true" />,
					)}
				{!mine && (
					<>
						{item('up', 'Move up', <ArrowUp size={14} style={MENU_S.icon} aria-hidden="true" />, !canUp)}
						{item('down', 'Move down', <ArrowDown size={14} style={MENU_S.icon} aria-hidden="true" />, !canDown)}
						<div role="separator" style={MENU_S.separator} />
						{item('delete', 'Delete group', <Trash2 size={14} style={MENU_S.icon} aria-hidden="true" />)}
					</>
				)}
			</div>
		</AnchoredPopup>
	);
}
