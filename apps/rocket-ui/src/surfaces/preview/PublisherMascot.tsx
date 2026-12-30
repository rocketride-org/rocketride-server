// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The agent's planet dressed as a publisher, in a beret, writing with a quill on the parchment in front of it.
 * The planet is the shared drawing; the rest is a second drawing over it, on the same 24-unit canvas.
 */

import React, { useId } from 'react';
import { AgentMascot } from 'shared/tools/agent/AgentMascot';
import type { AgentMascotState } from 'shared/modules/agent/agentStatus';

/** What the publisher is doing. */
export type PublisherPose = 'ready' | 'writing' | 'asking' | 'waiting' | 'published' | 'stuck';

/**
 * The planet's state for each pose, and the class of the loop it plays in that state (LOOPS in AgentMascot).
 * The beret plays the same loop under the planet's own class names, so it never slides off.
 */
const POSES: Record<PublisherPose, { state: AgentMascotState; loop: string }> = {
	ready: { state: 'ready', loop: 'rr-mascot-sway' },
	writing: { state: 'thinking', loop: 'rr-mascot-ponder' },
	asking: { state: 'needs-you', loop: 'rr-mascot-perk' },
	waiting: { state: 'idle', loop: 'rr-mascot-breathe' },
	published: { state: 'done', loop: 'rr-mascot-hop-once' },
	stuck: { state: 'stuck', loop: 'rr-mascot-wobble' },
};

/** The drawing's canvas: the planet's own 24 units, and a little room at the right for the feather. */
const WIDTH = 26;
const HEIGHT = 24;

/** The lines on the sheet, each written left to right: the quill's lean at each end, and the part of the loop (in %) it is written in. */
const LINES = [
	{ from: [11.6, 17.6], to: [17.6, 17.9], lean: [19, 4], start: 2, end: 38 },
	{ from: [11, 19.6], to: [15.4, 19.9], lean: [13, 0], start: 48, end: 74 },
];
/** Where the quill rests: the end of the last line. */
const REST = LINES[1].to;

const nibAt = ([x, y]: number[], lean: number): string => `transform:translate(${(x - REST[0]).toFixed(2)}px,${(y - REST[1]).toFixed(2)}px) rotate(${lean}deg)`;
const NIB_FRAMES = LINES.map(({ from, to, lean, start, end }) => `${start}%{${nibAt(from, lean[0])}}${end}%{${nibAt(to, lean[1])}}`).join('');

/**
 * The quill and the lines run on one clock, so the nib is always at the end of the ink; between lines it lifts.
 * It leans away from the face at the start of a line, and each stroke of the hand turns it about its nib.
 * Everything inside the drawing is already stilled by the planet's own reduced-motion rule, with the lines
 * written; the bob is outside it.
 */
const CSS = `
.rr-publisher-ready{animation:rr-publisher-bob 5s ease-in-out infinite}
@keyframes rr-publisher-bob{0%,100%{transform:translateY(1.2%)}50%{transform:translateY(-1.2%)}}
.rr-publisher-quill,.rr-publisher-nib,.rr-publisher-hand{transform-box:view-box;transform-origin:${REST[0]}px ${REST[1]}px}
.rr-publisher-published .rr-publisher-quill{transform:translate(2.4px,-1.8px) rotate(8deg)}
.rr-publisher-line{stroke-dasharray:1 2}
.rr-publisher-writing .rr-publisher-nib{animation:rr-publisher-nib 4.2s linear infinite}
@keyframes rr-publisher-nib{0%{${nibAt(LINES[0].from, LINES[0].lean[0])}}${NIB_FRAMES}43%{${nibAt([14.2, 18], 9)}}88%{transform:none}94%{${nibAt([13.4, 18], 10)}}100%{${nibAt(LINES[0].from, LINES[0].lean[0])}}}
.rr-publisher-writing .rr-publisher-hand{animation:rr-publisher-hand .38s ease-in-out infinite alternate}
@keyframes rr-publisher-hand{from{transform:rotate(-2deg)}to{transform:rotate(3deg)}}
${LINES.map(
	({ start, end }, i) => `.rr-publisher-writing .rr-publisher-line-${i}{animation:rr-publisher-line-${i} 4.2s linear infinite}
@keyframes rr-publisher-line-${i}{0%,${start}%{stroke-dashoffset:1;opacity:0}${start + 0.1}%{stroke-dashoffset:1;opacity:1}${end}%,88%{stroke-dashoffset:0;opacity:1}96%,100%{stroke-dashoffset:0;opacity:0}}`
).join('\n')}
.rr-publisher-published .rr-publisher-nib{animation:rr-publisher-lift 1.2s ease-in-out 1 both}
@keyframes rr-publisher-lift{0%{transform:translate(-2.4px,1.8px) rotate(-8deg)}45%{transform:translate(.3px,-.8px) rotate(9deg)}100%{transform:none}}
.rr-publisher-stuck .rr-mascot *{animation:none!important}
.rr-publisher-writing .rr-mascot-s-thinking .rr-mascot-eye{transform:translate(.2px,.5px) scale(1,.85)}
.rr-publisher-writing .rr-mascot-s-thinking .rr-mascot-blush{transform:translate(0,.4px)}
.rr-publisher-writing .rr-mascot-s-thinking .rr-mascot-p-dots{opacity:0}
.rr-publisher-writing .rr-mascot-gaze{animation:rr-publisher-gaze 4.2s linear infinite}
@keyframes rr-publisher-gaze{0%,2%,48%,100%{transform:translateX(-.4px)}38%{transform:translateX(.4px)}74%,88%{transform:translateX(.2px)}}
@media (prefers-reduced-motion:reduce){.rr-publisher{animation:none}}
`;

