// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// BELL PANEL - "Notifications": the two sections, or all caught up
// =============================================================================

import React from 'react';
import type { CSSProperties } from 'react';
import type { InboxLine } from 'rocketride';

import { lineText, metaLine, sections } from './inboxModel';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** The panel's inside. */
	panel: {
		display: 'flex',
		flexDirection: 'column',
		padding: '12px 8px 8px',
		color: 'var(--rr-text-primary)',
		fontFamily: 'var(--rr-font-family)',
		outline: 'none',
	} as CSSProperties,

	/** "Notifications". */
	header: {
		margin: '0 8px 8px',
		fontSize: 14,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	/** A section's heading. */
	heading: {
		margin: '8px 8px 4px',
		fontSize: 11,
		fontWeight: 600,
		textTransform: 'uppercase',
		letterSpacing: '0.04em',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** One line: the whole row is the button. */
	row: {
		display: 'block',
		width: '100%',
		padding: '8px',
		border: 'none',
		borderRadius: 6,
		background: 'transparent',
		textAlign: 'left',
		cursor: 'pointer',
		font: 'inherit',
		color: 'inherit',
	} as CSSProperties,

	/** A line's sentence. */
	text: {
		display: 'block',
		fontSize: 13,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	/** The sentence under it. */
	sub: {
		display: 'block',
		marginTop: 2,
		fontSize: 13,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	/** Where it comes from, and the day. */
	meta: {
		display: 'block',
		marginTop: 4,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** "You're all caught up". */
	emptyTitle: {
		margin: '16px 8px 4px',
		fontSize: 13,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
		textAlign: 'center',
	} as CSSProperties,

	/** The line under it. */
	emptySub: {
		margin: '0 8px 16px',
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
		textAlign: 'center',
	} as CSSProperties,
};

/** Hover: the list's own hover colour, set on the row itself. */
function hoverOn(e: React.MouseEvent<HTMLButtonElement>): void {
	e.currentTarget.style.background = 'var(--rr-bg-list-hover)';
}

/** Hover ends. */
function hoverOff(e: React.MouseEvent<HTMLButtonElement>): void {
	e.currentTarget.style.background = 'transparent';
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link BellPanel}. */
export interface BellPanelProps {
	/** The lines to show. */
	lines: InboxLine[];
	/** A row was clicked. */
	onLine(l: InboxLine): void;
}

/**
 * The bell's panel: "Waiting on you" and "Earlier", each only when it has
 * lines, or "You're all caught up".
 *
 * @param props - The lines and the row click.
 * @returns The panel.
 */
export function BellPanel({ lines, onLine }: BellPanelProps): React.ReactElement {
	const { waiting, earlier } = sections(lines);

	const row = (l: InboxLine) => {
		const { text, sub } = lineText(l);
		return (
			<button key={l.key} type="button" style={styles.row} onClick={() => onLine(l)} onMouseEnter={hoverOn} onMouseLeave={hoverOff}>
				<span style={styles.text}>{text}</span>
				{sub && <span style={styles.sub}>{sub}</span>}
				<span style={styles.meta}>{metaLine(l)}</span>
			</button>
		);
	};

	return (
		<div role="dialog" aria-label="Notifications" tabIndex={-1} style={styles.panel}>
			<div style={styles.header}>Notifications</div>
			{lines.length === 0 ? (
				<>
					<div style={styles.emptyTitle}>You&apos;re all caught up</div>
					<div style={styles.emptySub}>New notifications show up here.</div>
				</>
			) : (
				<>
					{waiting.length > 0 && (
						<section aria-label="Waiting on you">
							<div style={styles.heading}>Waiting on you</div>
							{waiting.map(row)}
						</section>
					)}
					{earlier.length > 0 && (
						<section aria-label="Earlier">
							<div style={styles.heading}>Earlier</div>
							{earlier.map(row)}
						</section>
					)}
				</>
			)}
		</div>
	);
}
