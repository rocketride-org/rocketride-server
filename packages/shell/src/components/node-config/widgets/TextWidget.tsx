// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * TextWidget — string / number / integer leaves. One input: the default shows
 * as the placeholder while nothing is stored (the ghost), typing stores the
 * value, clearing the field deletes the key. `format: textarea` renders a
 * textarea; `secret` leaves mask a stored value until the user chooses to
 * replace it.
 *
 * A secret is masked while it is typed, too: a single-line one is a password
 * input; a multi-line one (`format: textarea` with `secret`, such as a PEM
 * key) is a textarea whose text is drawn as discs, with spellcheck,
 * autocomplete, autocorrect and autocapitalize off, and a Show / Hide toggle
 * so a pasted value can be checked before it is saved.
 *
 * A number keeps the text it is typed in (`0.0` on the way to `0.05`): the
 * input is given the stored number, not its text, and only a different number
 * redraws it.
 */

import { CSSProperties, ReactElement, useCallback, useState } from 'react';
import { Button } from '../../button/Button';
import { InputField } from '../../input-field/InputField';
import { commonStyles } from '../../../themes/styles';

import { fieldStyles } from './PropertyField';

// =============================================================================
// Constants
// =============================================================================

/** Trailing characters left visible when a stored secret is masked. */
const SECRET_VISIBLE_TAIL = 4;

// =============================================================================
// Styles
// =============================================================================

