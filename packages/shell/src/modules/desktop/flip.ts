// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// FLIP: the Desktop's glide between two layouts
// =============================================================================
//
// When the Day 1 look ends, the tile style changes, or the plan box opens or
// minimises, every marked element glides from where it was to where it is
// now: measure before (First), measure after (Last), start it at the old
// place with a transform (Invert), and let the transform run out (Play).
//
// This file is pure: the motion math and its constants. `useFlip` is the hook.

import type { TileStyle } from './tileStyle';

/** The timing every glide runs with: 320ms on one easing curve. */
export const FLIP_TIMING = { duration: 320, easing: 'cubic-bezier(.4,0,.2,1)' };

/** The timing of the slide when tiles or groups change places (a drag, a key move, a group folding): translate only. */
export const MOVE_TIMING = { duration: 260, easing: 'cubic-bezier(.2,.8,.2,1)' };

/** An element's box, in px. */
export interface Box {
	left: number;
	top: number;
	width: number;
	height: number;
}

/** How a marked element glides: its box moves and scales, or its middle moves and the text keeps its size. */
export type FlipKind = 'box' | 'mid';

/** What the Desktop's look depends on. */
export interface FlipState {
	composed: boolean;
	style: TileStyle;
	planOpen: boolean;
	/** Counts changes of place (absent: none); a new count slides what moved, translate only. */
	moves?: number;
}

/** Whether anything that glides changed between two states. */
export function lookChanged(prev: FlipState, next: FlipState): boolean {
	return prev.composed !== next.composed || prev.style !== next.style || prev.planOpen !== next.planOpen;
}

/**
 * Whether only places changed (a slide, not a change of look).
 *
 * @param prev - The state before.
 * @param next - The state now.
 * @returns True when the move count changed and the look did not.
 */
export function onlyMoved(prev: FlipState, next: FlipState): boolean {
	return (prev.moves ?? 0) !== (next.moves ?? 0) && !lookChanged(prev, next);
}

/**
 * A box relative to the root's, so a page scroll between the two measures changes nothing.
 *
 * @param r - The element's box in the window.
 * @param root - The root's box in the window.
 * @returns The element's box from the root's top left.
 */
export function relBox(r: Box, root: Box): Box {
	return { left: r.left - root.left, top: r.top - root.top, width: r.width, height: r.height };
}

/**
 * The transform that puts an element back where it was.
 *
 * @param first - Its box before.
 * @param last - Its box now.
 * @param kind - 'box': from the top left, scaled by the width (origin 0 0); 'mid': centre to centre, never scaled.
 * @returns The offset and the scale.
 */
export function flipDelta(first: Box, last: Box, kind: FlipKind): { dx: number; dy: number; s: number } {
	if (kind === 'mid') {
		return {
			dx: first.left + first.width / 2 - (last.left + last.width / 2),
			dy: first.top + first.height / 2 - (last.top + last.height / 2),
			s: 1,
		};
	}
	return { dx: first.left - last.left, dy: first.top - last.top, s: last.width > 0 ? first.width / last.width : 1 };
}

/**
 * Whether a transform is too small to see.
 *
 * @param d - The offset and the scale.
 * @returns True under half a pixel and half a percent.
 */
export function isStill(d: { dx: number; dy: number; s: number }): boolean {
	return Math.abs(d.dx) < 0.5 && Math.abs(d.dy) < 0.5 && Math.abs(d.s - 1) < 0.005;
}
