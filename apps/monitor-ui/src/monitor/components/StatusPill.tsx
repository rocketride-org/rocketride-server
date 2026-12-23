// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

import React, { CSSProperties } from 'react';
import { commonStyles } from 'shell';

// =============================================================================
// STYLES
// =============================================================================

const variantStyles: Record<string, CSSProperties> = {
	success: { background: 'color-mix(in srgb, var(--rr-color-success) 15%, transparent)', color: 'var(--rr-color-success)' },
	warning: { background: 'color-mix(in srgb, var(--rr-color-warning) 15%, transparent)', color: 'var(--rr-color-warning)' },
	error: { background: 'color-mix(in srgb, var(--rr-color-error) 12%, transparent)', color: 'var(--rr-color-error)' },
	info: { background: 'color-mix(in srgb, var(--rr-color-info) 12%, transparent)', color: 'var(--rr-color-info)' },
	muted: { background: 'var(--rr-bg-widget-hover)', color: 'var(--rr-text-disabled)' },
};

const styles = {
	pill: (variant: string): CSSProperties => ({
		...commonStyles.badge,
		gap: 6,
		padding: '3px 12px',
		borderRadius: 12,
		whiteSpace: 'nowrap',
		...variantStyles[variant],
	}),
};

// =============================================================================
// TYPES
// =============================================================================

interface StatusPillProps {
	label: string;
	variant: 'success' | 'warning' | 'error' | 'info' | 'muted';
}

// =============================================================================
// COMPONENT
// =============================================================================

export const StatusPill: React.FC<StatusPillProps> = ({ label, variant }) => <span style={styles.pill(variant)}>{label}</span>;
