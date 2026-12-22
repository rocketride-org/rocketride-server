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
 * PlanRail: the plan box hung at the window's right edge, under the host's
 * account button, and useRailRoom: how the Desktop's content keeps clear of
 * the open card, and its header of the minimised ring.
 */

import React, { useLayoutEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { columnRoom, NO_ROOM, PLAN_CARD_WIDTH, PLAN_RAIL_TOP_GAP } from './planLayout';
import type { RailRoom } from './planLayout';

/** Where the host's account button is: its distance from the window's right edge, and the header's bottom, both in px. */
export interface PlanRailAnchor {
	/** From the window's right edge (without its scrollbar) to the account button's right edge. */
	right: number;
	/** The bottom of the host's header, from the window's top. */
	top: number;
}

/**
 * How the Desktop's content keeps clear of the hung box, measured from the
 * Desktop's root ({@link columnRoom}). Measured again whenever the window's
 * width, the anchor or the box's state change.
 *
 * @param rootRef - The Desktop's root element.
 * @param anchor - Where the box hangs, or undefined when it does not.
 * @param open - Whether the box is open.
 * @param windowWidth - The window's width (only a trigger to measure again).
 * @param marginApplied - Whether the root draws the room's margin (the Day 1 look does not).
 * @returns The room, in px.
 */
export function useRailRoom(rootRef: React.RefObject<HTMLElement>, anchor: PlanRailAnchor | undefined, open: boolean, windowWidth: number, marginApplied: boolean): RailRoom {
	const [room, setRoom] = useState<RailRoom>(NO_ROOM);
	// The margin on screen when the root is measured, taken back out so the measure never feeds on itself (padding does not move the root's edges)
	const applied = useRef(0);
	applied.current = marginApplied ? room.margin : 0;
	const right = anchor?.right;
	useLayoutEffect(() => {
		const root = rootRef.current;
		if (right === undefined || !root || typeof document === 'undefined') {
			setRoom(NO_ROOM);
			return;
		}
		const r = root.getBoundingClientRect();
		const next = columnRoom({ left: r.left - applied.current, right: r.right - applied.current }, document.documentElement.clientWidth, right, open);
		setRoom((was) => (was.margin === next.margin && was.left === next.left && was.right === next.right && was.ring === next.ring ? was : next));
	}, [rootRef, right, open, windowWidth, marginApplied]);
	return room;
}

/** The fixed column: the card's width; only the box itself takes the pointer. */
const railStyle = (anchor: PlanRailAnchor): CSSProperties => ({
	position: 'fixed',
	top: anchor.top + PLAN_RAIL_TOP_GAP,
	right: anchor.right,
	width: PLAN_CARD_WIDTH,
	// The open card's width, which its words keep while the box folds and opens (planBoxStyles)
	['--rr-pb-open' as string]: `${PLAN_CARD_WIDTH}px`,
	// Under the host's sticky header (50) and its menus (60), so the account menu opens over the box
	zIndex: 40,
	pointerEvents: 'none',
});

/**
 * The plan box hung under the host's account button at the window's right
 * edge. Open, the card fills the column's width; folded, it closes round its
 * ring at the column's top right, and only the box takes the pointer, so the
 * rest of the column never covers the page beneath it.
 *
 * @param props - The anchor and the box.
 * @returns The column.
 */
export function PlanRail({ anchor, children }: { anchor: PlanRailAnchor; children: React.ReactNode }): React.ReactElement {
	return (
		<div style={railStyle(anchor)} data-rr-plan-rail="">
			{children}
		</div>
	);
}
