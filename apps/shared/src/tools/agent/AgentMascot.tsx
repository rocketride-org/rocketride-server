// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * AgentMascot: the "Ringlet" agent glyph, a ringed planet with a face drawn in
 * `currentColor` on a 24-unit canvas (with a soft blush at full size).
 *
 * Every part of every state is mounted once and the state is a class on the
 * <svg> (`rr-mascot-s-<state>`), so parts fade or morph between states, and
 * each state has its own CSS loop. Reduced motion limits all of it to
 * crossfades. 'done' plays its hop and star once; the status store turns it
 * back to 'ready' (agentStatus DONE_HOLD_MS).
 */

import React, { useId } from 'react';
import type { AgentMascotState } from '../../modules/agent/agentStatus';

// =============================================================================
// TYPES
// =============================================================================

/** Everything the agent can be doing, as shown by the mascot. Defined once by the status store. */
export type { AgentMascotState };

/** Props for {@link AgentMascot}. */
export interface AgentMascotProps {
	/** Which state to show. Defaults to 'ready'. */
	state?: AgentMascotState;
	/** Square size in px (the rail standard is 20). */
	size?: number;
	/** Draws the glyph this much larger inside the same box by cropping the viewBox around the planet; edge ornaments spill out. Defaults to 1. */
	zoom?: number;
	/** Draws the pose with no loops, blink or transitions (history rows): the reduced-motion rule, always on. */
	still?: boolean;
}

// =============================================================================
// STYLESHEET INJECTION
// =============================================================================

/** Id of the injected <style>; guarantees a single insertion. */
const STYLE_ID = 'rr-agent-mascot-css';

/** Length of the one-shot 'done' hop + star pop, in ms. Keep in sync with the CSS below. */
const DONE_MS = 1200;

/** Expressive overshoot for perking up (entering an alert state). */
const EASE_PERK = 'cubic-bezier(0.34, 1.56, 0.64, 1)';
/** Calm deceleration for settling back down. */
const EASE_SETTLE = 'cubic-bezier(0.2, 0, 0, 1)';

/**
 * Document-global, hence the `rr-mascot-` prefix. Parts (`rr-mascot-p-<part>`) are hidden unless their state
 * shows them; `rr-mascot-t` parts transition. Reduced motion is scoped to `.rr-mascot`.
 */
