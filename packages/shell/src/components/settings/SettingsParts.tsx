// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS PARTS: small pieces the Settings sections share
// =============================================================================
//
// A row's "..." menu, the small question asked in place before something
// that cannot be undone, a quiet count, and an on/off switch. Drawn with the
// Settings classes (settingsStyles), so each host's theme shows through.
// =============================================================================

import React, { useEffect, useRef, useState } from 'react';
import { Ellipsis } from 'lucide-react';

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
	/** Draw a line above it. */
	divider?: boolean;
}

/**
 * A row's "..." button and the menu it opens. Esc, a press outside or a
 * pick closes it; arrows move between items.
 *
 * @param props - The items and the label the button reads as ("More for X").
 * @returns The button and menu, or nothing when there are no items.
 */
export const RowMenu: React.FC<{ label: string; items: IRowMenuItem[] }> = ({ label, items }) => {
	const [open, setOpen] = useState(false);
	const wrap = useRef<HTMLSpanElement>(null);
	const btn = useRef<HTMLButtonElement>(null);

	// Close on a press outside; focus the first item on open
	useEffect(() => {
		if (!open) return undefined;
		const first = wrap.current?.querySelector<HTMLButtonElement>('[role="menuitem"]');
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
		const rows = Array.from(wrap.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? []);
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
			<button ref={btn} type="button" className="rr-set-btn is-quiet is-icon" aria-haspopup="menu" aria-expanded={open} aria-label={label} onClick={() => setOpen(!open)}>
				<Ellipsis size={16} aria-hidden="true" />
			</button>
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
				<button ref={cancel} type="button" className="rr-set-btn" onClick={onNo} disabled={busy}>
					{onYes ? 'Cancel' : 'OK'}
				</button>
				{onYes && (
					<button type="button" className="rr-set-btn is-danger" onClick={onYes} disabled={busy}>
						{yes}
					</button>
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
