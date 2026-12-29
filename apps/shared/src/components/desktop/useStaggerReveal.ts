// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// useStaggerReveal: the Desktop's entrance and an arriving tile's landing
// =============================================================================
//
// When the Desktop enters (it mounts, or its first apps arrive) the tiles
// settle in one after another: each grows from a little smaller and a little
// lower, 16ms after the one before. A tile that arrives later (an add, a
// team's app) drops in once the rest have settled. Both are CSS animations,
// so the keyframes are injected once per document. Reduced motion is read
// at each use: no cascade and no landing.
//
// Re-trigger model: CSS animations only fire on mount, so to replay the
// cascade when a view changes, put the returned `revealKey` on the list/grid
// CONTAINER's `key`. When `resetKey` changes, the container remounts and every
// child re-runs its entrance.

import { useEffect, useMemo, type CSSProperties } from 'react';

// =============================================================================
// CONSTANTS
// =============================================================================

const STYLE_ID = 'rr-dk-tile-motion';
const TILE_IN = 'rr-dk-tile-in';
const LAND = 'rr-dk-land';

const ENTER = { stepMs: 16, durationMs: 360, easing: 'cubic-bezier(.2,.8,.2,1)' };

/** An arriving tile: 600ms after a 300ms wait, overshooting a little as it lands. */
export const LAND_STYLE: CSSProperties = { animation: `${LAND} 600ms cubic-bezier(.2,.8,.2,1) 300ms both` };

/** How long an arriving tile keeps its landing style: the wait and the landing. */
export const LAND_MS = 900;

const CSS = [`@-webkit-keyframes ${TILE_IN}{from{opacity:0;-webkit-transform:scale(.84) translateY(8px);transform:scale(.84) translateY(8px)}}`, `@keyframes ${TILE_IN}{from{opacity:0;-webkit-transform:scale(.84) translateY(8px);transform:scale(.84) translateY(8px)}}`, `@-webkit-keyframes ${LAND}{0%{opacity:0;-webkit-transform:translateY(-20px) scale(.8);transform:translateY(-20px) scale(.8)}60%{opacity:1;-webkit-transform:translateY(2px) scale(1.05);transform:translateY(2px) scale(1.05)}100%{-webkit-transform:none;transform:none}}`, `@keyframes ${LAND}{0%{opacity:0;-webkit-transform:translateY(-20px) scale(.8);transform:translateY(-20px) scale(.8)}60%{opacity:1;-webkit-transform:translateY(2px) scale(1.05);transform:translateY(2px) scale(1.05)}100%{-webkit-transform:none;transform:none}}`].join('');

/** Inject the keyframes once per document. */
function injectKeyframes(): void {
	if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

/**
 * Whether the person asked for less motion, read at each use.
 *
 * @returns True under reduced motion.
 */
export function prefersReducedMotion(): boolean {
	return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

// =============================================================================
// TYPES
// =============================================================================

export interface StaggerReveal {
	/** Place on the grid container's `key` so it remounts (replays) on view change. */
	revealKey: string;
	/** Per-index entrance style: spread onto each item's root `style` while the Desktop enters. */
	getItemStyle: (index: number) => CSSProperties;
}

// =============================================================================
// HOOK
// =============================================================================

/**
 * Returns a container `revealKey` plus a per-item entrance-style factory for
 * the staggered entrance.
 *
 * @param resetKey - A value that changes whenever the rendered set should
 *   re-cascade (e.g. a "populated" flag). Drives the container remount.
 * @param entering - Whether the Desktop is entering now (outside it, no style).
 */
export function useStaggerReveal(resetKey: unknown, entering: boolean): StaggerReveal {
	useEffect(() => {
		injectKeyframes();
	}, []);

	return useMemo<StaggerReveal>(
		() => ({
			revealKey: String(resetKey),
			getItemStyle: (index: number): CSSProperties => (!entering || prefersReducedMotion() ? {} : { animation: `${TILE_IN} ${ENTER.durationMs}ms ${ENTER.easing} ${index * ENTER.stepMs}ms both` }),
		}),
		[resetKey, entering]
	);
}

/**
 * Injects the landing keyframes (a tile can land before the Desktop's own entrance has run).
 */
export function injectTileMotion(): void {
	injectKeyframes();
}