const MASCOT_CSS = `
.rr-mascot{--rr-mascot-perk:${EASE_PERK};--rr-mascot-settle:${EASE_SETTLE}}
.rr-mascot-t{transition:transform .46s var(--rr-mascot-settle),opacity .26s ease}
.rr-mascot-s-listening .rr-mascot-t,.rr-mascot-s-needs-you .rr-mascot-t{transition-timing-function:var(--rr-mascot-perk),ease}
.rr-mascot-compact .rr-mascot-t{transition-timing-function:var(--rr-mascot-settle),ease}

.rr-mascot-s-offline .rr-mascot-root{opacity:.45}
.rr-mascot-pose{transform-box:view-box;transform-origin:12px 18px}
.rr-mascot-s-idle .rr-mascot-pose{transform:translateY(.25px) scale(.97)}
.rr-mascot-s-listening .rr-mascot-pose{transform:scale(1.035)}
.rr-mascot-s-thinking .rr-mascot-pose{transform:rotate(3deg)}

.rr-mascot-p{opacity:0;transition:opacity .09s ease-out}
.rr-mascot-s-offline .rr-mascot-p-ring-dashed,
.rr-mascot-s-offline .rr-mascot-p-v-flat,
.rr-mascot-s-idle .rr-mascot-p-ring,
.rr-mascot-s-idle .rr-mascot-p-v-closed,
.rr-mascot-s-idle .rr-mascot-p-m-small,
.rr-mascot-s-ready .rr-mascot-p-ring,
.rr-mascot-s-ready .rr-mascot-p-m-smile,
.rr-mascot-s-ready .rr-mascot-p-star,
.rr-mascot-s-listening .rr-mascot-p-ring,
.rr-mascot-s-listening .rr-mascot-p-m-o,
.rr-mascot-s-thinking .rr-mascot-p-ring,
.rr-mascot-s-thinking .rr-mascot-p-m-hmm,
.rr-mascot-s-thinking .rr-mascot-p-dots,
.rr-mascot-s-needs-you .rr-mascot-p-ring,
.rr-mascot-s-needs-you .rr-mascot-p-m-flat,
.rr-mascot-s-needs-you .rr-mascot-p-b-raised,
.rr-mascot-s-needs-you .rr-mascot-p-ask,
.rr-mascot-s-done .rr-mascot-p-ring,
.rr-mascot-s-done .rr-mascot-p-v-happy,
.rr-mascot-s-done .rr-mascot-p-m-grin,
.rr-mascot-s-done .rr-mascot-p-star,
.rr-mascot-s-stuck .rr-mascot-p-ring,
.rr-mascot-s-stuck .rr-mascot-p-m-wavy,
.rr-mascot-s-stuck .rr-mascot-p-b-worried,
.rr-mascot-s-stuck .rr-mascot-p-sweat{opacity:1;transition:opacity .16s ease-out .09s}

.rr-mascot-tilt{transform-box:view-box;transform-origin:12px 12px;transform:rotate(-12deg)}
.rr-mascot-s-listening .rr-mascot-tilt{transform:rotate(-16deg)}
.rr-mascot-s-stuck .rr-mascot-tilt{transform:rotate(10deg)}

.rr-mascot-eye{transform-box:fill-box;transform-origin:50% 50%}
.rr-mascot-s-offline .rr-mascot-eye,.rr-mascot-s-idle .rr-mascot-eye,.rr-mascot-s-done .rr-mascot-eye{transform:translateY(.2px) scale(1,.1);opacity:0}
.rr-mascot-s-listening .rr-mascot-eye-l{transform:translate(-.1px,.5px) scale(1.23,1.235)}
.rr-mascot-s-listening .rr-mascot-eye-r{transform:translate(.1px,.5px) scale(1.23,1.235)}
.rr-mascot-s-thinking .rr-mascot-eye{transform:translate(.6px,-.7px)}
.rr-mascot-s-needs-you .rr-mascot-eye{transform:translateY(.3px) scale(1.31,1)}
.rr-mascot-lids,.rr-mascot-blinker{transform-box:fill-box;transform-origin:50% 50%}
.rr-mascot-s-ready .rr-mascot-blinker,.rr-mascot-s-listening .rr-mascot-blinker,.rr-mascot-s-needs-you .rr-mascot-blinker,.rr-mascot-s-stuck .rr-mascot-blinker{animation:rr-mascot-blink 5.5s infinite}
@keyframes rr-mascot-blink{0%,93%,100%{transform:scaleY(1)}96%{transform:scaleY(.15)}}

.rr-mascot-blush{transform-box:fill-box;transform-origin:50% 50%;opacity:0}
.rr-mascot-s-idle .rr-mascot-blush{opacity:.6}
.rr-mascot-s-ready .rr-mascot-blush{opacity:.8}
.rr-mascot-s-listening .rr-mascot-blush{opacity:1;transform:translateY(.35px) scale(1.12)}
.rr-mascot-s-thinking .rr-mascot-blush{opacity:.7;transform:translate(.4px,-.4px)}
.rr-mascot-s-needs-you .rr-mascot-blush{opacity:.8;transform:translateY(.2px)}
.rr-mascot-s-done .rr-mascot-blush{opacity:1;transform:translateY(-.1px) scale(1.08)}
.rr-mascot-s-stuck .rr-mascot-blush{opacity:.45}

.rr-mascot-loop{transform-box:view-box;transform-origin:12px 15px}
.rr-mascot-sway{animation:rr-mascot-sway 6.5s ease-in-out infinite}
@keyframes rr-mascot-sway{0%,100%{transform:rotate(0)}25%{transform:rotate(-4deg)}75%{transform:rotate(4deg)}}
.rr-mascot-breathe{animation:rr-mascot-breathe 6s ease-in-out infinite}
@keyframes rr-mascot-breathe{0%,100%{transform:scale(1)}50%{transform:scale(1.035)}}
.rr-mascot-nod{animation:rr-mascot-nod 3.2s ease-in-out infinite}
@keyframes rr-mascot-nod{0%,45%,100%{transform:translateY(0)}10%,30%{transform:translateY(0.6px)}20%{transform:translateY(0)}}
.rr-mascot-ponder{animation:rr-mascot-ponder 5s ease-in-out infinite}
@keyframes rr-mascot-ponder{0%,100%{transform:rotate(0)}50%{transform:rotate(4deg)}}
.rr-mascot-perk{animation:rr-mascot-perk 2.6s ease-in-out infinite}
@keyframes rr-mascot-perk{0%,35%,100%{transform:translateY(0)}12%{transform:translateY(-0.9px)}24%{transform:translateY(0)}}
.rr-mascot-wobble{animation:rr-mascot-wobble 3s ease-in-out infinite}
@keyframes rr-mascot-wobble{0%,100%{transform:rotate(0)}25%{transform:rotate(-2deg)}75%{transform:rotate(2deg)}}
.rr-mascot-hop-once{animation:rr-mascot-hop-once ${DONE_MS}ms ease-in-out 1 both}
@keyframes rr-mascot-hop-once{0%,80%,100%{transform:translateY(0)}35%{transform:translateY(-1px)}}
.rr-mascot-gaze{transform-box:view-box}
.rr-mascot-glance{animation:rr-mascot-glance 5s ease-in-out infinite}
@keyframes rr-mascot-glance{0%,100%{transform:translate(0,0)}45%,60%{transform:translate(-0.8px,-0.2px)}}

.rr-mascot-star{transform-box:fill-box;transform-origin:50% 50%}
.rr-mascot-s-ready .rr-mascot-star{animation:rr-mascot-twinkle 3.5s ease-in-out infinite}
@keyframes rr-mascot-twinkle{0%,100%{transform:scale(1) rotate(0);opacity:1}50%{transform:scale(.55) rotate(45deg);opacity:.5}}
.rr-mascot-s-done .rr-mascot-star{animation:rr-mascot-pop-once ${DONE_MS}ms ease-out 1 both}
@keyframes rr-mascot-pop-once{0%{transform:scale(0) rotate(-45deg);opacity:0}40%{transform:scale(1.25) rotate(0);opacity:1}70%,100%{transform:scale(1);opacity:1}}
.rr-mascot-dot{transform-box:fill-box;transform-origin:50% 50%;opacity:.2}
.rr-mascot-s-thinking .rr-mascot-dot{animation:rr-mascot-dot 2.4s ease-in-out infinite}
.rr-mascot-s-thinking .rr-mascot-d2{animation-delay:.4s}.rr-mascot-s-thinking .rr-mascot-d3{animation-delay:.8s}
@keyframes rr-mascot-dot{0%,100%{opacity:.2;transform:scale(.7)}30%,55%{opacity:1;transform:scale(1)}}
.rr-mascot-ask{transform-box:fill-box;transform-origin:50% 100%}
.rr-mascot-s-needs-you .rr-mascot-ask{animation:rr-mascot-ask 2.6s ease-in-out infinite}
@keyframes rr-mascot-ask{0%,100%{transform:translateY(0) rotate(0)}50%{transform:translateY(-0.6px) rotate(8deg)}}
.rr-mascot-sweat{transform-box:fill-box}
.rr-mascot-s-stuck .rr-mascot-sweat{animation:rr-mascot-sweat 3s ease-in infinite}
@keyframes rr-mascot-sweat{0%{transform:translateY(-0.6px);opacity:0}20%,75%{opacity:1}100%{transform:translateY(1.2px);opacity:0}}

.rr-mascot-compact .rr-mascot-detail{display:none}
.rr-mascot-compact .rr-mascot-body{fill:currentColor;fill-opacity:.16}
.rr-mascot-compact .rr-mascot-ring{stroke-width:var(--rr-mascot-ring-w)}
@media (prefers-reduced-motion: reduce){
.rr-mascot *{animation:none!important;transition-property:opacity!important}
.rr-mascot-dot{opacity:1}
}
.rr-mascot-still,.rr-mascot-still *{animation:none!important;transition:none!important}
.rr-mascot-still .rr-mascot-dot{opacity:1}
`;

