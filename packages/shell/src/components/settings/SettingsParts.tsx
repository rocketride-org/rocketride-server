// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS PARTS: small pieces the Settings sections share
// =============================================================================
//
// The button, card and lead line every section is built from, a row's "..."
// menu, the small question asked in place before something that cannot be
// undone, a quiet count, and an on/off switch. Drawn with the Settings
// classes (settingsStyles), so each host's theme and each look show through.
// =============================================================================

import React, { useEffect, useRef, useState } from 'react';
import { Ellipsis } from 'lucide-react';
import type { ButtonVariant } from '../button/Button';

// =============================================================================
// BUTTON, CARD, LEAD
// =============================================================================
//
// The shell's Button and Card style themselves inline, and an inline style wins
// over the sheet's hover, narrow and per-look rules. So these take their prop
// names and draw the sheet's classes instead.

/** Props for {@link SettingsButton}: Button's variant names plus the native button's own. */
export interface ISettingsButtonProps extends Omit<React.ButtonHTMLAttributes<HTMLButtonElement>, 'className'> {
	/** Defaults to `'secondary'`, the plain bordered button. */
	variant?: ButtonVariant;
	/** A square button holding only an icon (give it an aria-label). */
	iconOnly?: boolean;
}

/**
 * A Settings button.
 *
 * @param props - {@link ISettingsButtonProps}.
 * @returns The button.
 */
export const SettingsButton = React.forwardRef<HTMLButtonElement, ISettingsButtonProps>(({ variant = 'secondary', iconOnly, type = 'button', ...rest }, ref) => <button ref={ref} type={type} className={`rr-set-btn${variant === 'secondary' ? '' : ` is-${variant}`}${iconOnly ? ' is-icon' : ''}`} {...rest} />);
SettingsButton.displayName = 'SettingsButton';

/** Props for {@link SettingsCard}: Card's prop names. */
export interface ISettingsCardProps {
	/** The title, drawn as the card's heading. */
	header?: React.ReactNode;
	/** Given (even when it renders nothing), the title is a row with these at its right. */
	headerActions?: React.ReactNode;
	/** Draw the title as a small uppercase caption. */
	caption?: boolean;
	/** An extra class for the card. */
	className?: string;
	/** The rows. */
	children?: React.ReactNode;
}

/**
 * A Settings card.
 *
 * @param props - {@link ISettingsCardProps}.
 * @returns The card.
 */
export const SettingsCard: React.FC<ISettingsCardProps> = ({ header, headerActions, caption, className, children }) => {
	const title = header !== undefined && <h4 className={caption ? 'rr-set-cap' : undefined}>{header}</h4>;
	return (
		<div className={className ? `rr-set-card ${className}` : 'rr-set-card'}>
			{headerActions === undefined ? (
				title
			) : (
				<div className="rr-set-card-head">
					{title}
					{headerActions}
				</div>
			)}
			{children}
		</div>
	);
};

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
	/** The button's class in place of the quiet icon button's. */
	className?: string;
	/** The button's tooltip. */
	title?: string;
}

/** The items the arrows and the first focus reach. */
const ITEMS = '[role="menuitem"]:not([disabled])';

/**
 * A row's "..." button and the menu it opens. Esc, a press outside or a
 * pick closes it; arrows move between items.
 *
 * @param props - {@link IRowMenuProps}.
 * @returns The button and menu, or nothing when there are no items.
 */
export const RowMenu: React.FC<IRowMenuProps> = ({ label, items, icon = <Ellipsis size={16} aria-hidden="true" />, className, title }) => {
	const [open, setOpen] = useState(false);
	const wrap = useRef<HTMLSpanElement>(null);
	const btn = useRef<HTMLButtonElement>(null);

	// Close on a press outside; focus the first item on open
	useEffect(() => {
		if (!open) return undefined;
		const first = wrap.current?.querySelector<HTMLButtonElement>(ITEMS);
		first?.focus();
		const onDown = (e: PointerEvent | MouseEvent): void => {
			if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false);
		};
		document.addEventListener('mousedown', onDown);
		return () => document.removeEventListener('mousedown', onDown);
	}, [open]);

	if (!items.length) return null;

	/** Arrows move, Esc closes and gives focus back. */
	const onKey = (e: React.KeyboardEvent): void => {
		const rows = Array.from(wrap.current?.querySelectorAll<HTMLButtonElement>(ITEMS) ?? []);
		const at = rows.indexOf(document.activeElement as HTMLButtonElement);
		if (e.key === 'Escape') {
			e.stopPropagation();
			setOpen(false);
			btn.current?.focus();
		} else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
			e.preventDefault();
			const next = rows[(at + (e.key === 'ArrowDown' ? 1 : rows.length - 1)) % rows.length];
			next?.focus();
		} else if (e.key === 'Tab') setOpen(false);
	};

	return (
		<span ref={wrap} className="rr-set-menu-wrap" onKeyDown={open ? onKey : undefined}>
			{className ? (
				<button ref={btn} type="button" className={className} aria-haspopup="menu" aria-expanded={open} aria-label={label} title={title} onClick={() => setOpen(!open)}>
					{icon}
				</button>
			) : (
				<SettingsButton ref={btn} variant="ghost" iconOnly aria-haspopup="menu" aria-expanded={open} aria-label={label} title={title} onClick={() => setOpen(!open)}>
					{icon}
				</SettingsButton>
			)}
			{open && (
				<span className="rr-set-menu" role="menu" aria-label={label}>
					{items.map((item) => (
						<React.Fragment key={item.label}>
							{item.divider && <hr />}
							<button
								type="button"
								role="menuitem"
								tabIndex={-1}
								aria-disabled={item.why ? true : undefined}
								disabled={item.disabled}
								onClick={() => {
									if (item.why) return;
									setOpen(false);
									item.onPick();
								}}
							>
								{item.label}
							</button>
							{item.why && <span className="rr-set-menu-why">{item.why}</span>}
						</React.Fragment>
					))}
				</span>
			)}
		</span>
	);
};

// =============================================================================
// ASK
// =============================================================================

/**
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
				<SettingsButton ref={cancel} onClick={onNo} disabled={busy}>
					{onYes ? 'Cancel' : 'OK'}
				</SettingsButton>
				{onYes && (
					<SettingsButton variant="danger" onClick={onYes} disabled={busy}>
						{yes}
					</SettingsButton>
				)}
			</div>
		</div>
	);
};

// =============================================================================
// SMALL WORDS
// =============================================================================

/** A quiet count after a card's title: " · N". */
export const QuietCount: React.FC<{ n: number }> = ({ n }) => <span className="rr-set-n">{`· ${n}`}</span>;

/**
 * An on/off switch.
 *
 * @param props - Whether it is on, its label (read out), and the change handler.
 * @returns The switch.
 */
export const Toggle: React.FC<{ on: boolean; label: string; disabled?: boolean; onChange: (on: boolean) => void }> = ({ on, label, disabled, onChange }) => (
	<label className="rr-set-toggle">
		<input type="checkbox" role="switch" checked={on} disabled={disabled} aria-label={label} onChange={(e) => onChange(e.target.checked)} />
		<i aria-hidden="true" />
	</label>
);
