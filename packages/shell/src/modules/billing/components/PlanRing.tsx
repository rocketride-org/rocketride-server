// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * PlanRing: the plan box's ring. The arc is the tokens left as a share of
 * the plan's allowance (a full arc when the server sends no allowance), the
 * number sits in the middle of the open ring, and a small ink "!" marks a
 * plan that needs attention. Alerts are ink, never red, and nothing loops.
 */

import React from 'react';
import type { CSSProperties } from 'react';
import { formatCount } from '../../account/components/billingReads';
import { PLAN_RING_OPEN, ringPercent, ringValueText } from '../planBox';
import type { PlanAlert } from '../planBox';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** The SVG, turned so the arc starts at the top. */
	svg: {
		display: 'block',
		width: '100%',
		height: '100%',
		transform: 'rotate(-90deg)',
	} as CSSProperties,

	/** The number in the middle of the open ring. */
	number: {
		position: 'absolute',
		top: 0,
		left: 0,
		width: '100%',
		height: '100%',
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		fontSize: 15,
		fontWeight: 600,
		fontVariantNumeric: 'tabular-nums',
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	/** The "!" on the ring's upper left, where the arc's circle meets the diagonal. */
	alert: {
		position: 'absolute',
		top: 'calc(17.9% - 10px)',
		left: 'calc(17.9% - 10px)',
		width: 20,
		height: 20,
		borderRadius: '50%',
		background: 'var(--rr-text-primary)',
		color: 'var(--rr-bg-paper)',
		fontSize: 11,
		fontWeight: 800,
		lineHeight: '20px',
		textAlign: 'center',
	} as CSSProperties,
};

// =============================================================================
// THE RING
// =============================================================================

/** Props for {@link PlanRing}. */
export interface PlanRingProps {
	/** The org's token balance; below 0 when it owes tokens. */
	tokens: number;
	/** The tokens the plan gives each period, or null when the server sends none. */
	allowance: number | null;
	/** The plan's alert: draws the arc in ink and the "!". */
	alert: PlanAlert;
	/** 80 in the open box (with the number), 44 minimised. */
	size: 80 | 44;
}

/**
 * The tokens left, as a ring.
 *
 * @param props - {@link PlanRingProps}.
 * @returns The ring.
 */
export function PlanRing({ tokens, allowance, alert, size }: PlanRingProps): React.ReactElement {
	const pct = ringPercent(tokens, allowance);
	const left = Math.max(0, tokens);
	return (
		<div
			style={{ position: 'relative', width: size, height: size, flexShrink: 0 }}
			role="meter"
			aria-label="Tokens left"
			aria-valuemin={0}
			aria-valuemax={allowance ?? Math.max(tokens, 1)}
			aria-valuenow={allowance ? Math.min(left, allowance) : left}
			aria-valuetext={ringValueText(tokens, allowance, alert)}
		>
			<svg viewBox="0 0 88 88" aria-hidden="true" style={styles.svg}>
				<circle cx={44} cy={44} r={40} pathLength={100} fill="none" strokeWidth={5} stroke="var(--rr-border)" />
				{pct > 0 && (
					<circle
						cx={44}
						cy={44}
						r={40}
						pathLength={100}
						fill="none"
						strokeWidth={5}
						stroke={alert ? 'var(--rr-text-primary)' : 'var(--rr-accent)'}
						strokeLinecap="round"
						strokeDasharray="100 100"
						strokeDashoffset={100 - pct}
					/>
				)}
			</svg>
			{size === PLAN_RING_OPEN && (
				<span style={styles.number} aria-hidden="true">
					{formatCount(left)}
				</span>
			)}
			{alert && (
				<span style={styles.alert} aria-hidden="true">
					!
				</span>
			)}
		</div>
	);
}
