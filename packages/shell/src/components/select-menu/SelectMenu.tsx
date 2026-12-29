// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * SelectMenu — a select-style field whose list can carry more than choices.
 *
 * The trigger looks like the form's other inputs (border, padding, the value
 * or a muted placeholder, a chevron at the right) and toggles a list drawn in
 * an AnchoredPopup at least as wide as the trigger, and wider when a row needs
 * it, so no label is cut short while the page has room. Each row shows a check when it is
 * the one chosen, its label, and may carry a trailing action of its own (a
 * small ghost Button such as Edit or View) that runs without choosing the
 * row. A disabled row is shown muted and cannot be chosen. Footer rows (verbs
 * such as "Add connection…") follow the rows under a divider.
 *
 * Rows that carry the same `group` one after another sit under that group's
 * heading.
 *
 * Choosing a row calls onSelect and closes the list; an action or a footer
 * row closes the list and then runs its onClick. The list does not open when
 * the trigger is disabled or when there is nothing to show.
 *
 * The keyboard works as on a native select: Down or Up on the trigger opens
 * the list and focus moves into it; Up, Down, Home and End move the marked
 * row, Enter or Space chooses it, and typing marks the next row whose label
 * starts with the letters typed; Escape closes and focus goes back to the
 * trigger. The list is drawn at the end of the page (AnchoredPopup's portal),
 * so Tab past its last stop, or Shift+Tab before its first, closes it and
 * goes on from the trigger. The trigger shows the fields' keyboard focus ring.
 */

import React, { CSSProperties, ReactElement, useEffect, useRef, useState } from 'react';
import { commonStyles } from '../../themes/styles';
import { installKeyboardMode } from '../../util/keyboardMode';
import { AnchoredPopup } from '../AnchoredPopup';
import { BxCheck, BxChevronDown } from '../BoxIcon';
import { Button } from '../button/Button';
import { FIELD_RING_CLASS } from '../input-field/InputField';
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
	/**
	 * The heading of the group it belongs to. Rows with the same group one
	 * after another are drawn under one heading; a row with none has no heading.
	 */
	group?: string;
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

/** The widest the list is: the page, less the 8px AnchoredPopup keeps it off each edge. */
const PAGE_WIDTH = 'calc(100vw - 16px)';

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
		// As wide as its longest row, within the page. The least width the component adds is held to the same
		// limit: a minimum wider than the page would win over maxWidth.
		width: 'max-content',
		maxWidth: PAGE_WIDTH,
	} as CSSProperties,

	// One row: its choosable body, then its action.
	line: {
		display: 'flex',
		alignItems: 'center',
		gap: 4,
	} as CSSProperties,

	// The row the keyboard marks: the hover colour, so the mouse and the keys mark rows alike.
	lineActive: {
		background: 'var(--rr-bg-surface-alt)',
		borderRadius: commonStyles.menuRow.borderRadius,
	} as CSSProperties,

	// A group's heading, its words lined up with the rows' labels.
	groupHead: {
		...commonStyles.labelUppercase,
		padding: '6px 10px 2px',
	} as CSSProperties,

	// The list takes focus to hear the keys; the marked row shows where it is.
	list: {
		outline: 'none',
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

/**
 * The words of a label, its strings and numbers joined in order (what typing
 * a row's first letters is matched against).
 *
 * @param node - The label.
 * @returns The words.
 */
function textOf(node: React.ReactNode): string {
	let out = '';
	React.Children.forEach(node, (child) => {
		if (typeof child === 'string' || typeof child === 'number') out += String(child);
		else if (React.isValidElement(child)) out += textOf((child.props as { children?: React.ReactNode }).children);
	});
	return out;
}

/** How long typed letters keep adding to one search, in ms. */
const TYPE_AHEAD_MS = 500;

/** Counter that makes each SelectMenu's row ids unique on the page. */
let nextMenu = 0;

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
	const boxRef = useRef<HTMLDivElement | null>(null);
	const listRef = useRef<HTMLDivElement | null>(null);
	const typed = useRef({ text: '', at: 0 });
	const [open, setOpen] = useState(false);
	// The trigger's width while the list is open: the least the list is, so it never looks narrower than its field
	const [least, setLeast] = useState(0);
	// The row the keyboard marks, by its index in options (-1: none)
	const [marked, setActive] = useState(-1);
	// The mark as it reads against the options now: a live update that drops its row leaves none marked
	const active = marked < options.length ? marked : -1;
	// The id the list is named by; its rows' ids follow it (aria-activedescendant)
	const [listId] = useState(() => `rr-select-menu-${++nextMenu}`);
	// The list opens only when it is enabled and has something to show
	const canOpen = !disabled && (options.length > 0 || footer.length > 0);
	const shown = open && canOpen;
	// The rows that can be chosen, by index in options
	const choosable = options.flatMap((option, index) => (option.disabled ? [] : [index]));

	// The focus ring shows only while the keyboard is in use; start telling the two apart
	useEffect(() => installKeyboardMode(), []);

	// Focus moves into the list as it opens. AnchoredPopup draws it hidden
	// until it is measured, and a hidden element takes no focus: wait a frame.
	useEffect(() => {
		if (!shown || typeof requestAnimationFrame !== 'function') return undefined;
		const frame = requestAnimationFrame(() => listRef.current?.focus());
		return () => cancelAnimationFrame(frame);
	}, [shown]);

	// The least width follows the trigger while the list is open (a page that is resized narrows its fields).
	// Absent where there is no layout (tests): the width measured as the list opened stands.
	useEffect(() => {
		const trigger = anchorRef.current;
		if (!open || !trigger || typeof ResizeObserver === 'undefined') return undefined;
		const sized = new ResizeObserver(() => setLeast(trigger.offsetWidth));
		sized.observe(trigger);
		return () => sized.disconnect();
	}, [open]);

	// The marked row stays in sight as the keys move it through a long list
	useEffect(() => {
		if (shown && active >= 0) listRef.current?.querySelector<HTMLElement>(`#${listId}-${active}`)?.scrollIntoView({ block: 'nearest' });
	}, [shown, active, listId]);

	/** Opens the list with the chosen row marked (else the first that can be chosen). */
	const openList = (): void => {
		const chosen = options.findIndex((option) => option.selected && !option.disabled);
		setActive(chosen >= 0 ? chosen : (choosable[0] ?? -1));
		setLeast(anchorRef.current?.offsetWidth ?? 0);
		setOpen(true);
	};

	/** Closes the list; focus that was in it goes back to the trigger. */
	const close = (): void => {
		const hadFocus = typeof document !== 'undefined' && Boolean(boxRef.current?.contains(document.activeElement));
		setOpen(false);
		if (hadFocus) anchorRef.current?.focus();
	};

	/** Toggles the list from the trigger. */
	const handleToggle = (): void => {
		if (!canOpen) return;
		if (open) setOpen(false);
		else openList();
	};

	/**
	 * Down or Up on the closed trigger opens the list, as on a native select.
	 *
	 * @param event - The key press.
	 */
	const handleTriggerKey = (event: React.KeyboardEvent<HTMLButtonElement>): void => {
		if (shown || !canOpen || (event.key !== 'ArrowDown' && event.key !== 'ArrowUp')) return;
		event.preventDefault();
		openList();
	};

	/**
	 * Marks the next row whose label starts with the letters typed. A run of
	 * one letter steps through the rows that start with it.
	 *
	 * @param letter - The letter just typed.
	 */
	const typeAhead = (letter: string): void => {
		const now = Date.now();
		const text = now - typed.current.at > TYPE_AHEAD_MS ? letter : typed.current.text + letter;
		typed.current = { text, at: now };
		const wanted = text.toLowerCase();
		const oneLetter = wanted.split('').every((c) => c === wanted[0]);
		// One letter searches from the row after the marked one; more letters from the marked one
		const at = choosable.indexOf(active);
		const from = at < 0 ? 0 : at + (oneLetter ? 1 : 0);
		const order = [...choosable.slice(from), ...choosable.slice(0, from)];
		const prefix = oneLetter ? wanted[0] : wanted;
		const hit = order.find((index) => textOf(options[index].label).trim().toLowerCase().startsWith(prefix));
		if (hit !== undefined) setActive(hit);
	};

	/**
	 * The list's keys. Moving the mark brings focus back to the list (it may
	 * have been on a row's action or a footer row).
	 *
	 * @param event - The key press, from the list or anything in the popup.
	 */
	const handleListKey = (event: React.KeyboardEvent<HTMLDivElement>): void => {
		const onList = event.target === listRef.current;
		const at = choosable.indexOf(active);
		/** Marks a row (when there is one) and keeps the key from scrolling the page. */
		const mark = (index: number | undefined): void => {
			event.preventDefault();
			if (index !== undefined) setActive(index);
			listRef.current?.focus();
		};
		switch (event.key) {
			case 'ArrowDown':
				mark(choosable[at < 0 ? 0 : Math.min(at + 1, choosable.length - 1)]);
				return;
			case 'ArrowUp':
				mark(choosable[at < 0 ? choosable.length - 1 : Math.max(at - 1, 0)]);
				return;
			case 'Home':
				mark(choosable[0]);
				return;
			case 'End':
				mark(choosable[choosable.length - 1]);
				return;
			case 'Enter':
			case ' ':
				// On a row's action or a footer row the key belongs to that element
				if (!onList) return;
				event.preventDefault();
				if (active >= 0 && !options[active].disabled) handleChoose(options[active]);
				return;
			case 'Tab': {
				// The popup sits at the end of the page: leaving it goes on from the trigger
				const stops = Array.from(boxRef.current?.querySelectorAll<HTMLElement>('[tabindex="0"],button:not([disabled])') ?? []);
				const leaving = event.shiftKey ? onList || event.target === stops[0] : stops.length === 0 || event.target === stops[stops.length - 1];
				if (!leaving) return;
				// Forward, the browser then moves on from the trigger; back, the trigger is where focus lands
				if (event.shiftKey) event.preventDefault();
				close();
				return;
			}
			default:
				if (event.key.length === 1 && event.key !== ' ' && !event.ctrlKey && !event.metaKey && !event.altKey) typeAhead(event.key);
		}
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
	 * body, so a click on the action never reaches the row. The mouse marks
	 * the row it is over, as the keys do.
	 *
	 * @param option - The row.
	 * @param index - Its index in options.
	 * @returns The row.
	 */
	const renderOption = (option: ISelectMenuOption, index: number): ReactElement => {
		const action = option.action;
		const cells = (
			<>
				<span style={styles.check}>{option.selected && <BxCheck size={14} />}</span>
				<span style={styles.label}>{option.label}</span>
			</>
		);
		return (
			<div key={option.id} id={`${listId}-${index}`} role="option" aria-selected={Boolean(option.selected)} aria-disabled={option.disabled || undefined} style={index === active ? { ...styles.line, ...styles.lineActive } : styles.line} onMouseEnter={option.disabled ? undefined : () => setActive(index)}>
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

	/**
	 * The rows, those of one group one after another under its heading.
	 *
	 * @returns The rows and groups, in order.
	 */
	const renderRows = (): ReactElement[] => {
		const out: ReactElement[] = [];
		let index = 0;
		while (index < options.length) {
			const group = options[index].group;
			if (group === undefined) {
				out.push(renderOption(options[index], index));
				index++;
				continue;
			}
			// The run of rows in this group, under one heading that names the group
			const headId = `${listId}-group-${index}`;
			const rows: ReactElement[] = [];
			while (index < options.length && options[index].group === group) {
				rows.push(renderOption(options[index], index));
				index++;
			}
			out.push(
				<div key={headId} role="group" aria-labelledby={headId}>
					<div id={headId} role="presentation" style={styles.groupHead}>
						{group}
					</div>
					{rows}
				</div>
			);
		}
		return out;
	};

	return (
		<>
			{/* The trigger is this control's own element */}
			<button ref={anchorRef} type="button" id={id} className={FIELD_RING_CLASS} style={{ ...styles.trigger, ...(invalid ? styles.triggerInvalid : null), ...(disabled ? styles.triggerDisabled : null) }} disabled={disabled} aria-haspopup="listbox" aria-expanded={shown} aria-controls={shown ? listId : undefined} aria-invalid={invalid || undefined} aria-label={ariaLabel} aria-describedby={ariaDescribedBy} onClick={handleToggle} onKeyDown={handleTriggerKey}>
				{isEmpty(value) ? <span style={styles.placeholder}>{placeholder}</span> : <span style={styles.value}>{value}</span>}
				<span style={styles.chevron}>
					<BxChevronDown size={16} />
				</span>
			</button>
			<AnchoredPopup anchorRef={anchorRef} open={shown} onClose={close} style={{ ...styles.menu, minWidth: `min(${least}px, ${PAGE_WIDTH})` }}>
				<div ref={boxRef} onKeyDown={handleListKey}>
					<div ref={listRef} id={listId} role="listbox" tabIndex={-1} aria-label={ariaLabel} aria-activedescendant={active >= 0 ? `${listId}-${active}` : undefined} style={styles.list}>
						{renderRows()}
					</div>
					{options.length > 0 && footer.length > 0 && <div role="separator" style={styles.divider} />}
					{footer.map((item) => (
						<PopupRow key={item.label} onClick={() => handleAction(item)}>
							<span style={styles.check} />
							<span style={styles.label}>{item.label}</span>
						</PopupRow>
					))}
				</div>
			</AnchoredPopup>
		</>
	);
}
