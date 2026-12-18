/**
 * useIsCompact — is the window too narrow for a permanent sidebar?
 *
 * The shell's sidebar is an in-flow column 260px wide by default and draggable
 * to 480. On a phone that is most of the screen, and on a tablet it is a third
 * of it: an app mounted beside it gets a box no arrangement of controls
 * survives. Below the breakpoint the sidebar becomes an overlay drawer instead,
 * and this is the one place that decides when.
 *
 * ONE OWNER PER BREAKPOINT. `ShellLayout` calls this for the sidebar's width
 * and hands the boolean down; `SettingsPage` calls it for its own. Two
 * components subscribing to the same media query can disagree for a frame while
 * a window is dragged across the boundary, and a sidebar that thinks it is a
 * drawer while the layout thinks it is a column is a blank screen.
 *
 * The threshold is exported because nothing else may hardcode it — before this
 * hook there was no media query anywhere in the shell, and the way that stays
 * true is by there being one number to import.
 *
 * A page with a side nav of its own (Settings) asks the same question at a
 * phone's width instead: pass `NARROW_BREAKPOINT_PX`. That answer decides only
 * the page's own layout, never the shell sidebar's.
 */

import { useEffect, useState } from 'react';

/** Below this width, in CSS pixels, the sidebar is a drawer. */
export const COMPACT_BREAKPOINT_PX = 1024;

/** Below this width, in CSS pixels, a page's own side nav stacks above its content. */
export const NARROW_BREAKPOINT_PX = 640;

/**
 * The query for a breakpoint. `1023.98`, not `1023`: a viewport can be a
 * fractional width — browser zoom and hidpi scaling both produce them — and
 * `max-width: 1023px` leaves 1023.5 matching neither this query nor its
 * `min-width: 1024px` counterpart.
 */
const queryBelow = (breakpointPx: number): string => `(max-width: ${breakpointPx - 0.02}px)`;

/**
 * Whether the viewport is below a breakpoint right now, with no subscription.
 * For a value read only at one moment, such as a grid's options, which it
 * reads only when it builds.
 *
 * @param breakpointPx - The width to test against.
 * @returns True below the breakpoint; false at or above it, or with no window.
 */
export function isBelow(breakpointPx: number): boolean {
	return typeof window !== 'undefined' && window.matchMedia(queryBelow(breakpointPx)).matches;
}

/**
 * Whether the viewport is below a breakpoint, kept current as the window resizes.
 *
 * @param breakpointPx - The width to test against; the sidebar's by default.
 * @returns True below the breakpoint, false at or above it.
 */
export function useIsCompact(breakpointPx: number = COMPACT_BREAKPOINT_PX): boolean {
	const query = queryBelow(breakpointPx);
	const [compact, setCompact] = useState(() => isBelow(breakpointPx));

	useEffect(() => {
		if (typeof window === 'undefined') return undefined;
		const mql = window.matchMedia(query);
		const onChange = (event: MediaQueryListEvent | MediaQueryList) => setCompact(event.matches);

		// Read once on mount as well as subscribing: a resize between the initial
		// state and this effect would otherwise be missed for good.
		onChange(mql);

		if (typeof mql.addEventListener === 'function') {
			mql.addEventListener('change', onChange);
			return () => mql.removeEventListener('change', onChange);
		}
		// Safari below 14 and any WebKit embedded in an older desktop shell.
		mql.addListener(onChange);
		return () => mql.removeListener(onChange);
	}, [query]);

	return compact;
}
