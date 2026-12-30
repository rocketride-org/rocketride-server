// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * How things move on Builder's stage: one easing, one length for a move and one for a fade. Only Builder's
 * stage uses it, and nothing here moves for a person who asked for reduced motion.
 */

import { useEffect, useState } from 'react';
import { reducedMotion } from 'shared/components/catalog/catalogStyles';

/** The shell's EASE (packages/shell/src/themes/styles.ts). */
const EASE = 'cubic-bezier(.2,.8,.2,1)';
/** How long something takes to move to its place. */
export const MOVE_MS = 240;
/** How long something takes to fade in where it is. */
const FADE_MS = 160;
/** How long a wait lasts before it is told: a shorter one shows nothing. */
const WAIT_MS = 150;

/** `rr-stage-in` fades an element in when it is drawn, and again each time it stops being `display: none`. */
export const STAGE_IN = 'rr-stage-in';
export const STAGE_IN_CSS = `
.${STAGE_IN} { animation: rr-stage-in ${FADE_MS}ms ${EASE}; }
@keyframes rr-stage-in { from { opacity: 0; } }
@media (prefers-reduced-motion: reduce) { .${STAGE_IN} { animation: none; } }
`;

/** Fades an element in where it is. Opacity only, so what is measured in it does not move. */
export function fadeIn(el: HTMLElement | null | undefined): void {
	// an older browser without it shows the element at once
	if (typeof el?.animate !== 'function' || reducedMotion()) return;
	el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: FADE_MS, easing: EASE });
}

/** Whether `waiting` has lasted long enough to be told. */
export function useLongWait(waiting: boolean): boolean {
	const [long, setLong] = useState(false);
	useEffect(() => {
		if (!waiting) return;
		const timer = setTimeout(() => setLong(true), WAIT_MS);
		return () => {
			clearTimeout(timer);
			setLong(false);
		};
	}, [waiting]);
	return waiting && long;
}
