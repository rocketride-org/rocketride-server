// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Disclosure — one line that opens and closes what is under it.
 *
 * The line is a button: a chevron that points right while closed and down
 * while open, then the summary. The whole line is the click target, and the
 * button says whether it is open (`aria-expanded`) and what it controls
 * (`aria-controls`). What is under it is drawn only while it is open. The
 * caller holds whether it is open, so a group can start open.
 */

import React, { CSSProperties, ReactNode } from 'react';

import { BxChevronRight } from '../BoxIcon';

// =============================================================================
// TYPES
// =============================================================================

/** Props for the {@link Disclosure} component. */
export interface IDisclosureProps {
	/** The line's words: what is under it, in a few words. */
	summary: string;
	/** Whether what is under it is shown. */
	open: boolean;
	/** Called with the state asked for when the line is clicked. */
	onToggle: (open: boolean) => void;
	/** What the line opens; drawn only while open. */
	children?: ReactNode;
	/** The element id; what is under it is `<id>-body`. */
	id?: string;
	/** Disables the line: dimmed, and it cannot be clicked. */
	disabled?: boolean;
	/** Layout for the whole control (an indent); never a restyle of the line. */
	style?: CSSProperties;
}

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The line: the chevron, then the summary.
	line: {
		display: 'flex',
		alignItems: 'center',
		gap: 4,
		width: '100%',
		padding: '4px 0',
		border: 'none',
		background: 'none',
		font: 'inherit',
		fontSize: 13,
		color: 'var(--rr-text-primary)',
		textAlign: 'left',
		cursor: 'pointer',
	} as CSSProperties,

	// The line while disabled.
	disabled: {
		opacity: 0.6,
		cursor: 'default',
	} as CSSProperties,

	// The chevron, turned down while open.
	chevron: (open: boolean): CSSProperties => ({
		flex: 'none',
		color: 'var(--rr-text-secondary)',
		transform: open ? 'rotate(90deg)' : 'none',
		transition: 'transform 0.15s ease',
	}),

	// What is under the line, set in past the chevron.
	body: {
		paddingLeft: 20,
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders a line that opens and closes what is under it.
 *
 * @param props - {@link IDisclosureProps}.
 * @returns The control.
 */
export function Disclosure({ summary, open, onToggle, children, id, disabled, style }: IDisclosureProps): React.ReactElement {
	const bodyId = id ? `${id}-body` : undefined;
	return (
		<div id={id} style={style}>
			<button type="button" style={{ ...styles.line, ...(disabled ? styles.disabled : null) }} disabled={disabled} aria-expanded={open} aria-controls={bodyId} onClick={() => onToggle(!open)}>
				<BxChevronRight size={16} style={styles.chevron(open)} />
				<span>{summary}</span>
			</button>
			{open && (
				<div id={bodyId} style={styles.body}>
					{children}
				</div>
			)}
		</div>
	);
}
