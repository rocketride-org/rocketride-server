// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * SelectMenu — a select-style field whose list can carry more than choices.
 *
 * The trigger looks like the form's other inputs (border, padding, the value
 * or a muted placeholder, a chevron at the right) and toggles a list drawn in
 * an AnchoredPopup as wide as the trigger. Each row shows a check when it is
 * the one chosen, its label, and may carry a trailing action of its own (a
 * small ghost Button such as Edit or View) that runs without choosing the
 * row. A disabled row is shown muted and cannot be chosen. Footer rows (verbs
 * such as "Add connection…") follow the rows under a divider.
 *
 * Choosing a row calls onSelect and closes the list; an action or a footer
 * row closes the list and then runs its onClick. The list does not open when
 * the trigger is disabled or when there is nothing to show.
 */

import React, { CSSProperties, ReactElement, useRef, useState } from 'react';
import { commonStyles } from '../../themes/styles';
import { AnchoredPopup } from '../AnchoredPopup';
import { BxCheck, BxChevronDown } from '../BoxIcon';
import { Button } from '../button/Button';
import { PopupRow } from '../PopupRow';

// =============================================================================
// TYPES
// =============================================================================

/** A trailing action on a row, or a footer row. */
export interface ISelectMenuAction {
	/** Its words (`Edit`, `Add connection…`). */
	label: string;
	/** Runs it; the list closes first. */
	onClick: () => void;
}

/** One row of the list. */
export interface ISelectMenuOption {
	/** Its id, handed to onSelect. */
	id: string;
	/** What the row shows. */
	label: React.ReactNode;
	/** Whether it is the one chosen: a check mark before it. */
	selected?: boolean;
	/** Shown muted and not choosable (a line such as "No OpenAI connection is available to you"). */
	disabled?: boolean;
	/** A trailing action of its own; clicking it does not choose the row. */
	action?: ISelectMenuAction;
}

/** Props for SelectMenu. */
export interface ISelectMenuProps {
	/** The trigger's element id (a PropertyField's label points at it). */
	id?: string;
	/** What the trigger shows; empty or undefined shows the placeholder. */
	value?: React.ReactNode;
	/** The trigger's muted words when nothing is shown. */
	placeholder?: string;
	/** The rows. */
	options: ISelectMenuOption[];
	/** A row was chosen; the list closes. */
	onSelect: (id: string) => void;
	/** Rows under a divider after the options, each a verb. */
	footer?: ISelectMenuAction[];
	/** Draws the trigger as wrong (the error colour), and sets aria-invalid. */
	invalid?: boolean;
	/** Nothing opens. */
	disabled?: boolean;
	/** The trigger's accessible name. */
	'aria-label'?: string;
	/** The trigger's described-by ids. */
	'aria-describedby'?: string;
}

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The trigger: the form's input look, laid out as text then chevron.
	trigger: {
		...commonStyles.inputField,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'space-between',
		gap: 8,
		textAlign: 'left',
		cursor: 'pointer',
	} as CSSProperties,

	// The trigger drawn as wrong.
	triggerInvalid: {
		borderColor: 'var(--rr-color-error)',
	} as CSSProperties,

	// The trigger when nothing opens.
	triggerDisabled: {
		...commonStyles.buttonDisabled,
	} as CSSProperties,

	// The value, cut with an ellipsis when it is wider than the trigger.
	value: {
		...commonStyles.textEllipsis,
		flex: 1,
		minWidth: 0,
	} as CSSProperties,

	// The placeholder's muted words.
	placeholder: {
		...commonStyles.textEllipsis,
		flex: 1,
		minWidth: 0,
		color: 'var(--rr-text-disabled)',
	} as CSSProperties,

	// The chevron at the right of the trigger.
	chevron: {
		display: 'inline-flex',
		flex: 'none',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	// The list's chrome.
	menu: {
		...commonStyles.popupMenu,
		maxHeight: 320,
		overflowY: 'auto',
	} as CSSProperties,

	// One row: its choosable body, then its action.
	line: {
		display: 'flex',
		alignItems: 'center',
		gap: 4,
	} as CSSProperties,

	// The choosable body of a row, taking the room the action leaves.
	lineBody: {
		flex: 1,
		minWidth: 0,
	} as CSSProperties,

	// A row that is shown and cannot be chosen: the same cells, muted, with no hover.
	lineOff: {
		...commonStyles.menuRow,
		flex: 1,
		minWidth: 0,
		padding: '6px 10px',
		cursor: 'default',
		color: 'var(--rr-text-disabled)',
	} as CSSProperties,

	// The check column, kept as wide when empty so the labels line up.
	check: {
		display: 'inline-flex',
		flex: 'none',
		width: 14,
		color: 'var(--rr-color-success)',
	} as CSSProperties,

	// A row's label.
	label: {
		...commonStyles.textEllipsis,
		flex: 1,
		minWidth: 0,
	} as CSSProperties,

	// The divider between the rows and the footer.
	divider: {
		...commonStyles.divider,
		margin: '5px 0',
	} as CSSProperties,
};

