// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS PARTS: small pieces the Settings sections share
// =============================================================================
//
// The button and card every section is built from are the shell's own Button
// and Card, used directly. The lead line, a row's "..." menu, the question
// asked in place before something that cannot be undone, a quiet count and an
// on/off switch have no shared control yet: they read the --rr-* theme tokens
// and commonStyles only.
// =============================================================================

import React, { useEffect, useRef, useState } from 'react';
import { Ellipsis } from 'lucide-react';
import { Button } from '../button/Button';
import { AnchoredPopup } from '../AnchoredPopup';
import { commonStyles } from '../../themes/styles';

// =============================================================================
// LEAD
// =============================================================================

/**
 * A section's lead line, with an action or a status at its right.
 *
 * @param props - The words and what sits at the right.
 * @returns The line.
 */
export const SettingsLead: React.FC<{ text: string; right?: React.ReactNode }> = ({ text, right }) => (
	<div className="rr-set-actop">
		<p className="rr-set-lead">{text}</p>
		{right}
	</div>
);

// =============================================================================
// ROW MENU
// =============================================================================

/** One item of a row menu. */
export interface IRowMenuItem {
	/** What it says. */
	label: string;
	/** Runs it. */
	onPick: () => void;
	/** Why it cannot run now: the item stays, greyed, with this under it. */
	why?: string | undefined;
	/** Greyed with no reason given, and skipped by the arrows. */
	disabled?: boolean;
	/** Draw a line above it. */
	divider?: boolean;
}

/** Props for {@link RowMenu}. */
export interface IRowMenuProps {
	/** What the button reads as ("More for X"). */
	label: string;
	/** The items. */
	items: IRowMenuItem[];
	/** The button's glyph in place of the ellipsis. */
	icon?: React.ReactNode;
	/** The trigger's class, for a trigger that is a bare glyph (the setting's gear). */
	className?: string;
	/** The button's tooltip. */
	title?: string;
}

/** The items the arrows and the first focus reach. */
const ITEMS = '[role="menuitem"]:not([disabled])';

/**
 * One item, drawn with commonStyles.menuRow.
 *
 * @param props - The item and how the menu closes.
 * @returns The item.
 */
const RowMenuItem: React.FC<{ item: IRowMenuItem; close: () => void }> = ({ item, close }) => {
	const [hot, setHot] = useState(false);
	const off = Boolean(item.why || item.disabled);
	return (
		<>
			{item.divider && <hr style={{ height: 1, margin: '4px 6px', border: 0, background: 'var(--rr-border)' }} />}
			{/* Raw button: the shell has no keyboard-operable menu row (PopupRow is a div with no focus) */}
			<button
				type="button"
				role="menuitem"
				tabIndex={-1}
				aria-disabled={item.why ? true : undefined}
				disabled={item.disabled}
				style={{ ...commonStyles.menuRow, width: '100%', border: 0, font: 'inherit', fontSize: commonStyles.menuRow.fontSize, textAlign: 'left', background: hot && !off ? 'var(--rr-bg-list-hover)' : 'transparent', color: off ? 'var(--rr-text-disabled)' : 'var(--rr-text-primary)', cursor: off ? 'not-allowed' : 'pointer', outline: 0 }}
				onMouseEnter={() => setHot(true)}
				onMouseLeave={() => setHot(false)}
				onFocus={() => setHot(true)}
				onBlur={() => setHot(false)}
				onClick={() => {
					if (item.why) return;
					close();
					item.onPick();
				}}
			>
				{item.label}
			</button>
			{item.why && <span className="rr-set-menu-why">{item.why}</span>}
		</>
	);
};

/**
 * A row's "..." button and the menu it opens, in the shell's AnchoredPopup
 * (Esc and a press outside close it); arrows move between items.
 *
 * @param props - {@link IRowMenuProps}.
 * @returns The button and menu, or nothing when there are no items.
 */
