// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * GuideMascot: the Agent's mascot as a guide. It draws the real AgentMascot, so
 * the character has one shape, and adds what a guide needs round it: a mood, a
 * gaze toward a point, a filled body so it reads on top of other things, and
 * the blush as an opt-in.
 */

import React, { useLayoutEffect, useRef, useState } from 'react';
import { AgentMascot, type AgentMascotState } from '../../tools/agent/AgentMascot';
import { gazeOffset, type Point } from './guideLogic';
import { injectGuideStyles } from './guideStyles';
import type { GuideMascotProps, GuideMood } from './types';

// At module load, as AgentMascot does: not in render and not an effect late.
injectGuideStyles();

/** Which of the Agent's drawn states each mood shows. */
const STATE_OF: Record<GuideMood, AgentMascotState> = {
	idle: 'ready',
	watching: 'listening',
	glad: 'done',
	carrying: 'listening',
};

/** When carrying, the eyes go up to what is on its head. */
const CARRY_GAZE: Point = { x: 0, y: -0.6 };

/** The mascot with its gaze already worked out (the tour knows where it stands, so it skips the measuring). */
export const MascotFace: React.FC<{ mood?: GuideMood; size?: number; colour?: boolean; gaze?: Point | null; innerRef?: React.Ref<HTMLSpanElement> }> = ({ mood = 'idle', size = 44, colour = false, gaze, innerRef }) => {
	const g = mood === 'carrying' ? CARRY_GAZE : (gaze ?? { x: 0, y: 0 });
	const style = { width: size, height: size, '--rr-guide-gx': g.x.toFixed(2), '--rr-guide-gy': g.y.toFixed(2) } as React.CSSProperties;
	return (
		<span ref={innerRef} className={`rr-guide-m${colour ? '' : ' is-plain'}${mood === 'carrying' ? ' is-carrying' : ''}`} style={style} aria-hidden="true">
			<AgentMascot state={STATE_OF[mood]} size={size} />
		</span>
	);
};

/**
 * The mascot alone, for the name window and the starter-apps moment: the same
 * character as the tour's, with a mood.
 *
 * @param props - mood (default 'idle'), size in px (default 44), colour (the blush, default off), lookAt (a viewport point the eyes turn to).
 */
export const GuideMascot: React.FC<GuideMascotProps> = ({ mood = 'idle', size = 44, colour = false, lookAt }) => {
	const ref = useRef<HTMLSpanElement>(null);
	const [gaze, setGaze] = useState<Point | null>(null);
	const x = lookAt ? lookAt.x : null;
	const y = lookAt ? lookAt.y : null;

	// Measured only when the point changes: the eyes turn from where the mascot is now.
	useLayoutEffect(() => {
		const el = ref.current;
		if (!el || x === null || y === null) {
			setGaze(null);
			return;
		}
		const r = el.getBoundingClientRect();
		const next = gazeOffset({ x: r.left + r.width / 2, y: r.top + r.height / 2 }, { x, y });
		setGaze((prev) => (prev && prev.x === next.x && prev.y === next.y ? prev : next));
	}, [x, y, size]);

	return <MascotFace innerRef={ref} mood={mood} size={size} colour={colour} gaze={gaze} />;
};
