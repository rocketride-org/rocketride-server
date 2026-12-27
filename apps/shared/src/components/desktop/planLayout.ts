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
 * Where the Desktop puts its plan box, as numbers and maths: the box's
 * widths, when it starts minimised, when it hangs at the window's right
 * edge, and how the content keeps clear of it there. Pure, so it is tested
 * without a DOM.
 */

import { DESK_CONTENT_MAX } from './tileStyle';

/** The open plan box's width hung at the window's right edge, in px. */
export const PLAN_CARD_WIDTH = 288;

/** The plan box's width in its column beside the Desktop (a wide window and a host that passes no anchor), in px. */
export const PLAN_COLUMN_WIDTH = 260;

/** The ring's size when the box is minimised to it, in px. */
const PLAN_RING_MINIMISED = 44;

/** The space between the apps and the open plan box, in px. */
export const PLAN_GAP = 24;

/** Below this window width (px) the plan box starts minimised when no choice is saved. */
export const MINIMISED_BELOW = 1280;

/** From this window width (px) the plan box hangs at the window's right edge, under the host's account button. */
const RAIL_MIN_WIDTH = 761;

/** The least space the Desktop's content keeps from the window's left edge when it moves aside for the open card, in px. */
const RAIL_LEFT_EDGE = 32;

/** The space the Desktop's header keeps from the minimised ring, in px. */
const RING_GAP = 12;

/** The space between the host's header and the plan box hung under it, in px. */
export const PLAN_RAIL_TOP_GAP = 12;

/**
 * Whether the plan box is minimised: the saved choice, else the window's default.
 *
 * @param pref - The saved choice, or undefined when none is saved.
 * @param windowWidth - The window's width in px.
 * @returns True when the box shows only its ring; with no saved choice, true under {@link MINIMISED_BELOW}.
 */
export function isMinimised(pref: boolean | undefined, windowWidth: number): boolean {
	return pref ?? windowWidth < MINIMISED_BELOW;
}

/**
 * Whether the plan box hangs at the window's right edge: the host says where, and the window is wide enough.
 *
 * @param anchor - Where the host's account button is, when the host passes it.
 * @param windowWidth - The window's width in px.
 * @returns True to hang the box at the right edge.
 */
export function railOn(anchor: { right: number; top: number } | undefined, windowWidth: number): boolean {
	return !!anchor && windowWidth >= RAIL_MIN_WIDTH;
}

/**
 * How the content keeps clear of the hung box, in px: the root's left margin
 * (0 or less) and its padding at each side, which together put the centred
 * column where it clears the open card; and the header's padding beside the ring.
 */
export interface RailRoom {
	margin: number;
	left: number;
	right: number;
	ring: number;
}

/** No room kept. */
export const NO_ROOM: RailRoom = { margin: 0, left: 0, right: 0, ring: 0 };

/**
 * The room for a root at its own place. The content is a column of at most
 * {@link DESK_CONTENT_MAX} px centred in the root. Beside the open card it
 * first moves left, as far as the window's left edge allows, and only then
 * gives up width at its right. Minimised, the header keeps clear of the
 * ring where the window leaves less than the ring and a gap at the column's right.
 *
 * @param root - The root's left and right edges without any room, in px from the window's left.
 * @param width - The page's width without its scrollbar, in px.
 * @param rightInset - The box's distance from the window's right edge, in px.
 * @param open - Whether the box is open.
 * @returns The room.
 */
export function columnRoom(root: { left: number; right: number }, width: number, rightInset: number, open: boolean): RailRoom {
	const w = Math.min(DESK_CONTENT_MAX, root.right - root.left);
	const left = Math.round(root.left + (root.right - root.left - w) / 2);
	const right = left + w;
	if (!open) return { ...NO_ROOM, ring: Math.max(0, Math.round(right - (width - (PLAN_RING_MINIMISED + rightInset + RING_GAP)))) };
	const need = Math.max(0, Math.round(right - (width - (PLAN_CARD_WIDTH + rightInset + PLAN_GAP))));
	if (!need) return NO_ROOM;
	const shift = Math.min(need, Math.max(0, Math.round(left - RAIL_LEFT_EDGE)));
	// The root's padding hems the column in where it goes; past the root's own left edge, the root moves too
	const to = { left: left - shift, right: right - need };
	const margin = Math.min(0, to.left - root.left);
	return { margin, left: to.left - root.left - margin, right: root.right + margin - to.right, ring: 0 };
}
