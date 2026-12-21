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

/** How long every glide takes, in ms. */
export const COMPOSED_MS = 320;

/** The one easing curve every glide uses. */
export const COMPOSED_EASE = 'cubic-bezier(.4,0,.2,1)';

/** The timing every glide runs with: the mode only decides whether to glide. */
export const FLIP_TIMING = { duration: COMPOSED_MS, easing: COMPOSED_EASE };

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
}

/** Why the Desktop changed look. */
export type FlipMode = 'composed' | 'swap' | 'plan';

/**
 * Why the Desktop changed look between two states: the Day 1 look first,
 * then the tile style, then the plan box.
 *
 * @param prev - The state before.
 * @param next - The state now.
 * @returns The mode, or null when nothing that glides changed.
 */
export function flipMode(prev: FlipState, next: FlipState): FlipMode | null {
	if (prev.composed !== next.composed) return 'composed';
	if (prev.style !== next.style) return 'swap';
	if (prev.planOpen !== next.planOpen) return 'plan';
	return null;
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