// =============================================================================
// HELPERS
// =============================================================================

/**
 * Whether the trigger has nothing to show (undefined, null or an empty string).
 *
 * @param value - The trigger's value.
 * @returns True when the placeholder shows.
 */
function isEmpty(value: React.ReactNode): boolean {
	return value === undefined || value === null || value === '';
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the trigger and, while open, its list.
 *
 * @param props - {@link ISelectMenuProps}.
 * @returns The control.
 */
export function SelectMenu({ id, value, placeholder, options, onSelect, footer = [], invalid = false, disabled = false, 'aria-label': ariaLabel, 'aria-describedby': ariaDescribedBy }: ISelectMenuProps): ReactElement {
	const anchorRef = useRef<HTMLButtonElement | null>(null);
	const [open, setOpen] = useState(false);
	// The list opens only when it is enabled and has something to show
	const canOpen = !disabled && (options.length > 0 || footer.length > 0);
	const shown = open && canOpen;

	/** Toggles the list from the trigger. */
	const handleToggle = (): void => {
		if (!canOpen) return;
		setOpen((was) => !was);
	};

	/**
	 * Chooses a row: the list closes, focus goes back to the trigger (the
	 * row it was on is gone), and the id goes to onSelect.
	 *
	 * @param option - The row.
	 */
	const handleChoose = (option: ISelectMenuOption): void => {
		setOpen(false);
		anchorRef.current?.focus();
		onSelect(option.id);
	};

	/**
	 * Runs a row's action or a footer row: the list closes and focus goes
	 * back to the trigger first.
	 *
	 * @param action - The action.
	 */
	const handleAction = (action: ISelectMenuAction): void => {
		setOpen(false);
		anchorRef.current?.focus();
		action.onClick();
	};

	/**
	 * One row: its check, its label, and its own action beside the choosable
	 * body, so a click on the action never reaches the row.
	 *
	 * @param option - The row.
	 * @returns The row.
	 */
	const renderOption = (option: ISelectMenuOption): ReactElement => {
		const action = option.action;
		const cells = (
			<>
				<span style={styles.check}>{option.selected && <BxCheck size={14} />}</span>
				<span style={styles.label}>{option.label}</span>
			</>
		);
		return (
			<div key={option.id} role="option" aria-selected={Boolean(option.selected)} aria-disabled={option.disabled || undefined} style={styles.line}>
				{option.disabled ? (
					<div style={styles.lineOff}>{cells}</div>
				) : (
					<div style={styles.lineBody}>
						<PopupRow onClick={() => handleChoose(option)}>{cells}</PopupRow>
					</div>
				)}
				{action && (
					<Button variant="ghost" small onClick={() => handleAction(action)}>
						{action.label}
					</Button>
				)}
			</div>
		);
	};

	return (
		<>
			{/* The trigger is this control's own element */}
			<button ref={anchorRef} type="button" id={id} style={{ ...styles.trigger, ...(invalid ? styles.triggerInvalid : null), ...(disabled ? styles.triggerDisabled : null) }} disabled={disabled} aria-haspopup="listbox" aria-expanded={shown} aria-invalid={invalid || undefined} aria-label={ariaLabel} aria-describedby={ariaDescribedBy} onClick={handleToggle}>
				{isEmpty(value) ? <span style={styles.placeholder}>{placeholder}</span> : <span style={styles.value}>{value}</span>}
				<span style={styles.chevron}>
					<BxChevronDown size={16} />
				</span>
			</button>
			<AnchoredPopup anchorRef={anchorRef} open={shown} onClose={() => setOpen(false)} matchAnchorWidth style={styles.menu}>
				<div role="listbox" aria-label={ariaLabel}>
					{options.map(renderOption)}
				</div>
				{options.length > 0 && footer.length > 0 && <div role="separator" style={styles.divider} />}
				{footer.map((item) => (
					<PopupRow key={item.label} onClick={() => handleAction(item)}>
						<span style={styles.check} />
						<span style={styles.label}>{item.label}</span>
					</PopupRow>
				))}
			</AnchoredPopup>
		</>
	);
}
