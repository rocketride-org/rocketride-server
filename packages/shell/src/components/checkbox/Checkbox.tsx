// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Checkbox — the platform's stock checkbox with its words beside it.
 *
 * One row: the box, then the label. The whole row is the click target (a
 * `<label>` around the native input, so the keyboard, focus ring and screen
 * readers behave as a native checkbox). Disabled, the row dims and the
 * pointer is the default one. The box takes the theme's accent colour.
 */

import React, { CSSProperties } from 'react';

// =============================================================================
// TYPES
// =============================================================================

/** Props for the {@link Checkbox} component. */
export interface ICheckboxProps {
	/** Whether the box is ticked. */
	checked: boolean;
	/** Called with the new state when the person ticks or unticks it. */
	onChange: (checked: boolean) => void;
	/** The words beside the box. Without them, name the box with `aria-label`. */
	label?: string;
	/** Disables the box: dimmed, and it cannot be changed. */
	disabled?: boolean;
	/** The input's element id. */
	id?: string;
	/** The box's accessible name when no visible label names it. */
	'aria-label'?: string;
	/** Ids of the elements that describe the box. */
	'aria-describedby'?: string;
	/** Announces the box as required. */
	'aria-required'?: boolean;
	/** Announces the box as invalid. */
	'aria-invalid'?: boolean;
	/** Layout for the row (an indent, a dimmed ghost value); never a restyle of the box. */
	style?: CSSProperties;
}

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The row: the box, then its words.
	row: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		fontSize: 13,
		color: 'var(--rr-text-primary)',
		cursor: 'pointer',
	} as CSSProperties,

	// The row while disabled.
	disabled: {
		opacity: 0.6,
		cursor: 'default',
	} as CSSProperties,

	// The native box, in the theme's accent colour.
	box: {
		width: 16,
		height: 16,
		margin: 0,
		flex: 'none',
		accentColor: 'var(--rr-accent)',
		cursor: 'inherit',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders a checkbox and its words.
 *
 * @param props - {@link ICheckboxProps}.
 * @returns The row.
 */
export function Checkbox({ checked, onChange, label, disabled, id, style, ...aria }: ICheckboxProps): React.ReactElement {
	return (
		<label style={{ ...styles.row, ...(disabled ? styles.disabled : null), ...style }}>
			<input id={id} type="checkbox" style={styles.box} checked={checked} disabled={disabled} aria-label={aria['aria-label']} aria-describedby={aria['aria-describedby']} aria-required={aria['aria-required'] || undefined} aria-invalid={aria['aria-invalid'] || undefined} onChange={(event) => onChange(event.target.checked)} />
			{label !== undefined && <span>{label}</span>}
		</label>
	);
}