/** Tilted onto the planet's upper left, clear of what the planet shows at its top right (its star, its question mark). */
const BERET_AT = 'rotate(-20 12 12)';
const BERET_D = 'M8.9 7C7 6.7 6.8 4.6 8.8 3.7C10.6 2.9 13.6 2.9 15.2 3.7C17 4.6 16.8 6.7 15.1 7Q12 5.9 8.9 7Z';
const STEM_D = 'M12 3.1V2';

/** Lying on the desk between the planet and us: the far edge is the shorter one, and the near right corner curls up. */
const SHEET_D = 'M5.2 14.6C9.6 14.2 14.8 15.2 19.8 14.7L22.4 20Q20.2 20 19.8 22.3C14 22.7 8 21 2 21.5Z';
const CURL_D = 'M22.4 20Q21.9 21.9 19.8 22.3Q20.2 20 22.4 20Z';

/** Upright with its nib at 0,0, then leaned out past the planet's cheek. */
const LEAN = 'rotate(35) scale(.94)';
const SHAFT_D = 'M0 0C-.3 -4 .1 -8.6 1.9 -12.6';
const VANE_D = 'M-.1 -5C-1.7 -6.4 -1.4 -10 2.2 -13.4C3 -11.8 2.9 -10.7 2.5 -9.7L1.5 -9.3L2.2 -8.8C2 -7.9 1.7 -7.3 1.4 -6.8L.7 -6.6L1 -6.1Q.6 -5.4 -.1 -5Z';
const NIB_D = 'M0 0L-.5 -1.7H.4Z';

export interface PublisherMascotProps {
	pose: PublisherPose;
	/** The planet's size in px, as AgentMascot takes it; the drawing is as tall, and a little wider for the feather. */
	size?: number;
}

export const PublisherMascot: React.FC<PublisherMascotProps> = ({ pose, size = 140 }) => {
	const { state, loop } = POSES[pose];
	// the planet's own stroke at each size
	const line = size >= 48 ? 1 : 1.35;
	// useId's colons do not belong in a url() reference
	const id = `rr-publisher-${useId().replace(/[^A-Za-z0-9_-]/g, '')}`;
	const width = (size * WIDTH) / 24;
	const onPlanet = (drawing: React.ReactNode) => (
		<g className="rr-mascot-t rr-mascot-pose">
			<g className={`rr-mascot-loop ${loop}`}>
				<g transform={BERET_AT}>{drawing}</g>
			</g>
		</g>
	);
	const quill = (drawing: React.ReactNode) => (
		<g className="rr-mascot-t rr-publisher-quill">
			<g className="rr-publisher-nib">
				<g className="rr-publisher-hand">
					<g transform={`translate(${REST.join(' ')}) ${LEAN}`}>{drawing}</g>
				</g>
			</g>
		</g>
	);
	const all = <rect x="-6" y="-6" width="38" height="36" fill="#fff" stroke="none" />;
	const air = quill(<path d={VANE_D} fill="#000" stroke="#000" strokeWidth={1.9} />);
	return (
		<div className={`rr-publisher rr-publisher-${pose}`} style={{ width, height: size, flexShrink: 0 }} aria-hidden="true">
			<style>{CSS}</style>
			<svg className={`rr-mascot rr-mascot-s-${state}`} style={{ display: 'block', overflow: 'visible' }} width={width} height={size} viewBox={`0 0 ${WIDTH} ${HEIGHT}`} fill="none" stroke="currentColor" strokeWidth={line} strokeLinecap="round" strokeLinejoin="round" focusable="false">
				<defs>
					{/* masks, not fills, so what is in front covers what is behind on any background, with the clear air the ring has */}
					<mask id={`${id}p`} maskUnits="userSpaceOnUse" x="-6" y="-6" width="38" height="36">
						{all}
						{onPlanet(<path d={BERET_D} fill="#000" stroke="none" />)}
						<path d={SHEET_D} fill="#000" stroke="#000" strokeWidth={line + 1.1} />
						{air}
					</mask>
					<mask id={`${id}s`} maskUnits="userSpaceOnUse" x="-6" y="-6" width="38" height="36">
						{all}
						{air}
					</mask>
				</defs>
				<g mask={`url(#${id}p)`}>
					<g transform={`scale(${24 / size})`}>
						<AgentMascot size={size} state={state} />
					</g>
				</g>
				{onPlanet(
					<>
						<path d={BERET_D} fill="currentColor" fillOpacity={0.14} />
						<path d={STEM_D} />
					</>
				)}
				<g mask={`url(#${id}s)`}>
					<path d={SHEET_D} />
					<path d={CURL_D} fill="currentColor" fillOpacity={0.14} />
					{LINES.map(({ from, to }, i) => (
						<path key={i} className={`rr-publisher-line rr-publisher-line-${i}`} pathLength={1} d={`M${from.join(' ')}L${to.join(' ')}`} strokeWidth={line * 0.65} />
					))}
				</g>
				{quill(
					<>
						<path d={VANE_D} fill="currentColor" fillOpacity={0.14} strokeWidth={line * 0.65} />
						<path d={SHAFT_D} strokeWidth={line * 0.65} />
						<path d={NIB_D} fill="currentColor" strokeWidth={line * 0.4} />
					</>
				)}
			</svg>
		</div>
	);
};
