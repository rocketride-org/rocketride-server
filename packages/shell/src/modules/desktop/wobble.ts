// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// WOBBLE: each tile's own swing while the Desktop is being edited
// =============================================================================
//
// Every tile swings on its own period (0.30 to 0.34s) and phase, both from
// its id, so neighbours never swing together. The phase is pinned to the
// page's clock: a tile drawn again mid-edit (moved to another group) carries
// on where it was instead of starting its swing over.
//
// This file is pure apart from reading the clock.

/**
 * A tile's swing from its id.
 *
 * @param id - The app's id.
 * @returns Its period and its phase (a delay at or below 0), in seconds.
 */
export function swingOf(id: string): { period: number; phase: number } {
	let h = 0;
	for (let c = 0; c < id.length; c++) h = (h * 31 + id.charCodeAt(c)) >>> 0;
	return { period: 0.3 + (h % 41) / 1000, phase: -(((h >>> 8) % 300) / 1000) };
}

/**
 * The page's clock now, in seconds (the animation timeline's, where there is one).
 *
 * @returns Seconds since the page started.
 */
export function pageSeconds(): number {
	const timeline = typeof document !== 'undefined' ? (document as { timeline?: { currentTime?: number | null } }).timeline : undefined;
	const t = timeline && typeof timeline.currentTime === 'number' ? timeline.currentTime : typeof performance !== 'undefined' ? performance.now() : 0;
	return t / 1000;
}
