// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * The GPU utilization series the completions chart draws.
 *
 * A status carries a GPU utilization reading only when one was taken: there
 * may be no GPU, the library may not answer, or the task may have ended. So a
 * window holds points with a reading beside points without one, and the two
 * must not draw the same. Chart.js draws a null as a GAP, which is what "no
 * reading" looks like; a 0 draws as a measured idle GPU and reads as one.
 *
 * Pure function, no React: the chart draws what this returns.
 */

import type { StatusDataPoint } from './types';

/**
 * Map a window's points to the GPU utilization series, one entry per point.
 *
 * @param points - The points in the chart's window, oldest first.
 * @returns Each point's percent, or null where the point carried no reading.
 */
export function gpuPercentSeries(points: StatusDataPoint[]): (number | null)[] {
	return points.map((point) => (typeof point.gpuPercent === 'number' ? point.gpuPercent : null));
}
