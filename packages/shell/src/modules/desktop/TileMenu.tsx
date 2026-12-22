// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * TileMenu: what a person can do to one Desktop tile, under its dots (or the
 * tile itself, on a right-click). The app's name heads it; under it, where
 * the tile came from ("From Team A"), never a person. Then, each only when
 * it applies: the fix for the tile's status, Open, Info, Move to group (a
 * page of its own in the same menu: the groups, then New group), Share
 * with... (a page of its own: the workspace, then the teams; one that has it
 * already is ticked and off), Update <team> to version N, Edit Desktop or
 * Done editing, and Remove from my Desktop.
 *
 * Keyboard: from the keyboard focus goes to the first row; Arrow Up and Down
 * (wrapping), Home and End move it; Escape closes the menu and focus goes
 * back to what opened it; Tab closes it and goes on from there.
 */

import React, { useEffect, useRef, useState } from 'react';
import { ArrowUpRight, Building2, Check, ChevronLeft, ChevronRight, Folder, FolderPlus, Info, Move, Pencil, RefreshCw, Trash2, Users } from 'lucide-react';
import { COPY } from './groups';
import { focusMenu, useMenuFocus } from './menuKeys';
import { DeskMenu, MENU } from './menuStyles';

/** Props for the tile menu. */
export interface TileMenuProps {
	/** What the menu opens under; focus goes back to it on close. */
	anchorRef: React.RefObject<HTMLElement | null>;
	/** Whether the menu is open. */
	open: boolean;
	/** Whether it was opened from the keyboard (focus moves to the first row). */
	byKey: boolean;
	/** Closes the menu. */
	onClose: () => void;
	/** The app's name, for the heading. */
	appName: string;
	/** Where the tile came from ("From Team A"), or null. */
	from: string | null;
	/** The fix for the tile's status: its words, and what it does. Absent: no row. */
	fix?: { label: string; run: () => void } | null;
	/** Opens the app. */
	onOpen: () => void;
	/** Opens the app's Info. */
	onInfo: () => void;
	/** Move to group: the person's groups, the one the tile is in, and what a pick does. Absent: no row. */
	move?: { groups: { id: string; name: string }[]; current: string; onMove: (gid: string) => void; onNew: () => void };
	/** Share with...: the lists the person may share it with, which already have it, and what a pick does. Absent: no row. */
	share?: { targets: { id: string; name: string; everyone: boolean; isDefault: boolean; has: boolean }[]; onPick: (id: string) => void };
	/** Moves a team to a newer version: its words ("Update Team A to version 4"), and what it does. Absent: no row. */
	update?: { label: string; run: () => void } | null;
	/** Whether the Desktop is being edited. */
	editing: boolean;
	/** Starts or ends editing. Absent: no row. */
	onEdit?: () => void;
	/** Removes the tile. Absent: no row. */
	onRemove?: () => void;
}

/**
 * The tile menu.
 *
 * @param props - See {@link TileMenuProps}.
 * @returns The menu while open.
 */