/** Injects the stylesheet once (found by id, so duplicate module copies skip it); a no-op outside the DOM. */
function injectStyles(): void {
	if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = MASCOT_CSS;
	document.head.appendChild(el);
}

// At module load, as TypingIndicator does: not in render (purity) and not in an effect (one frame late).
injectStyles();

// =============================================================================
// GEOMETRY
// =============================================================================

/** Below this many rendered px per unit (~36px, every chrome slot) the compact form drops mouth, brows and blush, tints the body and thickens the ring. */
const COMPACT_MAX_PX_PER_UNIT = 1.5;

/** Ring stroke relative to the outline stroke in the compact form. */
const COMPACT_RING_WEIGHT = 1.3;

/** Lower half of the ring ellipse (untilted): the part that passes IN FRONT of the planet's lower limb. */
export const RING_FRONT_D = 'M2.4 12A9.6 2.8 0 0 0 21.6 12';

/** Visible part of the untilted ring; the back half is hidden behind the planet. The tilt is CSS. */
export const RING_D = 'M6.452 9.715A9.6 2.8 0 1 0 17.548 9.715';

/** Four-point star path, top-right of the planet. */
export const STAR_D = 'M19 3.2Q19.3 4.6 20.7 4.9Q19.3 5.2 19 6.6Q18.7 5.2 17.3 4.9Q18.7 4.6 19 3.2Z';

