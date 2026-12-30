// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * How things move on Builder's start screen: what comes and goes in the prompt box folds open and closed (Fold),
 * and what changes in place fades. The fade is the stage's own (stageMotion). Nothing here moves for a person who
 * asked for reduced motion.
 */

import React, { useLayoutEffect, useRef, useState } from 'react';
import { reducedMotion } from 'shared/components/catalog/catalogStyles';
import { STAGE_IN_CSS } from '../mode/stageMotion';

/** How long a fold takes to open or close. */
export const FOLD_MS = 180;
/** A fold's length with the shell's EASE (packages/shell/src/themes/styles.ts). */
export const FOLD = `${FOLD_MS}ms cubic-bezier(.2,.8,.2,1)`;

/** The model chip's arrow, which turns as the tray opens. */
export const START_ARROW = 'rr-start-arrow';

/** The start screen's stylesheet. The tray's own rules are beside it (ModelPanes). */
export const START_CSS = `${STAGE_IN_CSS}
.rr-start-fold { display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: 0fr; opacity: 0; pointer-events: none; transition: grid-template-rows ${FOLD}, opacity ${FOLD}; }
.rr-start-fold.is-open { grid-template-rows: 1fr; opacity: 1; pointer-events: auto; }
.rr-start-clip { min-width: 0; min-height: 0; margin: 0 -4px; padding: 0 4px; }
.rr-start-clip.is-moving { overflow: hidden; }
.${START_ARROW} { display: inline-flex; transition: transform ${FOLD}; }
@media (prefers-reduced-motion: reduce) {
	.rr-start-fold, .${START_ARROW} { transition: none; }
}
`;

/**
 * Opens and closes the height of its children, which it goes on drawing as they last were until it has closed.
 * They are drawn in the same commit it opens in, so their refs are set at once.
 *
 * @param props.open - Whether they show.
 * @param props.gap - The space above them, which folds with them. It sits in a grid with no row gap of its own: a
 * grid's gap would come and go in one frame at either end.
 * @param props.bleed - How far its children reach past its sides, which the cut leaves whole; absent: a focus ring.
 * @param props.still - Drawn open, it starts open: only what changes later moves.
 */
export const Fold: React.FC<{ open: boolean; gap: number; bleed?: number; still?: boolean; children: React.ReactNode }> = ({ open, gap, bleed, still = false, children }) => {
	const box = useRef<HTMLDivElement>(null);
	const last = useRef(children);
	if (open) last.current = children;
	const [stage, setStage] = useState<'gone' | 'moving' | 'open'>(open && still ? 'open' : 'gone');
	const settled = useRef(open && still);
	useLayoutEffect(() => {
		// step: drawn open from the start, there is nothing to move
		if (settled.current) {
			settled.current = false;
			return;
		}
		// step: reading the height makes the browser start from the closed one, just drawn
		if (open) void box.current?.offsetHeight;
		setStage((was) => (open || was !== 'gone' ? 'moving' : was));
		const timer = setTimeout(() => setStage(open ? 'open' : 'gone'), reducedMotion() ? 0 : FOLD_MS);
		return () => clearTimeout(timer);
	}, [open]);
	if (!open && stage === 'gone') return null;
	return (
		<div ref={box} className={`rr-start-fold${open && stage !== 'gone' ? ' is-open' : ''}`}>
			{/* cut only while it moves, so the focus rings inside show whole once it is open */}
			<div className={`rr-start-clip${stage === 'open' ? '' : ' is-moving'}`} style={bleed === undefined ? undefined : { margin: `0 ${-bleed}px`, padding: `0 ${bleed}px` }}>
				<div style={{ paddingTop: gap }}>{last.current}</div>
			</div>
		</div>
	);
};
