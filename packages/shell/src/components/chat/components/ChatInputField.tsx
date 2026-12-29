// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ChatInputField — the pinned composer row: an optional leading slot (reserved
 * for future attachments), an auto-growing textarea, and the stock primary Send
 * Button. Enter sends; Shift+Enter inserts a newline. The whole row is disabled
 * (input + Send) when `disabled` is true — callers pass the global connection
 * state; this component never imports shell. Send stays enabled during a turn: a send then queues.
 *
 * The textarea (rather than the stock single-line InputField) is required so
 * Shift+Enter can insert a newline; it is styled from the same
 * `commonStyles.inputField` base the InputField wraps.
 *
 * With a `controlsRow` the composer is one bordered box at the chat column's
 * width: the input on top, the host's `tray` under it when it has one, and along
 * the box's bottom edge the host's `start`
 * controls at the left and its `end` controls, Stop and Send at the right. In a
 * narrow container the bar wraps: the right-hand group drops to a line of its
 * own, still at the right. Without a `controlsRow` the composer is the row it
 * has always been.
 */

import { CHAT_COLUMN_MAX_WIDTH, type ChatTurnView, type ChatVariant } from '../types';
import React, { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { commonStyles } from '../../../themes/styles';
import { Button } from '../../button/Button';

// =============================================================================
// STYLES
// =============================================================================

/** The tallest the input grows before it scrolls. */
const TEXTAREA_MAX_HEIGHT = 120;

const styles = {
	container: {
		flexShrink: 0,
		borderTop: '1px solid var(--rr-border)',
		padding: '12px 16px',
		backgroundColor: 'var(--rr-bg-paper)',
	} as CSSProperties,

	// The transcript's: no band of its own, the box stands on the page under the thread.
	containerOpen: {
		flexShrink: 0,
		padding: '4px 16px 16px',
	} as CSSProperties,

	// The transcript's box, a card.
	boxOpen: { borderRadius: 12, background: 'var(--rr-bg-card)' } as CSSProperties,

	inner: {
		display: 'flex',
		alignItems: 'flex-end',
		gap: 10,
		maxWidth: CHAT_COLUMN_MAX_WIDTH,
		margin: '0 auto',
	} as CSSProperties,

	textarea: (focused: boolean, disabled: boolean): CSSProperties => ({
		...commonStyles.inputField,
		resize: 'none' as const,
		minHeight: 36,
		maxHeight: TEXTAREA_MAX_HEIGHT,
		overflowY: 'auto' as const,
		lineHeight: 1.5,
		borderColor: focused ? 'var(--rr-border-focus)' : disabled ? 'var(--rr-border)' : 'var(--rr-border-input)',
		opacity: disabled ? 0.6 : 1,
		transition: 'border-color 0.15s',
	}),

	// With a controlsRow: the one box, the chat column's width and centred. It
	// draws the input's border, so the focus ring follows the input's focus.
	box: (focused: boolean, disabled: boolean): CSSProperties => ({
		maxWidth: CHAT_COLUMN_MAX_WIDTH,
		margin: '0 auto',
		boxSizing: 'border-box',
		// longhands only: React warns when a shorthand and its longhand change apart
		borderWidth: 1,
		borderStyle: 'solid',
		borderColor: focused ? 'var(--rr-border-focus)' : disabled ? 'var(--rr-border)' : 'var(--rr-border-input)',
		borderRadius: 8,
		background: 'var(--rr-bg-input)',
		transition: 'border-color 0.15s',
	}),

	// The input inside the box: no border of its own.
	boxText: (disabled: boolean): CSSProperties => ({
		display: 'block',
		width: '100%',
		boxSizing: 'border-box',
		margin: 0,
		padding: '10px 12px 4px',
		border: 0,
		outline: 'none',
		background: 'transparent',
		color: 'var(--rr-text-primary)',
		fontFamily: 'inherit',
		fontSize: 13,
		lineHeight: 1.5,
		resize: 'none',
		minHeight: 40,
		maxHeight: TEXTAREA_MAX_HEIGHT,
		overflowY: 'auto',
		opacity: disabled ? 0.6 : 1,
	}),

	// The host's tray, between the input and the bar, the box's full width under a top rule.
	tray: {
		margin: '4px 12px 0',
		paddingTop: 10,
		paddingBottom: 6,
		borderTop: '1px solid var(--rr-border)',
	} as CSSProperties,

	// Along the box's bottom edge. It wraps in a narrow container. Every item's
	// top margin spaces the lines and later items' left margin spaces the
	// columns (flexbox gap needs Chrome 84 and Safari 14.1).
	bar: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		padding: '0 6px 6px 8px',
	} as CSSProperties,

	barStart: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		minWidth: 0,
		// the space between the groups when they share a line; it leaves no inset when the end group wraps
		marginRight: 8,
	} as CSSProperties,

	// The left margin keeps the group at the right edge, on the start group's
	// line or on one of its own.
	barEnd: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		justifyContent: 'flex-end',
		minWidth: 0,
		marginLeft: 'auto',
	} as CSSProperties,

	// A group's first item, and each later one.
	barLead: { display: 'flex', marginTop: 4 } as CSSProperties,
	barItem: { display: 'flex', marginTop: 4, marginLeft: 6 } as CSSProperties,

	// The optional hint line, centred under the row in the chat column.
	hint: {
		maxWidth: CHAT_COLUMN_MAX_WIDTH,
		margin: '6px auto 0',
		fontSize: 11,
		color: 'var(--rr-text-caption)',
		textAlign: 'center',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

export interface ChatInputFieldProps {
	onSend: (text: string) => void;
	disabled?: boolean;
	placeholder?: string;
	/** Optional node rendered before the input field (reserved for attachments). */
	leadingInputSlot?: ReactNode;
	/**
	 * The host's controls along the bottom edge of the composer, which is then
	 * one bordered box at the chat column's width with the input on top: `start`
	 * at the left, `end` at the right before Stop and Send. The bar wraps in a
	 * narrow container. `tray`, when given, is drawn inside the box between the
	 * input and the bar, at the box's full width under a top rule (a panel the
	 * host opens from one of its controls); nothing is drawn without it.
	 */
	controlsRow?: { start?: ReactNode; end?: ReactNode; tray?: ReactNode };
	/** Turn controls: a Stop button and Esc while a turn runs, text handed back by Stop or Edit lands in the box, and the box keeps its text in `turn.draft` when it has one. */
	turn?: ChatTurnView;
	/** When true, Send is enabled with no text (e.g. files are attached) and sends ''. */
	allowEmpty?: boolean;
	/** `transcript` (with a `controlsRow`) draws the box as a card on the page, without the band behind it. */
	variant?: ChatVariant;
	/** Optional one-line hint under the row (e.g. what the agent takes). */
	hint?: ReactNode;
	/**
	 * When true, the input takes the focus once, as soon as it is enabled
	 * after mounting (a composer that mounts while connecting is disabled, and
	 * a disabled textarea cannot hold the focus). Later re-enables leave the
	 * focus where the user put it.
	 */
	autoFocus?: boolean;
}

/**
 * Renders the composer row.
 *
 * @param props - {@link ChatInputFieldProps}.
 * @returns The composer element.
 */
export const ChatInputField: React.FC<ChatInputFieldProps> = ({ onSend, disabled = false, placeholder = 'Ask anything…', leadingInputSlot, controlsRow, turn, allowEmpty = false, variant, hint, autoFocus = false }) => {
	const draft = turn?.draft;
	// Starts from the chat's held draft, so a composer drawn again keeps a half-typed message.
	const [value, setValue] = useState(() => draft?.get() ?? '');
	const [focused, setFocused] = useState(false);
	const textareaRef = useRef<HTMLTextAreaElement>(null);
	// Starts at the current hand-back, so a remount doesn't paste it again.
	const applied = useRef(turn?.returned?.id ?? null);
	const returned = turn?.returned;

	// The textarea sizes itself from its value, so handed-back text grows it like
	// typed text.
	useLayoutEffect(() => {
		const el = textareaRef.current;
		if (!el) return;
		el.style.height = 'auto';
		el.style.height = `${Math.min(el.scrollHeight, TEXTAREA_MAX_HEIGHT)}px`;
	}, [value]);

	useEffect(() => draft?.set(value), [draft, value]);

	useEffect(() => {
		if (!returned || returned.id === applied.current) return;
		applied.current = returned.id;
		setValue((v) => (v ? `${returned.text}\n\n${v}` : returned.text));
		textareaRef.current?.focus();
	}, [returned]);
	// Whether autoFocus has already placed the cursor (it does so once per mount).
	const autoFocusedRef = useRef(false);

	// Take the focus the first time the input is enabled, when asked to.
	useEffect(() => {
		if (!autoFocus || disabled || autoFocusedRef.current) return;
		autoFocusedRef.current = true;
		textareaRef.current?.focus();
	}, [autoFocus, disabled]);
	// Send needs text unless the host allows an empty send (attachments).
	const canSend = !disabled && (allowEmpty || value.trim().length > 0);

	const submit = () => {
		if (!canSend) return;
		onSend(value.trim());
		setValue('');
	};

	// The input's behaviour, the same in both layouts; only its style differs.
	const textareaProps = {
		value,
		disabled,
		placeholder: disabled ? 'Connecting…' : placeholder,
		onChange: (e: React.ChangeEvent<HTMLTextAreaElement>) => setValue(e.target.value),
		onFocus: () => setFocused(true),
		onBlur: () => setFocused(false),
		onKeyDown: (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
			// Enter sends; Shift+Enter inserts a newline. Guard against firing
			// mid-IME composition (CJK input methods).
			if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
				e.preventDefault();
				submit();
			}
			if (e.key === 'Escape' && turn?.phase === 'running' && !e.nativeEvent.isComposing) {
				e.preventDefault();
				turn.stop();
			}
		},
	};

	if (controlsRow) {
		const open = variant === 'transcript';
		// A press on the bar's empty space (not on a control) puts the cursor in the input.
		const focusInput = (e: React.MouseEvent<HTMLDivElement>) => {
			const target = e.target as Node;
			if (disabled || (target !== e.currentTarget && target.parentNode !== e.currentTarget)) return;
			e.preventDefault();
			// focus() alone can't pull the keyboard out of an iframe (an app preview beside the chat): release it first
			const held = textareaRef.current?.ownerDocument?.activeElement as (Element & { blur?: () => void }) | null | undefined;
			if (held?.tagName === 'IFRAME') held.blur?.();
			textareaRef.current?.focus();
		};
		// The input stays the box's only textarea, ahead of the controls: the
		// agent chat hands the focus to the last textarea in the conversation.
		return (
			<div style={open ? styles.containerOpen : styles.container}>
				<div style={{ ...styles.box(focused, disabled), ...(open ? styles.boxOpen : {}) }}>
					<textarea ref={textareaRef} rows={1} style={styles.boxText(disabled)} {...textareaProps} />
					{controlsRow.tray && <div style={styles.tray}>{controlsRow.tray}</div>}
					<div style={styles.bar} onMouseDown={focusInput}>
						<div style={styles.barStart}>
							{leadingInputSlot && <span style={styles.barLead}>{leadingInputSlot}</span>}
							{controlsRow.start && <span style={leadingInputSlot ? styles.barItem : styles.barLead}>{controlsRow.start}</span>}
						</div>
						<div style={styles.barEnd}>
							{controlsRow.end && <span style={styles.barLead}>{controlsRow.end}</span>}
							{turn && turn.phase !== 'idle' && (
								<span style={controlsRow.end ? styles.barItem : styles.barLead}>
									<Button variant="secondary" small disabled={turn.phase === 'stopping'} onClick={() => turn.stop()}>
										{turn.phase === 'stopping' ? 'Stopping…' : 'Stop'}
									</Button>
								</span>
							)}
							<span style={controlsRow.end || (turn && turn.phase !== 'idle') ? styles.barItem : styles.barLead}>
								<Button variant="primary" small disabled={!canSend} onClick={submit}>
									Send
								</Button>
							</span>
						</div>
					</div>
				</div>
				{hint && <div style={styles.hint}>{hint}</div>}
			</div>
		);
	}

	return (
		<div style={styles.container}>
			<div style={styles.inner}>
				{leadingInputSlot}
				<textarea ref={textareaRef} rows={1} style={styles.textarea(focused, disabled)} {...textareaProps} />
				{turn && turn.phase !== 'idle' && (
					<Button variant="secondary" disabled={turn.phase === 'stopping'} onClick={() => turn.stop()}>
						{turn.phase === 'stopping' ? 'Stopping…' : 'Stop'}
					</Button>
				)}
				<Button variant="primary" disabled={!canSend} onClick={submit}>
					Send
				</Button>
			</div>
			{hint && <div style={styles.hint}>{hint}</div>}
		</div>
	);
};