export function TileMenu({ anchorRef, open, byKey, onClose, appName, from, fix, onOpen, onInfo, move, share, update, editing, onEdit, onRemove }: TileMenuProps): React.ReactElement {
	const listRef = useRef<HTMLDivElement>(null);
	const onKeyDown = useMenuFocus(open, listRef, anchorRef, onClose, byKey);
	const [page, setPage] = useState<'main' | 'move' | 'share'>('main');
	// Each time it opens it starts on its first page
	useEffect(() => {
		if (open) setPage('main');
	}, [open]);
	// A page change keeps focus inside the menu: on its first row when the change came from the keyboard
	const pageByKey = useRef(false);
	const firstRender = useRef(true);
	useEffect(() => {
		if (firstRender.current) {
			firstRender.current = false;
			return;
		}
		if (open) focusMenu(listRef.current, pageByKey.current);
		// eslint-disable-next-line react-hooks/exhaustive-deps -- only a page change moves focus
	}, [page]);
	// A name cut short by the menu's width carries the whole name as its title
	const headRef = useRef<HTMLDivElement>(null);
	useEffect(() => {
		const head = headRef.current;
		if (head) head.title = head.scrollWidth > head.clientWidth + 1 ? head.textContent ?? '' : '';
	});

	/**
	 * Changes page.
	 *
	 * @param to - The page.
	 * @param e - The press (a keyboard press has no detail).
	 */
	const go = (to: 'main' | 'move' | 'share', e: React.MouseEvent): void => {
		pageByKey.current = e.detail === 0;
		setPage(to);
	};

	/**
	 * One row that closes the menu and runs.
	 *
	 * @param key - Its key.
	 * @param label - Its words.
	 * @param icon - Its icon.
	 * @param run - What it does.
	 * @returns The row.
	 */
	const row = (key: string, label: string, icon: React.ReactNode, run: () => void): React.ReactElement => (
		<button
			key={key}
			type="button"
			role="menuitem"
			className={MENU.row}
			onClick={() => {
				onClose();
				run();
			}}
		>
			{icon}
			<span>{label}</span>
		</button>
	);

	const main = (
		<>
			<div ref={headRef} className={MENU.head} aria-hidden="true">
				{appName}
			</div>
			{from && <p className={MENU.note}>{from}</p>}
			{fix && row('fix', fix.label, <RefreshCw size={15} aria-hidden="true" />, fix.run)}
			{row('open', 'Open', <ArrowUpRight size={15} aria-hidden="true" />, onOpen)}
			{row('info', 'Info', <Info size={15} aria-hidden="true" />, onInfo)}
			{move && (
				<button type="button" role="menuitem" aria-haspopup="menu" className={MENU.row} onClick={(e) => go('move', e)}>
					<Move size={15} aria-hidden="true" />
					<span>Move to group</span>
					<i className={MENU.more} aria-hidden="true">
						<ChevronRight size={14} />
					</i>
				</button>
			)}
			{share && (
				<button type="button" role="menuitem" aria-haspopup="menu" className={MENU.row} onClick={(e) => go('share', e)}>
					<Users size={15} aria-hidden="true" />
					<span>Share with...</span>
					<i className={MENU.more} aria-hidden="true">
						<ChevronRight size={14} />
					</i>
				</button>
			)}
			{update && row('update', update.label, <RefreshCw size={15} aria-hidden="true" />, update.run)}
			{onEdit &&
				row('edit', editing ? COPY.doneEditing : COPY.editDesktop, editing ? <Check size={15} aria-hidden="true" /> : <Pencil size={15} aria-hidden="true" />, onEdit)}
			{onRemove && (
				<>
					<div role="separator" className={MENU.sep} />
					{row('remove', 'Remove from my Desktop', <Trash2 size={15} aria-hidden="true" />, onRemove)}
				</>
			)}
		</>
	);

	const movePage = move && (
		<>
			<button type="button" className={MENU.back} onClick={(e) => go('main', e)}>
				<ChevronLeft size={14} aria-hidden="true" />
				<span>
					<span className={MENU.srOnly}>Back: </span>
					{`Move ${appName} to`}
				</span>
			</button>
			{move.groups.map((group) => {
				const here = group.id === move.current;
				return (
					<button
						key={group.id}
						type="button"
						role="menuitemradio"
						aria-checked={here}
						disabled={here}
						className={MENU.row}
						onClick={() => {
							onClose();
							move.onMove(group.id);
						}}
					>
						{here ? <Check size={15} aria-hidden="true" /> : <Folder size={15} aria-hidden="true" />}
						<span>{group.name}</span>
					</button>
				);
			})}
			<div role="separator" className={MENU.sep} />
			{row('new', COPY.newGroup, <FolderPlus size={15} aria-hidden="true" />, move.onNew)}
		</>
	);

	const sharePage = share && (
		<>
			<button type="button" className={MENU.back} onClick={(e) => go('main', e)}>
				<ChevronLeft size={14} aria-hidden="true" />
				<span>
					<span className={MENU.srOnly}>Back: </span>
					{`Share ${appName} with`}
				</span>
			</button>
			{share.targets.map((target) => {
				const name = (
					<>
						{target.name}
						{target.isDefault && <em>{' (default)'}</em>}
					</>
				);
				return target.has ? (
					<button key={target.id} type="button" role="menuitemcheckbox" aria-checked="true" disabled className={MENU.row}>
						<Check size={15} aria-hidden="true" />
						<span>
							{name}
							<span className={MENU.srOnly}>, already has it</span>
						</span>
					</button>
				) : (
					<button
						key={target.id}
						type="button"
						role="menuitem"
						className={MENU.row}
						onClick={() => {
							onClose();
							share.onPick(target.id);
						}}
					>
						{target.everyone ? <Building2 size={15} aria-hidden="true" /> : <Users size={15} aria-hidden="true" />}
						<span>{name}</span>
					</button>
				);
			})}
		</>
	);

	const label = page === 'move' ? `Move ${appName} to` : page === 'share' ? `Share ${appName} with` : appName;
	return (
		<DeskMenu anchorRef={anchorRef} open={open} onClose={onClose} label={label} listRef={listRef} onKeyDown={onKeyDown} layoutKey={page}>
			{page === 'move' && movePage ? movePage : page === 'share' && sharePage ? sharePage : main}
		</DeskMenu>
	);
}
