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
 * Below them, "Usage (not charged)" lists what was measured for this caller
 * and is in no total: the LLM tokens a model read and wrote, and the bytes
 * sent to and received from each provider (the status's `advisoryUsage`,
 * R520). Counts and bytes only, never tokens.
 *
 * Plain React + inline styles using --rr-* theme tokens. No MUI.
 */

import React from 'react';
import type { CSSProperties } from 'react';
import { commonStyles } from 'shell';
import { EmptyState } from 'shell';
import { LabelValue, MiniCard, MiniContainer, Section } from 'shell';
import { formatBytes } from 'shell';

import { customRows, resourceRows, usageRows } from './tokenRows';
import type { TokenData, UsagePart, UsageRow } from './tokenRows';

// =============================================================================
// STYLES
// =============================================================================

const styles: Record<string, CSSProperties> = {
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

/** A usage row's figures on one line: "input 18,234 · output 2,210", sizes for bytes. */
function usageText(parts: UsagePart[]): string {
	return parts.map((part) => `${part.name} ${part.bytes ? formatBytes(part.count) : part.count.toLocaleString()}`).join(' · ');
}

/** The "Usage (not charged)" section, in the shell's section and label/value rows. */
function UsageSection({ rows }: { rows: UsageRow[] }) {
	return (
		<Section label="Usage (not charged)">
			{rows.map((row) => (
				<LabelValue key={row.id} label={row.label} mono>
					{usageText(row.parts)}
				</LabelValue>
			))}
		</Section>
	);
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
	/** The status's `advisoryUsage`: what was measured for this caller and not charged (absent from an older server). */
	usage?: Record<string, number>;
}

/**
 * SourceTokensContent — Renders token cards + bars for a single source, and the usage that was not charged.
 * Used by SourceTokensPane in ProjectView (mirrors SourceStatusPane pattern).
 *
 * The empty state shows only when there is neither: a run that only called a
 * model through the egress proxy charges no tokens, and its usage still shows.
 */
export const SourceTokensContent: React.FC<SourceTokensContentProps> = ({ tokens, usage }) => {
	const measured = usageRows(usage);
	if (!tokens && measured.length === 0) {
		return <EmptyState title="No token data" description="Token consumption appears here while the pipeline runs or when replaying a recorded run." />;
	}
	if (!tokens) {
		return <UsageSection rows={measured} />;
	}

	const maxTotal = tokens.total || 1;
	// Everything the total holds is shown, so the pane adds up (tokenRows)
	const resources = resourceRows(tokens);
	const others = customRows(tokens);

	return (
		<>
			<MiniContainer>
				<MiniCard value={fmt(tokens.total)} label="Total Tokens" />
				{resources.map((row) => (
					<MiniCard key={row.id} value={fmt(row.value)} label={row.label} />
				))}
			</MiniContainer>
			{/* Raw bars: the shell has no meter control */}
			<div style={styles.bars}>
				{resources.map((row) => (
					<TokenBar key={row.id} label={row.label} value={row.value} max={maxTotal} />
				))}
				{others.length > 0 && <div style={styles.groupLabel}>Other</div>}
				{others.map((row) => (
					<TokenBar key={row.id} label={row.label} value={row.value} max={maxTotal} />
				))}
			</div>
			{measured.length > 0 && <UsageSection rows={measured} />}
		</>
	);
};
