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
 * With a `controlsRow` the composer has two rows at every width: the host's
 * controls above (one group at each edge of the container), the input and Send
 * below, centred, the input at most two thirds of the container's width. In a
 * narrow container the input takes the full width beside Send.
 */

import { CHAT_COLUMN_MAX_WIDTH, type ChatTurnView } from '../types';
import React, { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { commonStyles } from '../../../themes/styles';
import { Button } from '../../button/Button';

// =============================================================================
// STYLES
// =============================================================================

/** Below this width the two-thirds cap on the input does not apply (see textareaCapped). */
const NARROW_INPUT_FLOOR = 480;

const styles = {
	container: {
		flexShrink: 0,
		borderTop: '1px solid var(--rr-border)',
		padding: '12px 16px',
		backgroundColor: 'var(--rr-bg-paper)',
	} as CSSProperties,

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
		maxHeight: 120,
		overflowY: 'auto' as const,
		lineHeight: 1.5,
		borderColor: focused ? 'var(--rr-border-focus)' : disabled ? 'var(--rr-border)' : 'var(--rr-border-input)',
		opacity: disabled ? 0.6 : 1,
		transition: 'border-color 0.15s',
	}),

	// The host's controls, in a row of their own above the input: one group at
	// each edge of the container, whatever the chat column's width.
	controls: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'space-between',
		flexWrap: 'wrap',
		gap: 8,
		marginBottom: 8,
	} as CSSProperties,

	controlsGroup: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		minWidth: 0,
	} as CSSProperties,

	// The input row under a controls row: centred in the container, not held to
	// the chat column, because the input's own cap below is what bounds it.
	innerWide: {
		display: 'flex',
		alignItems: 'flex-end',
		justifyContent: 'center',
		gap: 10,
	} as CSSProperties,

	// The input under a controls row: at most two thirds of the container. The
	// floor makes that cap moot in a narrow container, where the input takes
	// all the width Send leaves.
	textareaCapped: {
		flex: 1,
		minWidth: 0,
		maxWidth: `max(66.667%, ${NARROW_INPUT_FLOOR}px)`,
	} as CSSProperties,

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
	 * The host's controls in a row of their own above the input row: `start` at
	 * the container's left edge, `end` at its right. With it the input row is
	 * centred and the input is at most two thirds of the container's width.
	 */
	controlsRow?: { start?: ReactNode; end?: ReactNode };
	/** Turn controls: a Stop button and Esc while a turn runs, text handed back by Stop or Edit lands in the box, and the box keeps its text in `turn.draft` when it has one. */
	turn?: ChatTurnView;
	/** When true, Send is enabled with no text (e.g. files are attached) and sends ''. */
	allowEmpty?: boolean;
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
export const ChatInputField: React.FC<ChatInputFieldProps> = ({ onSend, disabled = false, placeholder = 'Ask anything…', leadingInputSlot, controlsRow, turn, allowEmpty = false, hint, autoFocus = false }) => {
	const draft = turn?.draft;
	// Starts from the chat's held draft, so a composer drawn again keeps a half-typed message.
	const [value, setValue] = useState(() => draft?.get() ?? '');
	const [focused, setFocused] = useState(false);
	const textareaRef = useRef<HTMLTextAreaElement>(null);
	// Starts at the current hand-back, so a remount doesn't paste it again.
	const applied = useRef(turn?.returned?.id ?? null);
	const returned = turn?.returned;

	// The textarea sizes itself from its value, so handed-back text grows it like typed text.
	useLayoutEffect(() => {
		const el = textareaRef.current;
		if (!el) return;
		el.style.height = 'auto';
		el.style.height = `${Math.min(el.scrollHeight, 120)}px`;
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

	return (
		<div style={styles.container}>
			{controlsRow && (
				<div style={styles.controls}>
					<div style={styles.controlsGroup}>{controlsRow.start}</div>
					<div style={styles.controlsGroup}>{controlsRow.end}</div>
				</div>
			)}
			<div style={controlsRow ? styles.innerWide : styles.inner}>
				{leadingInputSlot}
				<textarea
					ref={textareaRef}
					rows={1}
					style={controlsRow ? { ...styles.textarea(focused, disabled), ...styles.textareaCapped } : styles.textarea(focused, disabled)}
					value={value}
					disabled={disabled}
					placeholder={disabled ? 'Connecting…' : placeholder}
					onChange={(e) => setValue(e.target.value)}
					onFocus={() => setFocused(true)}
					onBlur={() => setFocused(false)}
					onKeyDown={(e) => {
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
					}}
				/>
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
