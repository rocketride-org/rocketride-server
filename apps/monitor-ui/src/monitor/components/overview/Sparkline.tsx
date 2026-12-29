// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SPARKLINE — a number's recent history as a small line
// =============================================================================

import React from 'react';
import type { CSSProperties } from 'react';
import type { ISeriesPoint } from './history';

// =============================================================================
// CONSTANTS AND STYLES
// =============================================================================

/** The drawing's own coordinates; it is stretched to its box. */
const VIEW_W = 120;
const VIEW_H = 28;

const styles = {
	box: {
		position: 'relative',
		display: 'block',
		height: VIEW_H,
		margin: '4px 4px 2px 0',
	} as CSSProperties,
	svg: {
		display: 'block',
		width: '100%',
		height: '100%',
		overflow: 'visible',
	} as CSSProperties,
	area: (color: string): CSSProperties => ({ fill: color, opacity: 0.13 }),
	dot: (topPercent: number, color: string): CSSProperties => ({
		position: 'absolute',
		right: -3,
		top: `${topPercent}%`,
		width: 6,
		height: 6,
		marginTop: -3,
		borderRadius: '50%',
		background: color,
	}),
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link Sparkline}. */
export interface ISparklineProps {
	/** The points, oldest first; nothing is drawn with fewer than two. */
	points: readonly ISeriesPoint[];
	/** The line's colour (a theme token). */
	color: string;
	/** What the line shows, read out to assistive technology. */
	label: string;
}

/**
 * A number's recent history as a line with a light area under it and a dot
 * at the latest value. Time runs left to right by the clock, so a stretch
 * the page was not open shows as a straight segment, not as squeezed data.
 *
 * @param props - {@link ISparklineProps}.
 */
export const Sparkline: React.FC<ISparklineProps> = ({ points, color, label }) => {
	if (points.length < 2) return null;

	// Scale: time across, value up; a flat series sits on one line
	const first = points[0].at;
	const spanAt = points[points.length - 1].at - first || 1;
	const values = points.map((point) => point.value);
	const lo = Math.min(...values);
	const hi = Math.max(...values);
	const spanValue = hi - lo || 1;
	const xy = points.map((point) => [((point.at - first) / spanAt) * VIEW_W, VIEW_H - 3 - ((point.value - lo) / spanValue) * (VIEW_H - 6)]);
	const line = xy.map(([x, y], i) => `${i === 0 ? 'M' : 'L'}${x.toFixed(1)} ${y.toFixed(1)}`).join(' ');
	const lastY = xy[xy.length - 1][1];

	return (
		<span style={styles.box} role="img" aria-label={label}>
			{/* Raw SVG: the shell has no chart or sparkline control */}
			<svg style={styles.svg} viewBox={`0 0 ${VIEW_W} ${VIEW_H}`} preserveAspectRatio="none" aria-hidden>
				<path d={`${line} L${VIEW_W} ${VIEW_H} L0 ${VIEW_H} Z`} style={styles.area(color)} />
				<path d={line} fill="none" stroke={color} strokeWidth={1.6} vectorEffect="non-scaling-stroke" />
			</svg>
			{/* Raw span: the latest-value dot, drawn outside the stretched SVG so it stays round */}
			<span style={styles.dot((lastY / VIEW_H) * 100, color)} />
		</span>
	);
};
