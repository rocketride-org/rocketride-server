// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Chip + ChipAdd — the platform's stock tag pills.
 *
 * `Chip` is a removable tag: an info-tinted pill with an optional remove glyph,
 * and with `onClick` a button (a chip that leads somewhere).
 * `ChipAdd` is the paired "add" affordance: a neutral outlined pill prefixed with
 * a plus. Used for permissions, labels, and similar small tag collections.
 */

import React, { CSSProperties } from 'react';

// =============================================================================
// TYPES
// =============================================================================

/** Props for the {@link Chip} component. */
export interface IChipProps {
	/** Tag label. */
	label: string;
	/** When provided, renders a remove glyph that calls this on activation. */
	onRemove?: () => void;
	/**
	 * When provided, the chip is a button (a stop for Tab; Enter or Space does
	 * what a click does). With `onRemove` as well, the label is the button and
	 * the remove glyph stays a button of its own beside it.
	 */
	onClick?: () => void;
}

/** Props for the {@link ChipAdd} component. */
export interface IChipAddProps {
	/** Add-affordance label (rendered after the plus glyph). */
	label: string;
	/** Fired when the add affordance is activated. */
	onClick: () => void;
}

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// Base pill shared by Chip and ChipAdd.
	chip: {
		display: 'inline-flex',
		alignItems: 'center',
		gap: 7,
		padding: '5px 11px',
		borderRadius: 14,
		fontSize: 12,
		fontWeight: 600,
		background: 'color-mix(in srgb, var(--rr-color-info) 8%, transparent)',
		color: 'var(--rr-color-info)',
	} as CSSProperties,

	// Removable-tag glyph.
	remove: {
		opacity: 0.65,
		cursor: 'pointer',
	} as CSSProperties,

	// A chip, or its label, that does something when clicked.
	clickable: {
		cursor: 'pointer',
	} as CSSProperties,

	// Neutral outlined treatment for the add affordance.
	add: {
		background: 'transparent',
		border: '1px solid var(--rr-border)',
		color: 'var(--rr-text-primary)',
		cursor: 'pointer',
	} as CSSProperties,
};

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The props that make an element a button: a Tab stop that a click, Enter or
 * Space runs.
 *
 * @param run - What it does.
 * @returns The props.
 */
function asButton(run: () => void): React.HTMLAttributes<HTMLSpanElement> {
	return {
		role: 'button',
		tabIndex: 0,
		onClick: run,
		onKeyDown: (e) => {
			if (e.key === 'Enter' || e.key === ' ') {
				e.preventDefault();
				run();
			}
		},
	};
}

// =============================================================================
// COMPONENTS
// =============================================================================

/**
 * Renders a removable tag pill.
 *
 * @param props - {@link IChipProps}.
 * @returns The chip element.
 */
export function Chip({ label, onRemove, onClick }: IChipProps): React.ReactElement {
	// A chip that clicks is the button itself; one that also removes keeps the two buttons side by side
	const whole = onClick && !onRemove;
	return (
		<span style={whole ? { ...styles.chip, ...styles.clickable } : styles.chip} {...(whole ? asButton(onClick) : null)}>
			{onClick && onRemove ? (
				<span style={styles.clickable} {...asButton(onClick)}>
					{label}
				</span>
			) : (
				label
			)}
			{/* Optional remove glyph (multiplication sign). */}
			{onRemove && (
				<span
					role="button"
					aria-label="Remove"
					tabIndex={0}
					style={styles.remove}
					onClick={onRemove}
					onKeyDown={(e) => {
						if (e.key === 'Enter' || e.key === ' ') {
							e.preventDefault();
							onRemove();
						}
					}}
				>
					{'×'}
				</span>
			)}
		</span>
	);
}

/**
 * Renders the "add" tag affordance.
 *
 * @param props - {@link IChipAddProps}.
 * @returns The add-chip element.
 */
export function ChipAdd({ label, onClick }: IChipAddProps): React.ReactElement {
	return (
		<span
			role="button"
			tabIndex={0}
			style={{ ...styles.chip, ...styles.add }}
			onClick={onClick}
			onKeyDown={(e) => {
				if (e.key === 'Enter' || e.key === ' ') {
					e.preventDefault();
					onClick();
				}
			}}
		>
			{'+ '}
			{label}
		</span>
	);
}
