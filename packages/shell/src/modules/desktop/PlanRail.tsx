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
 * account button, and the hooks the Desktop lays out around it: the
 * window's width, and how far the Desktop's content keeps clear of the open
 * card. Plain `resize` listeners only, so it runs on every supported browser.
 */

import React, { useEffect, useLayoutEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { MINIMISED_BELOW, PLAN_CARD_WIDTH, PLAN_RAIL_TOP_GAP, railReserve } from '../billing/planBox';

/** Where the host's account button is: its distance from the window's right edge, and the header's bottom, both in px. */
export interface PlanRailAnchor {
	/** From the window's right edge (without its scrollbar) to the account button's right edge. */
	right: number;
	/** The bottom of the host's header, from the window's top. */
	top: number;
}

/**
 * The window's width, live. Where there is no window (server render, tests)
 * it is {@link MINIMISED_BELOW}, the width at which the box starts open.
 *
 * @returns The width in px.
 */
export function useWindowWidth(): number {
	const [width, setWidth] = useState(() => (typeof window === 'undefined' ? MINIMISED_BELOW : window.innerWidth));
	useEffect(() => {
		if (typeof window === 'undefined') return;
		const onResize = (): void => setWidth(window.innerWidth);
		onResize();
		window.addEventListener('resize', onResize);
		return () => window.removeEventListener('resize', onResize);
	}, []);
	return width;
}

/**
 * How far the Desktop's content keeps clear of the hung, open card, measured
 * from the Desktop's root. Measured again whenever the window's width, the
 * anchor or the box's state change.
 *
 * @param rootRef - The Desktop's root element.
 * @param anchor - Where the box hangs, or undefined when it does not.
 * @param open - Whether the box is open.
 * @param windowWidth - The window's width (only a trigger to measure again).
 * @returns The padding the Desktop takes on its right, in px.
 */
export function useRailReserve(rootRef: React.RefObject<HTMLElement>, anchor: PlanRailAnchor | undefined, open: boolean, windowWidth: number): number {
	const [reserve, setReserve] = useState(0);
	const right = anchor?.right;
	useLayoutEffect(() => {
		const root = rootRef.current;
		if (right === undefined || !root || typeof document === 'undefined') {
			setReserve(0);
			return;
		}
		// The page's width without its scrollbar: a fixed box's right is measured from there.
		// Padding does not move the root's right edge, so this never feeds back on itself.
		setReserve(railReserve(root.getBoundingClientRect().right, document.documentElement.clientWidth, right, open));
	}, [rootRef, right, open, windowWidth]);
	return reserve;
}

/** The fixed column: the card's width, its children at the right; only the box itself takes the pointer. */
const railStyle = (anchor: PlanRailAnchor): CSSProperties => ({
	position: 'fixed',
	top: anchor.top + PLAN_RAIL_TOP_GAP,
	right: anchor.right,
	width: PLAN_CARD_WIDTH,
	display: 'flex',
	justifyContent: 'flex-end',
	// Under the host's sticky header (50) and its menus (60), so the account menu opens over the box
	zIndex: 40,
	pointerEvents: 'none',
});

/**
 * The plan box hung under the host's account button at the window's right
 * edge. Open, the card fills the column's width; minimised, the ring sits at
 * its top right and only the ring takes the pointer, so the rest of the
 * column never covers the page beneath it.
 *
 * @param props - The anchor, whether the box is open, and the box.
 * @returns The column.
 */
export function PlanRail({ anchor, open, children }: { anchor: PlanRailAnchor; open: boolean; children: React.ReactNode }): React.ReactElement {
	return (
		<div style={railStyle(anchor)} data-rr-plan-rail="">
			<div style={open ? { pointerEvents: 'auto', width: '100%' } : { pointerEvents: 'auto' }}>{children}</div>
		</div>
	);
}
