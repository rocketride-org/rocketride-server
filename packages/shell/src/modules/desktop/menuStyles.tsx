// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP MENUS: the box, rows and page headings every Desktop menu shares
// =============================================================================
//
// Inline styles cannot do :hover or keyframes, so the menus' rules live in one
// stylesheet injected once per document. Colours come from the --k-* set
// (themes/deskTokens.ts) with the light value as fallback. Spacing uses
// margins, never flexbox gap (older browsers).

import React from 'react';
import { AnchoredPopup } from '../../components/AnchoredPopup';

/** Id of the injected stylesheet. */
const STYLE_ID = 'rr-dk-menu';

/** Class names for the menus' parts. */
export const MENU = {
	/** The menu box (inside the positioned popup, so its entrance scale never skews the measurement). */
	box: 'rr-dk-pop',
	/** The grey heading: the app's or group's name. */
	head: 'rr-dk-pop-head',
	/** A line of plain text under the heading (where a tile came from). */
	note: 'rr-dk-pop-note',
	/** One row. */
	row: 'rr-dk-pop-row',
	/** The chevron at the end of a row that opens a page of its own. */
	more: 'rr-dk-pop-more',
	/** The back row at the top of a page. */
	back: 'rr-dk-pop-back',
	/** A thin line between rows. */
	sep: 'rr-dk-pop-sep',
	/** Visually hidden words a screen reader still reads. */
	srOnly: 'rr-dk-sr-only',
} as const;

const SOFT = 'var(--k-soft,rgba(10,10,10,.05))';

const CSS = [
	'@-webkit-keyframes rr-dk-pop{from{opacity:0;-webkit-transform:scale(.96);transform:scale(.96)}}',
	'@keyframes rr-dk-pop{from{opacity:0;-webkit-transform:scale(.96);transform:scale(.96)}}',
	`.${MENU.box}{box-sizing:border-box;min-width:200px;max-width:300px;padding:4px;border-radius:12px;background:var(--k-panel,#f6f5f1);box-shadow:0 0 0 1px var(--k-line,rgba(10,10,10,.1)),var(--k-lift-lg,0 2px 6px rgba(10,10,10,.08),0 24px 60px rgba(10,10,10,.18));font-family:var(--rr-font-family);color:var(--rr-text-primary);outline:none;-webkit-animation:rr-dk-pop .14s cubic-bezier(.2,.8,.2,1) both;animation:rr-dk-pop .14s cubic-bezier(.2,.8,.2,1) both}`,
	`.${MENU.head}{padding:8px 12px 4px;font-size:12px;font-weight:600;line-height:1.45;color:var(--rr-text-secondary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}`,
	`.${MENU.note}{max-width:248px;margin:0;padding:8px 10px;font-size:13px;font-weight:400;line-height:1.5;color:var(--rr-text-primary);overflow-wrap:break-word;word-wrap:break-word}`,
	`.${MENU.row},.${MENU.back}{display:flex;align-items:center;width:100%;margin:0;border:0;background:transparent;color:inherit;font-family:inherit;text-align:left;white-space:nowrap;cursor:pointer;box-sizing:border-box;outline:none}`,
	`.${MENU.row}{height:34px;padding:0 12px;border-radius:8px;font-size:13px;font-weight:400;line-height:1.5}`,
	`.${MENU.row}>svg{flex:none;margin-right:10px}`,
	`.${MENU.row}>span,.${MENU.back}>span{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}`,
	`.${MENU.row}:hover,[data-rr-kbd] .${MENU.row}:focus{background:${SOFT}}`,
	`.${MENU.row}[disabled]{color:var(--rr-text-secondary);cursor:default}`,
	`.${MENU.row}[disabled]:hover{background:transparent}`,
	`.${MENU.more}{display:inline-flex;flex:none;margin-left:auto;padding-left:16px;color:var(--rr-text-secondary)}`,
	`.${MENU.back}{height:30px;padding:0 8px;border-radius:8px;font-size:12px;font-weight:600;line-height:1.45;color:var(--rr-text-secondary)}`,
	`.${MENU.back}>svg{flex:none;margin-right:6px}`,
	`.${MENU.back}:hover,[data-rr-kbd] .${MENU.back}:focus{background:${SOFT};color:var(--rr-text-primary)}`,
	`.${MENU.sep}{height:1px;margin:4px 8px;background:var(--k-line,rgba(10,10,10,.1))}`,
	`.${MENU.srOnly}{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}`,
	`@media (prefers-reduced-motion:reduce){.${MENU.box}{-webkit-animation:none;animation:none}}`,
].join('');

/** Inject the menus' stylesheet once per document (a no-op where there is no document). */
export function injectMenuStyles(): void {
	if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
	if (document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

/** Props for {@link DeskMenu}. */
export interface DeskMenuProps {
	/** What the menu opens under. */
	anchorRef: React.RefObject<HTMLElement | null>;
	/** Whether it is open. */
	open: boolean;
	/** Closes it. */
	onClose: () => void;
	/** The menu's name for a screen reader. */
	label: string;
	/** The list element (focus moves inside it). */
	listRef: React.RefObject<HTMLDivElement>;
	/** Keys inside the menu. */
	onKeyDown: (e: React.KeyboardEvent<HTMLDivElement>) => void;
	/** The rows. */
	children: React.ReactNode;
}

/**
 * One Desktop menu: positioned under its anchor, at its left edge, 6px below.
 *
 * @param props - See {@link DeskMenuProps}.
 * @returns The menu while open.
 */
export function DeskMenu({ anchorRef, open, onClose, label, listRef, onKeyDown, children }: DeskMenuProps): React.ReactElement {
	injectMenuStyles();
	return (
		<AnchoredPopup anchorRef={anchorRef} open={open} onClose={onClose} align="start" gap={6}>
			<div ref={listRef} className={MENU.box} role="menu" aria-label={label} tabIndex={-1} onKeyDown={onKeyDown}>
				{children}
			</div>
		</AnchoredPopup>
	);
}