const styles = {
	textarea: {
		...commonStyles.inputField,
		minHeight: 90,
		resize: 'vertical',
	} as CSSProperties,

	// A multi-line secret's typed text, drawn as discs. Where
	// -webkit-text-security is unsupported the text shows; spellcheck and
	// autocomplete stay off regardless (csstype does not list the property).
	textMasked: {
		WebkitTextSecurity: 'disc',
	} as CSSProperties,

	// The row under a multi-line secret that holds its Show / Hide toggle.
	secretActions: {
		display: 'flex',
		justifyContent: 'flex-end',
		marginTop: 4,
	} as CSSProperties,

	// Masked stored-secret display.
	masked: {
		...commonStyles.inputField,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'space-between',
		gap: 8,
		fontFamily: 'var(--rr-font-family-mono, monospace)',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

// =============================================================================
// Helpers
// =============================================================================

/**
 * Masks a secret, keeping its last few characters so the user can tell which
 * key is stored.
 *
 * @param value - The stored secret.
 * @returns The masked text.
 */
export function maskSecret(value: string): string {
	if (value.length <= SECRET_VISIBLE_TAIL) return '•'.repeat(value.length);
	return '•'.repeat(value.length - SECRET_VISIBLE_TAIL) + value.slice(-SECRET_VISIBLE_TAIL);
}

/**
 * Parses an input string into the leaf's numeric type.
 *
 * @param text - The raw input text.
 * @param integer - Whether the leaf is an integer.
 * @returns The number, or the raw text when it does not parse (so the
 *   validator reports the type error instead of silently dropping input).
 */
function parseNumber(text: string): unknown {
	const trimmed = text.trim();
	if (trimmed === '') return undefined;
	const numeric = Number(trimmed);
	// Mid-edit text ("-", "1e") stays as typed so the validator flags it
	// instead of the input silently dropping it; a completed number wins
	return Number.isNaN(numeric) ? trimmed : numeric;
}

// =============================================================================
// Props
// =============================================================================

/** Props for {@link TextWidget}. */
export interface ITextWidgetProps {
	/** The control's element id. */
	id: string;
	/** `string`, `number` or `integer`. */
	type: 'string' | 'number' | 'integer';
	/** The stored value (undefined = ghost default). */
	stored: unknown;
	/** The node's default (shown as the ghost). */
	defaultValue: unknown;
	/** Stores a value; undefined deletes the key. */
	onChange: (value: unknown) => void;
	/** Multi-line input. */
	multiline?: boolean;
	/** Masks the stored value until replaced. */
	secret?: boolean;
	/** The value lives in the engine's encrypted section (no plaintext here). */
	storedSecurely?: boolean;
	/** Placeholder override (falls back to the default). */
	placeholder?: string;
	/** Minimum / maximum for numeric inputs. */
	minimum?: number;
	maximum?: number;
	/** Disabled (saving, locked canvas, `readonly` flag). */
	disabled?: boolean;
	/** Invalid state (error border). */
	invalid?: boolean;
	/** Focus on mount. */
	autoFocus?: boolean;
	/** Ids of the message / help elements the control is described by. */
	describedBy?: string;
	/** Required state, announced on the control. */
	required?: boolean;
	/** Accessible name when no visible label targets the control (array items). */
	label?: string;
	/**
	 * Removes a value saved securely (an optional secret a connection holds):
	 * shown as Remove beside Replace while the value is masked. Absent, there
	 * is no Remove.
	 */
	onRemove?: () => void;
}

// =============================================================================
// Component
// =============================================================================

/**
 * Renders a text / number input for one leaf.
 *
 * @param props - {@link ITextWidgetProps}.
 * @returns The control.
 */
export default function TextWidget({ id, type, stored, defaultValue, onChange, multiline, secret, storedSecurely, placeholder, minimum, maximum, disabled, invalid, autoFocus, describedBy, required, label, onRemove }: ITextWidgetProps): ReactElement {
	// A SAVED secret stays masked until the user chooses to replace it, so an
	// existing key is never edited by accident. A value the user is typing in
	// this session is an edit, not a saved secret: it stays editable.
	const [editing, setEditing] = useState(false);
	const hasStoredSecret = Boolean(secret) && (storedSecurely || (typeof stored === 'string' && stored.length > 0));
	const masked = hasStoredSecret && !editing;
	// A multi-line secret being typed is masked until the person shows it
	const [revealed, setRevealed] = useState(false);

	const text = stored === undefined || stored === null ? '' : String(stored);
	const ghostText = defaultValue === undefined || defaultValue === null ? '' : String(defaultValue);

	const commit = useCallback(
		(raw: string) => {
			setEditing(true);
			if (type === 'string') onChange(raw === '' ? undefined : raw);
			else onChange(parseNumber(raw));
		},
		[type, onChange]
	);

	// --- Masked stored secret ------------------------------------------------
	if (masked) {
		// The masked value and its Replace action are one group, described by the
		// field's message and help (the shell Button carries no aria-describedby)
		return (
			<div style={styles.masked} role="group" aria-labelledby={`${id}-label`} aria-label={label} aria-describedby={describedBy}>
				<span style={commonStyles.textEllipsis}>{storedSecurely ? 'Saved securely' : maskSecret(text)}</span>
				{!disabled && (
					<Button variant="ghost" small onClick={() => { setEditing(true); onChange(undefined); }} title="Enter a new value">
						Replace
					</Button>
				)}
				{!disabled && onRemove && storedSecurely && (
					<Button variant="ghost" small onClick={onRemove} title="Remove the saved value when the form is saved">
						Remove
					</Button>
				)}
			</div>
		);
	}

	// React compares a number input's text with a NUMBER value as numbers, and
	// leaves the text alone while they are equal. Given the number's text it
	// compares as text, and redraws "0.0" as "0" in the middle of "0.05"
	const value = type !== 'string' && typeof stored === 'number' ? stored : text;

	const style: CSSProperties = { ...fieldStyles.input, ...(invalid ? fieldStyles.inputError : {}) };
	const shared = {
		id,
		value,
		placeholder: placeholder ?? ghostText,
		disabled,
		autoFocus,
		'aria-invalid': invalid || undefined,
		'aria-describedby': describedBy,
		'aria-required': required || undefined,
		'aria-label': label,
	};

	// --- Textarea ------------------------------------------------------------
	if (multiline) {
		// Step 1: a secret's text is masked while typed, unless the person shows
		// it; a disabled field is masked whatever was shown, since it offers no Hide
		const maskTyped = Boolean(secret) && (!revealed || Boolean(disabled));

		// Step 2: a secret opts out of spellcheck, autocomplete, autocorrect and
		// autocapitalize. "off", not the password input's "new-password": that
		// token's control group is Password, which a textarea may not carry
		const secretOptOuts = secret ? { spellCheck: false, autoComplete: 'off', autoCorrect: 'off', autoCapitalize: 'off' } : {};

		// Step 3: the textarea (the shell has no multi-line input), and a
		// secret's Show / Hide toggle under it while it can be edited
		return (
			<div>
				<textarea
					{...shared}
					{...secretOptOuts}
					style={{ ...styles.textarea, ...(maskTyped ? styles.textMasked : {}), ...(invalid ? fieldStyles.inputError : {}) }}
					onChange={(event) => commit(event.target.value)}
				/>
				{secret && !disabled && (
					<div style={styles.secretActions}>
						<Button variant="ghost" small onClick={() => setRevealed(!revealed)} title={revealed ? 'Mask the value' : 'Show the value to check it'}>
							{revealed ? 'Hide' : 'Show'}
						</Button>
					</div>
				)}
			</div>
		);
	}

	// --- Single line ---------------------------------------------------------
	return (
		<div>
			<InputField
				{...shared}
				type={type === 'string' ? (secret ? 'password' : 'text') : 'number'}
				step={type === 'integer' ? 1 : 'any'}
				min={minimum}
				max={maximum}
				style={style}
				autoComplete={secret ? 'new-password' : undefined}
				onChange={(event) => commit(event.target.value)}
			/>
		</div>
	);
}
