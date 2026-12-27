// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * InputField — the platform's stock single-line text input.
 *
 * A thin wrapper over `commonStyles.inputField` that applies the style-guide
 * sizing (34px tall, 7px radius, 0 12px padding) and forwards every standard
 * `<input>` prop (value, onChange, placeholder, disabled, type, ...). `invalid`
 * draws the border in the error colour and sets `aria-invalid`.
 *
 * Inline styles cannot reach `::placeholder`, `:focus` or a media query, so
 * the component injects one scoped sheet once: the placeholder uses
 * `--rr-text-disabled`; a keyboard user sees a focus ring in
 * `--rr-border-focus` (only while `data-rr-kbd` is set, see util/keyboardMode);
 * and on a narrow screen (600px and under, the shell's phone width) the text
 * is 16px, because iOS Safari zooms the page into a field whose text is
 * smaller. SelectMenu's trigger takes the same ring through
 * {@link FIELD_RING_CLASS}.
 */

import React, { CSSProperties, InputHTMLAttributes, useEffect } from 'react';
import { commonStyles } from '../../themes/styles';
import { installKeyboardMode } from '../../util/keyboardMode';

// =============================================================================
// TYPES
// =============================================================================

/** Props for the {@link InputField} component — all standard `<input>` props, and `invalid`. */
export type IInputFieldProps = InputHTMLAttributes<HTMLInputElement> & {
	/** Draws the border in the error colour and sets `aria-invalid`. Defaults to false. */
	invalid?: boolean;
};

// =============================================================================
// CONSTANTS
// =============================================================================

/** Class applied to every InputField so the injected rules match. */
const INPUT_CLASS = 'rr-input-field';
/**
 * Class of a field-shaped control that is not an InputField (SelectMenu's
 * trigger) and takes the same keyboard focus ring.
 */
export const FIELD_RING_CLASS = 'rr-field-ring';
/** Id of the injected <style> element (guarantees a single insertion). */
const PLACEHOLDER_STYLE_ID = 'rr-input-field-placeholder-style';

/**
 * The injected rules. `!important` is how a sheet beats the inline
 * `outline: none` and `fontSize` of `commonStyles.inputField`.
 */
const FIELD_RULES = [
	`.${INPUT_CLASS}::placeholder { color: var(--rr-text-disabled); }`,
	`[data-rr-kbd] .${INPUT_CLASS}:focus,[data-rr-kbd] .${FIELD_RING_CLASS}:focus{outline:2px solid var(--rr-border-focus)!important;outline-offset:2px}`,
	`@media (max-width:600px){.${INPUT_CLASS}{font-size:16px!important}}`,
];

/**
 * Injects the field rules exactly once.
 *
 * Inline styles have no `::placeholder`, `:focus` or media query, so the rules
 * live in a single document-level sheet scoped to the {@link INPUT_CLASS} and
 * {@link FIELD_RING_CLASS} classes. Guarded against non-DOM environments and
 * repeated insertion.
 */
function ensurePlaceholderStyle(): void {
	// Skip when there is no document (non-browser environments).
	if (typeof document === 'undefined') return;
	// Already injected — nothing to do.
	if (document.getElementById(PLACEHOLDER_STYLE_ID)) return;
	// Insert the scoped rules into <head>.
	const el = document.createElement('style');
	el.id = PLACEHOLDER_STYLE_ID;
	el.textContent = FIELD_RULES.join('\n');
	document.head.appendChild(el);
}

// Inject once at module load (safe no-op outside the DOM) so even the very
// first paint of the first InputField has the placeholder colour — a mount
// effect would run one frame too late and flash the browser default.
ensurePlaceholderStyle();

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	input: {
		...commonStyles.inputField,
		height: 34,
		padding: '0 12px',
		borderRadius: 7,
		background: 'var(--rr-bg-default)',
	} as CSSProperties,

	// The field drawn as wrong.
	invalid: {
		borderColor: 'var(--rr-color-error)',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders a themed single-line text input.
 *
 * @param props - {@link IInputFieldProps}; `className` and `style` are merged
 *   with the component's own class and base style, `invalid` draws the error
 *   border, all other props pass through.
 * @returns The input element.
 */
export function InputField({ className, style, invalid = false, ...rest }: IInputFieldProps): React.ReactElement {
	// The focus ring shows only while the keyboard is in use; start telling the two apart
	useEffect(() => installKeyboardMode(), []);
	// Merge our scoped class with any caller-supplied class.
	const mergedClassName = className ? `${INPUT_CLASS} ${className}` : INPUT_CLASS;

	return <input {...rest} className={mergedClassName} style={{ ...styles.input, ...(invalid ? styles.invalid : null), ...style }} aria-invalid={invalid || rest['aria-invalid']} />;
}
