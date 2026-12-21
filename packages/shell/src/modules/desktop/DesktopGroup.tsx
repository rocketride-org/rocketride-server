// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP GROUP: one of the person's groups of apps on the Desktop
// =============================================================================
//
// A section holding one group's tiles: its heading (the name, and how many
// apps it holds while collapsed) when the Desktop shows headings, then the
// grid. The tiles are drawn by DesktopView, which passes them as children so
// every card's props stay in one place.
//
// With controls (a Desktop whose groups can be changed), the name opens and
// folds the group, three dots open its menu, and the name turns into a field
// while it is being renamed. An empty group drawn while editing is one slim
// dashed line.

import React, { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { ChevronDown, Ellipsis } from 'lucide-react';
import { GroupMenu, type GroupAct } from './GroupMenu';
import { COPY, NAME_MAX, appCount, type ShownGroup } from './groups';
import type { DesktopApp } from './types';

// =============================================================================
// STYLES
// =============================================================================

const S = {
	section: {
		width: '100%',
	} as CSSProperties,

	/** The heading row: the name, then the count while collapsed. */
	headingRow: {
		display: 'flex',
		alignItems: 'center',
		minHeight: 28,
		margin: '0 0 8px',
	} as CSSProperties,

	name: {
		margin: 0,
		fontSize: 16,
		fontWeight: 700,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	/** The name as the button that opens and folds the group. */
	toggle: {
		display: 'flex',
		alignItems: 'center',
		margin: 0,
		padding: 0,
		border: 'none',
		background: 'none',
		color: 'inherit',
		font: 'inherit',
		cursor: 'pointer',
	} as CSSProperties,

	chevron: {
		flexShrink: 0,
		marginRight: 6,
		color: 'var(--rr-text-secondary)',
		transition: 'transform 0.12s ease',
	} as CSSProperties,

	count: {
		marginLeft: 12,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** The three dots: faint until the heading is pointed at or focused. */
	dots: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		width: 24,
		height: 24,
		marginLeft: 8,
		padding: 0,
		border: 'none',
		borderRadius: 6,
		background: 'none',
		color: 'var(--rr-text-secondary)',
		cursor: 'pointer',
	} as CSSProperties,

	/** The rename field, in place of the name. */
	field: {
		minWidth: 0,
		width: 240,
		maxWidth: '100%',
		padding: '2px 8px',
		border: '1px solid var(--rr-border)',
		borderRadius: 6,
		backgroundColor: 'var(--rr-bg-paper)',
		color: 'var(--rr-text-primary)',
		fontFamily: 'inherit',
		fontSize: 16,
		fontWeight: 700,
		boxSizing: 'border-box',
	} as CSSProperties,

	/** An empty group while editing or during a drag: one slim dashed line. */
	slim: {
		display: 'flex',
		alignItems: 'center',
		minHeight: 48,
		padding: '0 12px 0 16px',
		border: '1.5px dashed var(--rr-border)',
		borderRadius: 12,
		boxSizing: 'border-box',
	} as CSSProperties,

	slimName: {
		minWidth: 0,
		fontSize: 13,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
		whiteSpace: 'nowrap',
		overflow: 'hidden',
		textOverflow: 'ellipsis',
	} as CSSProperties,

	slimField: {
		fontSize: 13,
		fontWeight: 600,
	} as CSSProperties,

	/** "Drop here" in a slim line during a drag. */
	dropHere: {
		marginLeft: 12,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
		whiteSpace: 'nowrap',
	} as CSSProperties,

	/** The group a dragged tile is over: a dashed outline round it. */
	over: {
		outline: '1.5px dashed var(--rr-border)',
		outlineOffset: 4,
		borderRadius: 12,
	} as CSSProperties,

	/** Pushes what follows to the right of the line. */
	spacer: {
		flex: '1 1 auto',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** The controls of a group whose layout can be changed. */
export interface IDesktopGroupControls {
	/** Whether the Desktop is being edited (the three dots always show). */
	editing: boolean;
	/** Whether the name is being changed. */
	renaming: boolean;
	/** Whether the group can move up and down among the groups on screen. */
	moves: { up: boolean; down: boolean };
	/** Opens or folds the group. */
	onToggle: () => void;
	/** The new name, or null when the rename was cancelled. */
	onRename: (name: string | null) => void;
	/** An item of the group's menu. */
	onMenu: (act: GroupAct) => void;
	/** During a tile drag: a drop anywhere on the group puts the tile at its end. */
	drop?: IDesktopGroupDrop;
}

/** A group's part in a tile drag. */
export interface IDesktopGroupDrop {
	onDragOver: (e: React.DragEvent) => void;
	onDrop: (e: React.DragEvent) => void;
	/** Whether the dragged tile is over the group now. */
	over: boolean;
}

/** Props for {@link DesktopGroup}. */
export interface IDesktopGroupProps {
	/** The group, with the apps it shows. */
	group: ShownGroup<DesktopApp>;
	/** Whether the heading is drawn (more than one group on the Desktop, or editing). */
	heading: boolean;
	/** Whether the grid is folded away. A prop, not the group's own flag, so a caller can open it. */
	collapsed: boolean;
	/** The grid's style: the Desktop's own app grid. */
	gridStyle: CSSProperties;
	/** Extra style for the section (its spacing from the group above). */
	style?: CSSProperties;
	/** The controls, where the groups can be changed; absent, the group is read only. */
	controls?: IDesktopGroupControls;
	/** The tiles. */
	children: ReactNode;
}

/** Props for {@link RenameField}. */
interface IRenameFieldProps {
	/** The field's id: the heading's, so the section keeps its name. */
	id: string;
	/** The name now. */
	name: string;
	/** Extra style. */
	style?: CSSProperties;
	/** The new name, or null when cancelled. */
	onRename: (name: string | null) => void;
}

/**
 * The group's name as a field: opens with the name selected; Enter or
 * leaving it keeps the new name, Escape cancels.
 *
 * @param props - {@link IRenameFieldProps}.
 * @returns The field.
 */
function RenameField({ id, name, style, onRename }: IRenameFieldProps): React.ReactElement {
	const ref = useRef<HTMLInputElement>(null);
	// Once only: Enter and blur both end the rename, and the first one wins
	const done = useRef(false);
	const finish = (value: string | null) => {
		if (done.current) return;
		done.current = true;
		onRename(value);
	};

	// After the menu that asked for it has given focus back (effects run after its cleanup)
	useEffect(() => {
		ref.current?.focus();
		ref.current?.select();
	}, []);

	return (
		<input
			ref={ref}
			id={id}
			type="text"
			aria-label="Group name"
			maxLength={NAME_MAX}
			defaultValue={name}
			style={style ? { ...S.field, ...style } : S.field}
			onKeyDown={(e) => {
				if (e.key === 'Enter') {
					if (e.nativeEvent.isComposing) return;
					e.preventDefault();
					finish(e.currentTarget.value);
				} else if (e.key === 'Escape') {
					e.preventDefault();
					finish(null);
				}
			}}
			onBlur={(e) => finish(e.currentTarget.value)}
		/>
	);
}

/**
 * One group of apps: an optional heading, then the grid of tiles.
 *
 * @param props - {@link IDesktopGroupProps}.
 * @returns The group's section.
 */
export function DesktopGroup({ group, heading, collapsed, gridStyle, style, controls, children }: IDesktopGroupProps): React.ReactElement {
	const headingId = `rr-group-${group.id}-h`;
	const gridId = `rr-group-${group.id}-g`;
	// The grid's own display would win over the hidden attribute, so a folded grid sets it too
	const grid = collapsed ? { ...gridStyle, display: 'none' } : gridStyle;
	const label = heading ? { 'aria-labelledby': headingId } : { 'aria-label': 'Your apps' };
	const sectionStyle = style ? { ...S.section, ...style } : S.section;

	// The three dots show while the heading is pointed at or focused, while its menu is open, and always while editing
	const [hover, setHover] = useState(false);
	const [focusWithin, setFocusWithin] = useState(false);
	const [menuOpen, setMenuOpen] = useState(false);
	const dotsRef = useRef<HTMLButtonElement>(null);

	const hasApps = group.apps.length > 0;
	const canCollapse = hasApps || collapsed;

	// Read only: the name, and the count while collapsed
	if (!controls) {
		return (
			<section {...label} style={sectionStyle}>
				{heading && (
					<div style={S.headingRow}>
						<h2 id={headingId} style={S.name}>
							{group.name}
						</h2>
						{collapsed && <span style={S.count}>{appCount(group.apps.length)}</span>}
					</div>
				)}
				<div id={gridId} hidden={collapsed} style={grid}>
					{children}
				</div>
			</section>
		);
	}

	const { editing, renaming, moves, onToggle, onRename, onMenu, drop } = controls;
	// During a drag the whole section takes the drop (heading, grid gaps, slim line): the end of this group
	const dropProps = drop ? { onDragOver: drop.onDragOver, onDrop: drop.onDrop } : null;
	const groupStyle = drop?.over ? { ...sectionStyle, ...S.over } : sectionStyle;
	const dots = !renaming && (
		<>
			<button
				ref={dotsRef}
				type="button"
				aria-label={`More for ${group.name}`}
				aria-haspopup="menu"
				aria-expanded={menuOpen}
				style={{ ...S.dots, opacity: editing || hover || focusWithin || menuOpen ? 1 : 0 }}
				onClick={() => setMenuOpen((open) => !open)}
			>
				<Ellipsis size={16} aria-hidden="true" />
			</button>
			<GroupMenu
				anchorRef={dotsRef}
				open={menuOpen}
				onClose={() => setMenuOpen(false)}
				name={group.name}
				mine={group.mine}
				canCollapse={canCollapse}
				collapsed={collapsed}
				canUp={moves.up}
				canDown={moves.down}
				onAct={onMenu}
			/>
		</>
	);
	const rowEvents = {
		onMouseEnter: () => setHover(true),
		onMouseLeave: () => setHover(false),
		onFocus: () => setFocusWithin(true),
		onBlur: (e: React.FocusEvent<HTMLDivElement>) => {
			if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setFocusWithin(false);
		},
	};

	// An empty group (not My apps) while editing: one slim line with its name and its menu
	if (!hasApps && !group.mine && !collapsed) {
		return (
			<section aria-labelledby={headingId} style={groupStyle} {...dropProps}>
				<div style={S.slim} {...rowEvents}>
					{renaming ? (
						<RenameField id={headingId} name={group.name} style={S.slimField} onRename={onRename} />
					) : (
						<h2 id={headingId} style={{ ...S.name, ...S.slimName }}>
							{group.name}
						</h2>
					)}
					{drop && <span style={S.dropHere}>{COPY.dropHere}</span>}
					<span style={S.spacer} />
					{dots}
				</div>
			</section>
		);
	}

	return (
		<section {...label} style={groupStyle} {...dropProps}>
			{heading && (
				<div style={S.headingRow} {...rowEvents}>
					{renaming ? (
						<RenameField id={headingId} name={group.name} onRename={onRename} />
					) : (
						<h2 id={headingId} style={S.name}>
							{canCollapse ? (
								<button type="button" style={S.toggle} aria-expanded={!collapsed} aria-controls={gridId} aria-label={(collapsed ? 'Expand ' : 'Collapse ') + group.name} onClick={onToggle}>
									<ChevronDown size={16} aria-hidden="true" style={collapsed ? { ...S.chevron, transform: 'rotate(-90deg)' } : S.chevron} />
									{group.name}
								</button>
							) : (
								group.name
							)}
						</h2>
					)}
					{collapsed && <span style={S.count}>{appCount(group.apps.length)}</span>}
					{dots}
				</div>
			)}
			<div id={gridId} hidden={collapsed} style={grid}>
				{children}
			</div>
		</section>
	);
}
