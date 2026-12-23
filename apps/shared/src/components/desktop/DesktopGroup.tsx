// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP GROUP: one of the person's groups of apps on the Desktop
// =============================================================================
//
// A section holding one group's tiles: its heading (the name, the collapse
// chevron after it, "N apps" while collapsed, and the dots) when the Desktop
// shows headings, then the grid. The tiles are drawn by DesktopView, which
// passes them as children so every card's props stay in one place.
//
// Outside editing a press on the name opens or folds the group; while
// editing the name has a dashed underline and a press renames it. An empty
// group drawn while editing or during a drag is one slim dashed line.

import React, { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { ChevronDown, Ellipsis } from 'lucide-react';
import { GroupMenu, type GroupAct } from './GroupMenu';
import { COPY, NAME_MAX, appCount, type ShownGroup } from './groups';
import { GROUP, GROUP_IS, injectEditStyles } from './editStyles';
import type { DesktopApp } from './types';

// =============================================================================
// COMPONENT
// =============================================================================

/** The controls of a group whose layout can be changed. */
export interface IDesktopGroupControls {
	/** Whether the Desktop is being edited (the name renames on a press). */
	editing: boolean;
	/** Whether a tile is being dragged (a slim line says "Drop here"). */
	dragging: boolean;
	/** Whether the name is being changed. */
	renaming: boolean;
	/** Whether the group can move up and down among the groups on screen. */
	moves: { up: boolean; down: boolean };
	/** Opens or folds the group; absent while a search holds it open (folding it then would change nothing). */
	onToggle?: () => void;
	/** The new name, or null when the rename was cancelled. */
	onRename: (name: string | null) => void;
	/** An item of the group's menu (also Alt+Up and Alt+Down on its dots). */
	onMenu: (act: GroupAct) => void;
	/** A press on the heading: where a group drag starts. Absent: the heading cannot be dragged (My apps). */
	onPress?: (e: React.PointerEvent<HTMLElement>) => void;
	/** A dragged tile is over the group now. */
	over: boolean;
	/** This group is being dragged: its own place is drawn empty. */
	placeholder: boolean;
}

/** Props for {@link DesktopGroup}. */
export interface IDesktopGroupProps {
	/** The group, with the apps it shows. */
	group: ShownGroup<DesktopApp>;
	/** Whether the heading is drawn (more than one group on the Desktop). */
	heading: boolean;
	/** A lone group's heading, drawn only while editing (it opens and folds with a slide). */
	editOnly?: boolean;
	/** Whether the grid is folded away. A prop, not the group's own flag, so a caller can open it. */
	collapsed: boolean;
	/** Drawn as one slim dashed line (empty, while editing or dragging). */
	slim: boolean;
	/** A slim line that has just appeared: its place among the lines opening now (from 0), for the stagger. */
	opening?: number;
	/** A slim line on its way out: it folds to nothing and takes no presses. */
	closing?: boolean;
	/** The line an empty, whole group shows where its tiles would be. */
	emptyLine?: string;
	/** The grid's style: the Desktop's own app grid. */
	gridStyle: CSSProperties;
	/** Extra style for the section. */
	style?: CSSProperties;
	/** The group's controls. */
	controls: IDesktopGroupControls;
	/** The tiles. */
	children: ReactNode;
}

/** Props for {@link RenameField}. */
interface IRenameFieldProps {
	/** The field's id: the heading's, so the section keeps its name. */
	id: string;
	/** The name now. */
	name: string;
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
function RenameField({ id, name, onRename }: IRenameFieldProps): React.ReactElement {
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
			className={GROUP.field}
			aria-label="Group name"
			maxLength={NAME_MAX}
			autoComplete="off"
			spellCheck={false}
			defaultValue={name}
			onKeyDown={(e) => {
				if (e.key === 'Enter') {
					if (e.nativeEvent.isComposing || e.keyCode === 229) return;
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
export function DesktopGroup({ group, heading, editOnly = false, collapsed, slim, opening, closing = false, emptyLine, gridStyle, style, controls, children }: IDesktopGroupProps): React.ReactElement {
	injectEditStyles();
	const headingId = `rr-group-${group.id}-h`;
	const gridId = `rr-group-${group.id}-g`;
	// The grid's own display would win over the hidden attribute, so a folded grid sets it too
	const grid = collapsed ? { ...gridStyle, display: 'none' } : gridStyle;
	const head = heading || editOnly;
	const label = head ? { 'aria-labelledby': headingId } : { 'aria-label': group.name };

	const [menuOpen, setMenuOpen] = useState(false);
	const dotsRef = useRef<HTMLButtonElement>(null);

	const hasApps = group.apps.length > 0;
	const { editing, dragging, renaming, moves, onToggle, onRename, onMenu, onPress, over, placeholder } = controls;
	const canCollapse = heading && !!onToggle && (hasApps || collapsed);

	const dots = !renaming && (
		<>
			<button
				ref={dotsRef}
				type="button"
				className={GROUP.dots}
				aria-label={`More for ${group.name}`}
				aria-haspopup="menu"
				aria-expanded={menuOpen}
				aria-keyshortcuts={group.mine ? undefined : 'Alt+ArrowUp Alt+ArrowDown'}
				onClick={() => setMenuOpen((open) => !open)}
				onKeyDown={(e) => {
					// Alt+Up and Alt+Down move the whole group one place
					if (!e.altKey || e.metaKey || e.ctrlKey || (e.key !== 'ArrowUp' && e.key !== 'ArrowDown')) return;
					e.preventDefault();
					if (e.key === 'ArrowUp' ? moves.up : moves.down) onMenu(e.key === 'ArrowUp' ? 'up' : 'down');
				}}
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

	// The name: while editing a press renames it; outside, a press opens or folds the group
	const name = renaming ? (
		<RenameField id={headingId} name={group.name} onRename={onRename} />
	) : (
		<h2
			id={headingId}
			className={editing ? `${GROUP.name} ${GROUP.nameEdit}` : GROUP.name}
			onClick={editing ? () => onMenu('rename') : canCollapse ? onToggle : undefined}
			style={!editing && canCollapse ? { cursor: 'pointer' } : undefined}
		>
			{group.name}
		</h2>
	);

	const sectionClasses: string[] = [GROUP.root];
	if (slim) sectionClasses.push(GROUP_IS.slim);
	if (slim && opening !== undefined) sectionClasses.push(GROUP_IS.opening);
	if (closing) sectionClasses.push(GROUP_IS.closing);
	if (collapsed) sectionClasses.push(GROUP_IS.collapsed);
	if (over) sectionClasses.push(GROUP_IS.over);
	if (placeholder) sectionClasses.push(GROUP_IS.placeholder);
	const headClasses: string[] = [GROUP.head];
	if (!renaming) headClasses.push(GROUP_IS.hasMore);
	if (menuOpen) headClasses.push('is-menu');
	if (editOnly && !heading) headClasses.push(GROUP_IS.editOnly);
	if (editing || heading) headClasses.push(GROUP_IS.shown);
	const sectionStyle = slim && opening ? { ...style, animationDelay: `${opening * 30}ms`, WebkitAnimationDelay: `${opening * 30}ms` } : style;
	const marks = { 'data-rr-group': group.id, 'data-flip-key': `group:${group.id}`, 'data-flip-kind': 'lt', ...(collapsed ? { 'data-rr-collapsed': '' } : null) };

	// An empty group while editing or dragging: one slim line with its name, "Drop here" and its menu
	if (slim) {
		return (
			<section aria-labelledby={headingId} aria-hidden={closing || undefined} className={sectionClasses.join(' ')} style={sectionStyle} {...(closing ? null : marks)}>
				<div className={headClasses.join(' ')} data-flip-key={closing ? undefined : `head:${group.id}`} data-flip-kind="lt" onPointerDown={onPress}>
					{name}
					{dragging && <span className={GROUP.drop}>{COPY.dropHere}</span>}
					{dots}
				</div>
			</section>
		);
	}

	return (
		<section {...label} className={sectionClasses.join(' ')} style={style} {...marks}>
			{head && (
				<div className={headClasses.join(' ')} data-flip-key={`head:${group.id}`} data-flip-kind="lt" onPointerDown={onPress}>
					{name}
					{canCollapse && !renaming && (
						<button
							type="button"
							className={GROUP.collapse}
							aria-expanded={!collapsed}
							aria-controls={gridId}
							aria-label={`${collapsed ? 'Expand' : 'Collapse'} ${group.name}`}
							title={collapsed ? 'Expand' : 'Collapse'}
							onClick={onToggle}
						>
							<ChevronDown size={14} aria-hidden="true" />
						</button>
					)}
					{collapsed && <span className={GROUP.count}>{appCount(group.apps.length)}</span>}
					{dots}
				</div>
			)}
			<div id={gridId} hidden={collapsed} style={grid}>
				{children}
				{!hasApps && emptyLine && (
					<p className={GROUP.empty} data-flip-key={`empty:${group.id}`} data-flip-kind="lt">
						{emptyLine}
					</p>
				)}
			</div>
		</section>
	);
}
