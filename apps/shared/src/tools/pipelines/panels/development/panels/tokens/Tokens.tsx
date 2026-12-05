// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * Tokens — Displays aggregated token consumption across all pipeline sources.
 *
 * Shows a total summary and per-source breakdown with progress bars.
 * When no data is available, shows an empty state prompt.
 *
 * The cards and bars show EVERYTHING the total holds (CPU usage, CPU
 * memory, GPU inference, GPU memory, and under "Other" each custom counter
 * a node reported that holds tokens), so the pane adds up to its total.
 *
 * Plain React + inline styles using --rr-* theme tokens. No MUI.
 */

import React from 'react';
import type { CSSProperties } from 'react';
import { commonStyles } from 'shell';
import { EmptyState } from 'shell';

import { customRows, resourceRows } from './tokenRows';
import type { TokenData } from './tokenRows';

// =============================================================================
// STYLES
// =============================================================================

const styles: Record<string, CSSProperties> = {
	summary: {
		display: 'grid',
		gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))',
		gap: 12,
		marginBottom: 24,
	},
	card: {
		padding: '12px 16px',
		borderRadius: 6,
		border: '1px solid var(--rr-border)',
		backgroundColor: 'var(--rr-bg-widget)',
	},
	cardLabel: {
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
		marginBottom: 4,
	},
	cardValue: {
		fontSize: 20,
		fontWeight: 600,
		color: 'var(--rr-brand)',
		...commonStyles.fontMono,
	},
	sourceSection: {
		marginBottom: 20,
	},
	sourceName: {
		fontSize: 'var(--rr-font-size-widget)',
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
		marginBottom: 8,
	},
	bars: {
		display: 'flex',
		flexDirection: 'column',
		gap: '6px',
	},
	groupLabel: {
		marginTop: 10,
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
	},
	barRow: {
		display: 'flex',
		alignItems: 'center',
		gap: '8px',
	},
	barLabel: {
		flex: '0 0 130px',
		fontSize: '12px',
		color: 'var(--rr-text-secondary)',
		...commonStyles.textEllipsis,
	},
	barContainer: {
		flex: 1,
		height: '6px',
		borderRadius: '3px',
		backgroundColor: 'var(--rr-bg-default)',
		overflow: 'hidden',
	},
	barFill: {
		height: '100%',
		borderRadius: '3px',
		backgroundColor: 'var(--rr-brand)',
		transition: 'width 0.3s ease',
	},
	barValue: {
		flex: '0 0 50px',
		textAlign: 'right',
		fontSize: '12px',
		...commonStyles.fontMono,
		color: 'var(--rr-text-primary)',
	},
};

// =============================================================================
// TYPES
// =============================================================================

export type { TokenData } from './tokenRows';

// =============================================================================
// HELPERS
// =============================================================================

function fmt(v: number | undefined): string {
	return v !== undefined ? v.toFixed(1) : '—';
}

// =============================================================================
// COMPONENT
// =============================================================================

function TokenBar({ label, value, max }: { label: string; value: number | undefined; max: number }) {
	if (value === undefined) return null;
	// Clamped to 0..100: a negative figure (a credit a node reported) draws an empty bar, never one that runs backwards
	const pct = max > 0 ? Math.max(0, Math.min((value / max) * 100, 100)) : 0;
	return (
		<div style={styles.barRow}>
			<div style={styles.barLabel}>{label}</div>
			<div style={styles.barContainer}>
				<div style={{ ...styles.barFill, width: `${pct}%` }} />
			</div>
			<div style={styles.barValue}>{fmt(value)}</div>
		</div>
	);
}

// =============================================================================
// SINGLE-SOURCE CONTENT
// =============================================================================

export interface SourceTokensContentProps {
	tokens: TokenData | undefined;
}

/**
 * SourceTokensContent — Renders token cards + bars for a single source.
 * Used by SourceTokensPane in ProjectView (mirrors SourceStatusPane pattern).
 */
export const SourceTokensContent: React.FC<SourceTokensContentProps> = ({ tokens }) => {
	if (!tokens) {
		return <EmptyState title="No token data" description="Token consumption appears here while the pipeline runs or when replaying a recorded run." />;
	}

	const maxTotal = tokens.total || 1;
	// Everything the total holds is shown, so the pane adds up (tokenRows)
	const resources = resourceRows(tokens);
	const others = customRows(tokens);

	return (
		<>
			{/* Raw tiles and bars: the shell has no stat tile and no meter control */}
			<div style={styles.summary}>
				<div style={styles.card}>
					<div style={styles.cardLabel}>Total Tokens</div>
					<div style={styles.cardValue}>{fmt(tokens.total)}</div>
				</div>
				{resources.map((row) => (
					<div key={row.id} style={styles.card}>
						<div style={styles.cardLabel}>{row.label}</div>
						<div style={styles.cardValue}>{fmt(row.value)}</div>
					</div>
				))}
			</div>
			<div style={styles.bars}>
				{resources.map((row) => (
					<TokenBar key={row.id} label={row.label} value={row.value} max={maxTotal} />
				))}
				{others.length > 0 && <div style={styles.groupLabel}>Other</div>}
				{others.map((row) => (
					<TokenBar key={row.id} label={row.label} value={row.value} max={maxTotal} />
				))}
			</div>
		</>
	);
};