export const RowMenu: React.FC<IRowMenuProps> = ({ label, items, icon = <Ellipsis size={16} aria-hidden="true" />, className, title }) => {
	const [open, setOpen] = useState(false);
	const wrap = useRef<HTMLSpanElement>(null);
	const list = useRef<HTMLDivElement>(null);
	const btn = useRef<HTMLButtonElement>(null);

	// Focus the first item on open. AnchoredPopup draws the menu hidden until it
	// is measured, and a hidden element takes no focus: wait a frame (as SelectMenu does).
	useEffect(() => {
		if (!open || typeof requestAnimationFrame !== 'function') return undefined;
		const frame = requestAnimationFrame(() => list.current?.querySelector<HTMLButtonElement>(ITEMS)?.focus());
		return () => cancelAnimationFrame(frame);
	}, [open]);

	if (!items.length) return null;

	/** Closes and gives focus back to the trigger. */
	const close = (): void => {
		setOpen(false);
		btn.current?.focus();
	};

	/** Arrows move; Tab closes. Esc is AnchoredPopup's. */
	const onKey = (e: React.KeyboardEvent): void => {
		const rows = Array.from(list.current?.querySelectorAll<HTMLButtonElement>(ITEMS) ?? []);
		const at = rows.indexOf(document.activeElement as HTMLButtonElement);
		if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
			e.preventDefault();
			const next = rows[(at + (e.key === 'ArrowDown' ? 1 : rows.length - 1)) % rows.length];
			next?.focus();
		} else if (e.key === 'Tab') setOpen(false);
	};

	return (
		<span ref={wrap} className="rr-set-menu-wrap">
			{className ? (
				// Raw button: the setting's gear is a bare glyph shown on row hover; Button has no bare variant
				<button ref={btn} type="button" className={className} aria-haspopup="menu" aria-expanded={open} aria-label={label} title={title} onClick={() => setOpen(!open)}>
					{icon}
				</button>
			) : (
				<Button variant="ghost" ref={btn} iconOnly aria-haspopup="menu" aria-expanded={open} aria-label={label} title={title} onClick={() => setOpen(!open)}>
					{icon}
				</Button>
			)}
			<AnchoredPopup anchorRef={wrap} open={open} onClose={close} align="end" style={{ ...commonStyles.popupMenu, minWidth: 220, maxWidth: 260 }}>
				<div ref={list} role="menu" aria-label={label} onKeyDown={onKey}>
					{items.map((item) => (
						<RowMenuItem key={item.label} item={item} close={close} />
					))}
				</div>
			</AnchoredPopup>
		</span>
	);
};

// =============================================================================
// ASK
// =============================================================================

/**
 * The shell has no in-place confirm prompt (ConfirmDialog is a modal), so the
 * layout is the kit's; its buttons are the shell's Button.
 *
 * The question asked in place under a row before something that cannot be
 * undone: the words, then Cancel (focused, so Enter never does it) and the
 * warm button.
 *
 * @param props - The words, the button's label, busy, and the two answers.
 * @returns The question.
 */
export const Ask: React.FC<{ children: React.ReactNode; yes?: string | undefined; busy?: boolean; onYes?: (() => void) | undefined; onNo: () => void }> = ({ children, yes, busy, onYes, onNo }) => {
	const cancel = useRef<HTMLButtonElement>(null);
	useEffect(() => cancel.current?.focus(), []);
	return (
		<div className="rr-set-ask" role="group">
			<p className="rr-set-p">{children}</p>
			<div className="rr-set-actions">
				<Button variant="secondary" ref={cancel} onClick={onNo} disabled={busy}>
					{onYes ? 'Cancel' : 'OK'}
				</Button>
				{onYes && (
					<Button variant="danger" onClick={onYes} disabled={busy}>
						{yes}
					</Button>
				)}
			</div>
		</div>
	);
};

// =============================================================================
// SMALL WORDS
// =============================================================================

/** A card title's own box: no margin, the header row's font and colour, and its words laid out as the row lays them. */
const CARD_TITLE: React.CSSProperties = { display: 'flex', alignItems: 'center', margin: 0, font: 'inherit', color: 'inherit' };

/**
 * A section card's title, as a heading for screen readers' heading list: Card
 * draws its header slot in a plain row, so the words go in an h4 (the level
 * the section's h3 title sits over), drawn exactly as the row draws them. The
 * header's actions stay in Card's headerActions, outside the heading.
 *
 * @param props - The title's words (a quiet count may follow them).
 * @returns The heading.
 */
export const CardTitle: React.FC<{ children: React.ReactNode }> = ({ children }) => <h4 style={CARD_TITLE}>{children}</h4>;

/** A quiet count after a card's title: " · N". */
export const QuietCount: React.FC<{ n: number }> = ({ n }) => <span className="rr-set-n">{`· ${n}`}</span>;

/**
 * An on/off switch. The shell has no switch control (Checkbox is a box), so
 * it keeps its own rule in settingsStyles, coloured with the tokens of
 * Button's primary.
 *
 * @param props - Whether it is on, its label (read out), and the change handler.
 * @returns The switch.
 */
export const Toggle: React.FC<{ on: boolean; label: string; disabled?: boolean; onChange: (on: boolean) => void }> = ({ on, label, disabled, onChange }) => (
	<label className="rr-set-toggle">
		{/* Raw input: the shell has no switch control */}
		<input type="checkbox" role="switch" checked={on} disabled={disabled} aria-label={label} onChange={(e) => onChange(e.target.checked)} />
		<i aria-hidden="true" />
	</label>
);
