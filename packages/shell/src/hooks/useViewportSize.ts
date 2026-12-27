// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * useViewportSize: the window's inner width and height, live.
 *
 * One `resize` listener, coalesced to one update per animation frame. Where
 * there is no window (server render, node tests) it is a fixed 1280 x 800.
 */

import { useEffect, useState } from 'react';

/** A window's inner size, in CSS pixels. */
export interface ViewportSize {
	w: number;
	h: number;
}

/** The size where there is no window. */
const NO_WINDOW: ViewportSize = { w: 1280, h: 800 };

/**
 * The window's size now.
 *
 * @returns Its inner width and height, or the default without a window.
 */
function readSize(): ViewportSize {
	if (typeof window === 'undefined') return NO_WINDOW;
	return { w: window.innerWidth, h: window.innerHeight };
}

/**
 * The window's inner size, updated at most once a frame while it is resized.
 *
 * @returns `{ w, h }` in px.
 */
export function useViewportSize(): ViewportSize {
	const [size, setSize] = useState<ViewportSize>(readSize);
	useEffect(() => {
		if (typeof window === 'undefined') return;
		let frame = 0;
		const update = (): void => {
			frame = 0;
			const next = readSize();
			setSize((prev) => (prev.w === next.w && prev.h === next.h ? prev : next));
		};
		const onResize = (): void => {
			if (frame) return;
			frame = window.requestAnimationFrame(update);
		};
		// The size may have changed between the first render and now
		update();
		window.addEventListener('resize', onResize);
		return () => {
			window.removeEventListener('resize', onResize);
			if (frame) window.cancelAnimationFrame(frame);
		};
	}, []);
	return size;
}