/** Blush centres (under and just outside each eye) and the anime hatch strokes over them. */
export const BLUSH_L = { x: 9.25, y: 12.1 };
export const BLUSH_R = { x: 14.75, y: 12.1 };
export const hatch = (x: number, y: number) => [-0.45, 0, 0.45].map((dx) => `M${x + dx - 0.15} ${y + 0.28}L${x + dx + 0.15} ${y - 0.28}`).join('');

/** The open eyes, the happy ones, and the mouths a still drawing of him also uses (Builder's app covers). */
export const EYES = { left: 10.2, right: 13.8, y: 10.6, rx: 0.65, ry: 0.85 };
export const HAPPY_EYES_D = 'M9.5 10.9Q10.2 9.9 10.9 10.9M13.1 10.9Q13.8 9.9 14.5 10.9';
export const MOUTHS_D = { smile: 'M11 12.5Q12 13.3 13 12.5', small: 'M11.3 12.7Q12 13.1 12.7 12.7', grin: 'M10.7 12.4Q12 13.6 13.3 12.4' };

// =============================================================================
// MOTION
// =============================================================================

/** Idle loop per state, applied to the body. */
const LOOPS: Record<AgentMascotState, string> = {
	offline: '',
	idle: 'rr-mascot-breathe',
	ready: 'rr-mascot-sway',
	listening: 'rr-mascot-nod',
	thinking: 'rr-mascot-ponder',
	'needs-you': 'rr-mascot-perk',
	done: 'rr-mascot-hop-once',
	stuck: 'rr-mascot-wobble',
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the Ringlet Agent mascot in the given state.
 *
 * @param props - {@link AgentMascotProps}.
 */
export const AgentMascot: React.FC<AgentMascotProps> = ({ state = 'ready', size = 20, zoom = 1, still = false }) => {
	// The visible window of the 24-unit canvas, centred on the planet (12,12).
	const span = 24 / zoom;
	const origin = 12 - span / 2;
	const renderedPx = size * zoom;
	const pxPerUnit = renderedPx / 24;
	const compact = pxPerUnit < COMPACT_MAX_PX_PER_UNIT;
	const strokeWidth = (size >= 48 ? 1 : 1.35) / zoom;
	const ringWidth = compact ? strokeWidth * COMPACT_RING_WEIGHT : strokeWidth;
	// Clear air either side of the ring where it crosses the planet's limb:
	// about one rendered pixel, never less than 0.6 units at large sizes.
	const knockout = ringWidth + 2 * Math.max(0.6, 1 / pxPerUnit);

	// useId output carries ':' (and '«»' in newer React); keep the url() reference plain.
	const uid = 'rr-mascot-' + useId().replace(/[^A-Za-z0-9_-]/g, '');
	const maskId = `${uid}m`;
	const blushId = `${uid}b`;

	const svgClass = `rr-mascot rr-mascot-s-${state}${compact ? ' rr-mascot-compact' : ''}${still ? ' rr-mascot-still' : ''}`;
	const eye = (side: 'l' | 'r', cx: number) => (
		<g className={`rr-mascot-t rr-mascot-eye rr-mascot-eye-${side}`}>
			<ellipse className="rr-mascot-blinker" cx={cx} cy={EYES.y} rx={EYES.rx} ry={EYES.ry} />
		</g>
	);
	const blush = ({ x, y }: { x: number; y: number }) => (
		<>
			<ellipse cx={x} cy={y} rx="1.05" ry="0.55" fill={`url(#${blushId})`} stroke="none" />
			<path d={hatch(x, y)} stroke="currentColor" strokeOpacity={0.5} strokeWidth={0.16} />
		</>
	);
	return (
		<svg xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false" width={size} height={size} viewBox={`${origin} ${origin} ${span} ${span}`} overflow={zoom > 1 ? 'visible' : undefined} className={svgClass} style={compact ? ({ '--rr-mascot-ring-w': `${ringWidth}px` } as React.CSSProperties) : undefined} fill="none" stroke="currentColor" strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round">
			<defs>
				{/* The planet outline is knocked out where the ring crosses in front of it, so the
				    ring reads as passing in front rather than as a line drawn through a circle. The
				    knockout sits in the same CSS tilt group as the ring, so it follows every tilt. */}
				<mask id={maskId} maskUnits="userSpaceOnUse" x="-6" y="-6" width="36" height="36">
					<rect x="-6" y="-6" width="36" height="36" fill="#fff" stroke="none" />
					<g className="rr-mascot-t rr-mascot-tilt">
						<path d={RING_FRONT_D} stroke="#000" strokeWidth={knockout} strokeLinecap="butt" />
					</g>
				</mask>
				<radialGradient id={blushId}>
					{/* ink by default; a host may tint the blush by setting --rr-mascot-blush (and its two strengths) */}
					<stop offset="0" style={{ stopColor: 'var(--rr-mascot-blush, currentColor)', stopOpacity: 'var(--rr-mascot-blush-core, 0.35)' }} />
					<stop offset="0.55" style={{ stopColor: 'var(--rr-mascot-blush, currentColor)', stopOpacity: 'var(--rr-mascot-blush-mid, 0.25)' }} />
					<stop offset="1" style={{ stopColor: 'var(--rr-mascot-blush, currentColor)', stopOpacity: 0 }} />
				</radialGradient>
			</defs>
			<g className="rr-mascot-t rr-mascot-root">
				<g className="rr-mascot-t rr-mascot-pose">
					<g className={`rr-mascot-loop${still ? '' : ` ${LOOPS[state]}`}`}>
						<circle className="rr-mascot-body" cx="12" cy="12" r="6" mask={`url(#${maskId})`} />
						<g className="rr-mascot-t rr-mascot-tilt">
							<path className="rr-mascot-ring rr-mascot-p rr-mascot-p-ring" d={RING_D} />
							<path className="rr-mascot-ring rr-mascot-p rr-mascot-p-ring-dashed" pathLength={100} strokeDasharray="5 7" d={RING_D} />
						</g>
						<g className="rr-mascot-detail rr-mascot-t rr-mascot-blush">
							{blush(BLUSH_L)}
							{blush(BLUSH_R)}
						</g>
						<g className={`rr-mascot-gaze${state === 'thinking' && !still ? ' rr-mascot-glance' : ''}`}>
							<g className="rr-mascot-lids" fill="currentColor" stroke="none">
								{eye('l', EYES.left)}
								{eye('r', EYES.right)}
							</g>
						</g>
						<path className="rr-mascot-p rr-mascot-p-v-closed" d="M9.5 10.4Q10.2 11.3 10.9 10.4M13.1 10.4Q13.8 11.3 14.5 10.4" />
						<path className="rr-mascot-p rr-mascot-p-v-happy" d={HAPPY_EYES_D} />
						<path className="rr-mascot-p rr-mascot-p-v-flat" d="M9.6 10.8H10.8M13.2 10.8H14.4" />
						<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-smile" d={MOUTHS_D.smile} />
						<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-small" d={MOUTHS_D.small} />
						<circle className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-o" cx="12" cy="13.2" r="0.45" />
						<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-hmm" d="M11.6 12.9H13" />
						<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-flat" d="M11.4 12.95H12.6" />
						<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-grin" d={MOUTHS_D.grin} />
						<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-wavy" d="M10.8 13Q11.4 12.5 12 13T13.2 13" />
						<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-b-raised" d="M9.3 8.9Q10.2 8.3 11.1 8.9M12.9 8.9Q13.8 8.3 14.7 8.9" />
						<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-b-worried" d="M9.2 9.2L10.9 8.6M14.8 9.2L13.1 8.6" />
					</g>
				</g>
				{/* Ornaments sit outside the body so its loops don't carry them. */}
				<g className="rr-mascot-p rr-mascot-p-star">
					<path className="rr-mascot-star" d={STAR_D} fill="currentColor" />
				</g>
				<g className="rr-mascot-p rr-mascot-p-dots" fill="currentColor" stroke="none">
					<circle className="rr-mascot-dot" cx="17.6" cy="6.1" r="0.6" />
					<circle className="rr-mascot-dot rr-mascot-d2" cx="19.2" cy="4.3" r="0.8" />
					<circle className="rr-mascot-dot rr-mascot-d3" cx="20.8" cy="2.4" r="1" />
				</g>
				<g className="rr-mascot-p rr-mascot-p-ask">
					<g className="rr-mascot-ask">
						<path d="M18.1 3.9Q18.3 2.4 19.6 2.4Q20.9 2.4 20.9 3.7Q20.9 4.6 20 5Q19.5 5.3 19.5 6" />
						<circle cx="19.5" cy="7.5" r="0.55" fill="currentColor" stroke="none" />
					</g>
				</g>
				<g className="rr-mascot-p rr-mascot-p-sweat">
					<path className="rr-mascot-sweat" d="M18.4 4.8Q19.6 6.4 19.6 7.1A1.2 1.2 0 0 1 17.2 7.1Q17.2 6.4 18.4 4.8Z" />
				</g>
			</g>
		</svg>
	);
};

export default AgentMascot;
