// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ChatInputField — the pinned composer row: an optional leading slot (reserved
 * for future attachments), an auto-growing textarea, and the stock primary Send
 * Button. Enter sends; Shift+Enter inserts a newline. The whole row is disabled
 * (input + Send) when `disabled` is true — callers pass the global connection
 * state; this component never imports shell.
 *
 * The textarea (rather than the stock single-line InputField) is required so
 * Shift+Enter can insert a newline; it is styled from the same
 * `commonStyles.inputField` base the InputField wraps.
 */

import { CHAT_COLUMN_MAX_WIDTH } from '../types';
import React, { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { commonStyles } from '../../../themes/styles';
import { Button } from '../../button/Button';

// =============================================================================
// STYLES
// =============================================================================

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
export const ChatInputField: React.FC<ChatInputFieldProps> = ({ onSend, disabled = false, placeholder = 'Ask anything…', leadingInputSlot, allowEmpty = false, hint, autoFocus = false }) => {
	const [value, setValue] = useState('');
	const [focused, setFocused] = useState(false);
	const textareaRef = useRef<HTMLTextAreaElement>(null);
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

	// Send the trimmed value, then snap the auto-grown textarea back to one row.
	const submit = () => {
		if (!canSend) return;
		onSend(value.trim());
		setValue('');
		if (textareaRef.current) textareaRef.current.style.height = 'auto';
	};

	return (
		<div style={styles.container}>
			<div style={styles.inner}>
				{leadingInputSlot}
				<textarea
					ref={textareaRef}
					rows={1}
					style={styles.textarea(focused, disabled)}
					value={value}
					disabled={disabled}
					placeholder={disabled ? 'Connecting…' : placeholder}
					onChange={(e) => {
						setValue(e.target.value);
						e.target.style.height = 'auto';
						e.target.style.height = `${Math.min(e.target.scrollHeight, 120)}px`;
					}}
					onFocus={() => setFocused(true)}
					onBlur={() => setFocused(false)}
					onKeyDown={(e) => {
						// Enter sends; Shift+Enter inserts a newline. Guard against firing
						// mid-IME composition (CJK input methods).
						if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
							e.preventDefault();
							submit();
						}
					}}
				/>
				<Button variant="primary" disabled={!canSend} onClick={submit}>
					Send
				</Button>
			</div>
			{hint && <div style={styles.hint}>{hint}</div>}
		</div>
	);
};
