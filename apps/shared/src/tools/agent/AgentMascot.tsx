// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * AgentMascot — the "Ringlet" Agent mascot: a small ringed planet with a face,
 * drawn as a 24-unit line glyph in `currentColor` so it inherits the rail (or
 * any host) color like every other icon. At full size it also wears a soft
 * pink anime blush under the eyes (the one non-monochrome touch).
 *
 * Nine states cover what the agent is doing:
 *
 *   offline   — faded, broken ring, flat eyes; no engine connection (no motion)
 *   idle      — eyes closed, slow breathe; connected, no session open
 *   ready     — awake and smiling, star twinkles nearby (default)
 *   listening — big eyes looking down, small nods; the user is typing
 *   thinking  — head tilt, glancing eyes, thought dots filling in turn
 *   working   — focused eyes, a light travels around the ring
 *   needs-you — raised brows, perk-up hop, bobbing question mark
 *   done      — happy eyes, one hop and a star pop (plays ONCE, ~1.2s)
 *   stuck     — worried brows, wavy mouth, drooping ring, sweat bead
 *
 * Transitions: every part of every state is mounted ONCE and the state is a
 * class on the <svg> (`rr-mascot-s-<state>`). Parts that differ by state fade
 * (opacity) or morph (CSS transform transitions on the eyes, ring tilt, pose
 * and blush), so a state change never snaps. On top of that, a one-shot
 * Web Animations "reaction" plays on the body for the change itself — the
 * big one is entering 'listening': an anticipatory squash, a perk-up with
 * overshoot, a quick blink, a light sweeping the ring and a sparkle pop.
 * Reactions scale with the rendered size (none at rail sizes) and are skipped
 * under `prefers-reduced-motion`, which also limits the CSS to crossfades.
 * The per-state idle loop (sway, nod, ...) is swapped imperatively so the
 * outgoing loop's current pose can be blended out instead of jumping to rest.
 *
 * Styling: one shared stylesheet is injected into document.head once (by
 * element id) at module load, following the TypingIndicator pattern. Every
 * class and keyframe carries the `rr-mascot-` prefix because the rules are
 * document-global. Motion respects `prefers-reduced-motion` (scoped to the
 * mascot's own subtree only).
 *
 * 'done' is a one-shot: after the hop and star pop finish the glyph settles
 * to the 'ready' face and `onDoneSettled` fires. Completion is detected from
 * `animationend` with a timer fallback (reduced motion never fires
 * animationend). Re-entering 'done' replays it.
 */

import React, { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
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
	/**
	 * Draws the glyph this much larger INSIDE the same `size` box, by cropping
	 * the viewBox around the planet's centre. The planet sits in its 24-unit
	 * canvas with margin, so a chrome slot can show it bigger without growing
	 * the slot (and every layout that measures it). The stroke is divided by
	 * the same factor so its rendered weight matches the unzoomed glyph.
	 * Ornaments near the canvas edge (star, question mark) spill outside the
	 * box rather than clip. Defaults to 1.
	 */
	zoom?: number;
	/** Accessible name. When set the glyph is exposed as role="img" with a <title>; otherwise it is aria-hidden. */
	title?: string;
	/** Fired once each time the one-shot 'done' animation finishes. */
	onDoneSettled?: () => void;
}

// =============================================================================
// STYLESHEET INJECTION
// =============================================================================

/** Id of the injected <style>; guarantees a single insertion. */
const STYLE_ID = 'rr-agent-mascot-css';

/** Length of the one-shot 'done' hop + star pop, in ms. Keep in sync with the CSS below. */
const DONE_MS = 1200;

/** Slack added to the timer fallback so a normal animationend wins the race. */
const DONE_FALLBACK_SLACK_MS = 150;

/** Expressive overshoot for perking up (entering an alert state). */
const EASE_PERK = 'cubic-bezier(0.34, 1.56, 0.64, 1)';
/** Calm deceleration for settling back down. */
const EASE_SETTLE = 'cubic-bezier(0.2, 0, 0, 1)';
/** Slow-in for the anticipation before a perk. */
const EASE_ANTICIPATE = 'cubic-bezier(0.5, 0, 0.75, 0)';

/**
 * Blush pink and the deeper hatch strokes over it: the mascot's one fixed
 * colour (no theme token is pink). Where color-mix is supported the
 * stylesheet mixes some `currentColor` in, so the pink comes out lighter on
 * dark themes and deeper on light ones; these raw values are the fallback.
 * Everything else draws in `currentColor`.
 */
const BLUSH = '#ff6f9c';
const BLUSH_HATCH = '#ff3d7f';

/**
 * Ringlet stylesheet. State is a class on the <svg> (`rr-mascot-s-<state>`);
 * parts carry `rr-mascot-p-<part>` and are opacity 0 unless their state shows
 * them. `rr-mascot-t` marks the parts that transition. Reduced motion is
 * scoped to `.rr-mascot` so it never stops another SVG's animation.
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
.rr-mascot-react{transform-box:view-box;transform-origin:12px 18px}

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
.rr-mascot-s-working .rr-mascot-p-ring-light,
.rr-mascot-s-working .rr-mascot-p-m-flat,
.rr-mascot-s-working .rr-mascot-p-b-focus,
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
.rr-mascot-s-working .rr-mascot-p-ring{opacity:.3;transition:opacity .16s ease-out .09s}

.rr-mascot-tilt{transform-box:view-box;transform-origin:12px 12px;transform:rotate(-12deg)}
.rr-mascot-s-listening .rr-mascot-tilt{transform:rotate(-16deg)}
.rr-mascot-s-stuck .rr-mascot-tilt{transform:rotate(10deg)}
.rr-mascot-sweep{opacity:0}

.rr-mascot-eye{transform-box:fill-box;transform-origin:50% 50%}
.rr-mascot-s-offline .rr-mascot-eye,.rr-mascot-s-idle .rr-mascot-eye,.rr-mascot-s-done .rr-mascot-eye{transform:translateY(.2px) scale(1,.1);opacity:0}
.rr-mascot-s-listening .rr-mascot-eye-l{transform:translate(-.1px,.5px) scale(1.23,1.235)}
.rr-mascot-s-listening .rr-mascot-eye-r{transform:translate(.1px,.5px) scale(1.23,1.235)}
.rr-mascot-s-thinking .rr-mascot-eye{transform:translate(.6px,-.7px)}
.rr-mascot-s-working .rr-mascot-eye{transform:translateY(.4px) scale(1.077,.706)}
.rr-mascot-s-needs-you .rr-mascot-eye{transform:translateY(.3px) scale(1.31,1)}
.rr-mascot-lids,.rr-mascot-blinker{transform-box:fill-box;transform-origin:50% 50%}
.rr-mascot-s-ready .rr-mascot-blinker,.rr-mascot-s-listening .rr-mascot-blinker,.rr-mascot-s-needs-you .rr-mascot-blinker,.rr-mascot-s-stuck .rr-mascot-blinker{animation:rr-mascot-blink 5.5s infinite}
@keyframes rr-mascot-blink{0%,93%,100%{transform:scaleY(1)}96%{transform:scaleY(.15)}}

.rr-mascot-blush{transform-box:fill-box;transform-origin:50% 50%;opacity:0}
.rr-mascot-s-idle .rr-mascot-blush{opacity:.6}
.rr-mascot-s-ready .rr-mascot-blush{opacity:.8}
.rr-mascot-s-listening .rr-mascot-blush{opacity:1;transform:translateY(.35px) scale(1.12)}
.rr-mascot-s-thinking .rr-mascot-blush{opacity:.7;transform:translate(.4px,-.4px)}
.rr-mascot-s-working .rr-mascot-blush{opacity:.6;transform:translateY(.2px)}
.rr-mascot-s-needs-you .rr-mascot-blush{opacity:.8;transform:translateY(.2px)}
.rr-mascot-s-done .rr-mascot-blush{opacity:1;transform:translateY(-.1px) scale(1.08)}
.rr-mascot-s-stuck .rr-mascot-blush{opacity:.45}
/* Mixes the ink in where color-mix works; older engines (Chrome < 111, Safari < 16.2) drop these and keep the plain pink stopColor/stroke attributes. */
.rr-mascot-blush-stop{stop-color:color-mix(in srgb,${BLUSH} 74%,currentColor)}
.rr-mascot-hatch{stroke:color-mix(in srgb,${BLUSH_HATCH} 82%,currentColor)}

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

.rr-mascot-star,.rr-mascot-sparkle{transform-box:fill-box;transform-origin:50% 50%}
.rr-mascot-s-ready .rr-mascot-star{animation:rr-mascot-twinkle 3.5s ease-in-out infinite}
@keyframes rr-mascot-twinkle{0%,100%{transform:scale(1) rotate(0);opacity:1}50%{transform:scale(.55) rotate(45deg);opacity:.5}}
.rr-mascot-s-done .rr-mascot-star{animation:rr-mascot-pop-once ${DONE_MS}ms ease-out 1 both}
@keyframes rr-mascot-pop-once{0%{transform:scale(0) rotate(-45deg);opacity:0}40%{transform:scale(1.25) rotate(0);opacity:1}70%,100%{transform:scale(1);opacity:1}}
.rr-mascot-sparkle{opacity:0}
.rr-mascot-s-working .rr-mascot-dash{animation:rr-mascot-dash 1.8s linear infinite}
@keyframes rr-mascot-dash{to{stroke-dashoffset:-100}}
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
`;

/**
 * Injects the mascot stylesheet exactly once.
 *
 * Guarded against non-DOM environments and repeated insertion (repeat mounts
 * and duplicate module copies find the existing element by id and skip).
 */
function injectStyles(): void {
	if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = MASCOT_CSS;
	document.head.appendChild(el);
}

// Inject once at module load (safe no-op outside the DOM). Same reasoning as
// TypingIndicator: render-body injection breaks render purity, and a mount
// effect would start the animations one frame late.
injectStyles();

// =============================================================================
// GEOMETRY
// =============================================================================

/**
 * Below this many rendered px per canvas unit the glyph draws in its compact
 * form: ~36px and under, i.e. every chrome slot. There the mouth, brows and
 * blush are ~1px marks that smear the face into the outline, so they drop
 * out; the body takes a faint tint and the ring a heavier stroke so the
 * silhouette reads as a ringed planet first. Eyes and the state ornaments
 * (star, dots, question mark, sweat, ring light) stay.
 */
const COMPACT_MAX_PX_PER_UNIT = 1.5;

/** Ring stroke relative to the outline stroke in the compact form. */
const COMPACT_RING_WEIGHT = 1.3;

/** Rendered px (size x zoom) at which state-change reactions start, and where they reach full strength. */
const DRAMA_MIN_PX = 28;
const DRAMA_FULL_PX = 100;

/** Lower half of the ring ellipse (untilted): the part that passes IN FRONT of the planet's lower limb. */
const RING_FRONT_D = 'M2.4 12A9.6 2.8 0 0 0 21.6 12';

/** Visible part of the untilted ring; the back half is hidden behind the planet. The tilt is CSS. */
const RING_D = 'M6.452 9.715A9.6 2.8 0 1 0 17.548 9.715';

/** Four-point star path, top-right of the planet. */
const STAR_D = 'M19 3.2Q19.3 4.6 20.7 4.9Q19.3 5.2 19 6.6Q18.7 5.2 17.3 4.9Q18.7 4.6 19 3.2Z';

/** Smaller four-point sparkle, top-left; pops once on entering 'listening'. */
const SPARKLE_D = 'M4.9 4.6Q5.05 5.45 5.9 5.6Q5.05 5.75 4.9 6.6Q4.75 5.75 3.9 5.6Q4.75 5.45 4.9 4.6Z';

/** Blush centres (under and just outside each eye) and the anime hatch strokes over them. */
const BLUSH_L = { x: 9.25, y: 12.1 };
const BLUSH_R = { x: 14.75, y: 12.1 };
const hatch = (x: number, y: number) => [-0.45, 0, 0.45].map((dx) => `M${x + dx - 0.15} ${y + 0.28}L${x + dx + 0.15} ${y - 0.28}`).join('');

// =============================================================================
// MOTION
// =============================================================================

/** The face a state shows; a settled 'done' rests on 'ready'. */
type Shown = AgentMascotState;

/** Idle loop per state, applied to the body. */
const LOOPS: Record<Shown, string> = {
	offline: '',
	idle: 'rr-mascot-breathe',
	ready: 'rr-mascot-sway',
	listening: 'rr-mascot-nod',
	thinking: 'rr-mascot-ponder',
	working: '',
	'needs-you': 'rr-mascot-perk',
	done: 'rr-mascot-hop-once',
	stuck: 'rr-mascot-wobble',
};

/** How long an outgoing loop's pose takes to blend back to rest, in ms. */
const LOOP_BLEND_MS = 380;

/** Delay before the listening sparkle pops, in ms (just past the 90ms part fade-out). */
const SPARKLE_DELAY_MS = 100;

/** Re-entering listening this soon after leaving it (ms) plays a light reaction. */
const RELISTEN_MS = 1000;

/** A one-shot reaction to a state change. */
interface Reaction {
	ms: number;
	body: Keyframe[];
	/** Quick blink-open of the eyes. */
	lids?: boolean;
	/** Sparkle pop beside the planet. */
	sparkle?: boolean;
	/** A light sweeping once along the ring. */
	sweep?: boolean;
}

/** One transform in a fixed function list so keyframes interpolate cleanly. */
const tf = (ty = 0, sx = 1, sy = 1, rot = 0) => `translateY(${ty}px) rotate(${rot}deg) scale(${sx}, ${sy})`;

/**
 * The body reaction for a state change, with amplitudes scaled by `d`
 * (0..1, from the rendered size). Null for changes that need none.
 */
function reactionFor(from: Shown, to: Shown, d: number): Reaction | null {
	if (from === to || to === 'done' || to === 'offline' || (from === 'done' && to === 'ready')) return null;
	if (to === 'listening') {
		// Anticipation (squash down), perk up past rest with overshoot, settle.
		return {
			ms: 560,
			lids: true,
			sparkle: true,
			sweep: true,
			body: [
				{ offset: 0, transform: tf(), easing: EASE_ANTICIPATE },
				{ offset: 0.24, transform: tf(0.35 * d, 1 + 0.05 * d, 1 - 0.07 * d), easing: EASE_PERK },
				{ offset: 0.62, transform: tf(-0.8 * d, 1 - 0.02 * d, 1 + 0.05 * d), easing: EASE_SETTLE },
				{ offset: 1, transform: tf() },
			],
		};
	}
	if (to === 'needs-you') {
		return {
			ms: 520,
			lids: true,
			body: [
				{ offset: 0, transform: tf(), easing: EASE_ANTICIPATE },
				{ offset: 0.25, transform: tf(0.3 * d, 1 + 0.04 * d, 1 - 0.06 * d), easing: EASE_PERK },
				{ offset: 0.6, transform: tf(-1.1 * d, 1 - 0.02 * d, 1 + 0.04 * d), easing: EASE_SETTLE },
				{ offset: 1, transform: tf() },
			],
		};
	}
	if (to === 'stuck') {
		return {
			ms: 480,
			body: [
				{ offset: 0, transform: tf() },
				{ offset: 0.2, transform: tf(0.2 * d, 1, 1, -2.5 * d) },
				{ offset: 0.45, transform: tf(0.2 * d, 1, 1, 2 * d) },
				{ offset: 0.7, transform: tf(0.1 * d, 1, 1, -1 * d) },
				{ offset: 1, transform: tf() },
			],
		};
	}
	if (from === 'listening') {
		// Ease back down gently: a soft sink, no overshoot.
		return {
			ms: 480,
			body: [
				{ offset: 0, transform: tf(), easing: EASE_SETTLE },
				{ offset: 0.4, transform: tf(0.25 * d, 1 + 0.015 * d, 1 - 0.025 * d), easing: EASE_SETTLE },
				{ offset: 1, transform: tf() },
			],
		};
	}
	if (to === 'working') {
		// Dip in and lock on.
		return {
			ms: 420,
			body: [
				{ offset: 0, transform: tf(), easing: EASE_SETTLE },
				{ offset: 0.35, transform: tf(0.3 * d, 1 + 0.02 * d, 1 - 0.03 * d), easing: EASE_SETTLE },
				{ offset: 1, transform: tf() },
			],
		};
	}
	// Default: a small lift and settle (waking up, leaning into a thought, ...).
	return {
		ms: 440,
		body: [
			{ offset: 0, transform: tf(), easing: EASE_SETTLE },
			{ offset: 0.4, transform: tf(-0.35 * d, 1, 1 + 0.015 * d), easing: EASE_SETTLE },
			{ offset: 1, transform: tf() },
		],
	};
}

/** True when the user asked for reduced motion. */
function prefersReducedMotion(): boolean {
	return typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
}

/**
 * Swaps an element's loop class. React never renders this element's class,
 * so the change happens here, where the outgoing animation's current pose can
 * still be read and blended back to rest instead of jumping there.
 */
function setLoop(el: SVGGElement | null, base: string, loop: string, blend: boolean): void {
	if (!el) return;
	const next = loop ? `${base} ${loop}` : base;
	if (el.getAttribute('class') === next) return;
	const from = blend ? getComputedStyle(el).transform : 'none';
	el.setAttribute('class', next);
	if (blend && from && from !== 'none' && typeof el.animate === 'function') {
		el.animate([{ transform: from }, { transform: 'none' }], { duration: LOOP_BLEND_MS, easing: EASE_SETTLE });
	}
}

/** useLayoutEffect in the browser (runs before paint), useEffect elsewhere (no SSR warning). */
const useIsoLayoutEffect = typeof window !== 'undefined' ? useLayoutEffect : useEffect;

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the Ringlet Agent mascot in the given state.
 *
 * @param props - {@link AgentMascotProps}.
 */
export const AgentMascot: React.FC<AgentMascotProps> = ({ state = 'ready', size = 20, zoom = 1, title, onDoneSettled }) => {
	// Derive "entered done" from the prop during render (React's sanctioned
	// prev-prop pattern) so a re-entry replays without a one-frame flash of
	// the settled face.
	const [prevState, setPrevState] = useState<AgentMascotState>(state);
	const [doneRun, setDoneRun] = useState(state === 'done' ? 1 : 0);
	const [settled, setSettled] = useState(false);
	if (state !== prevState) {
		setPrevState(state);
		if (state === 'done') {
			setDoneRun((n) => n + 1);
			setSettled(false);
		}
	}

	// Keep the latest callback without re-arming the timer when it changes identity.
	const onDoneSettledRef = useRef(onDoneSettled);
	onDoneSettledRef.current = onDoneSettled;

	// The run that already settled, so animationend and the timer fire it only once.
	const settledRunRef = useRef(0);

	const settle = useCallback(() => {
		if (settledRunRef.current === doneRun) return;
		settledRunRef.current = doneRun;
		setSettled(true);
		onDoneSettledRef.current?.();
	}, [doneRun]);

	const playingDone = state === 'done' && !settled;

	// Timer fallback: reduced motion (and some hidden-tab cases) never fire animationend.
	useEffect(() => {
		if (!playingDone) return undefined;
		const t = setTimeout(settle, DONE_MS + DONE_FALLBACK_SLACK_MS);
		return () => clearTimeout(t);
	}, [playingDone, settle]);

	const onStarAnimationEnd = useCallback(
		(e: React.AnimationEvent<SVGPathElement>) => {
			if (e.animationName === 'rr-mascot-pop-once') settle();
		},
		[settle]
	);

	// A settled 'done' rests on the 'ready' face.
	const shown: Shown = state === 'done' && !playingDone ? 'ready' : state;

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
	// How much the state-change reactions move: none at chrome sizes, full on the big welcome glyph.
	const drama = Math.min(1, Math.max(0, (renderedPx - DRAMA_MIN_PX) / (DRAMA_FULL_PX - DRAMA_MIN_PX)));
	const dramaRef = useRef(drama);
	dramaRef.current = drama;

	// useId output carries ':' (and '«»' in newer React); keep the url() reference plain.
	const uid = 'rr-mascot-' + useId().replace(/[^A-Za-z0-9_-]/g, '');
	const maskId = `${uid}m`;
	const blushId = `${uid}b`;

	const loopRef = useRef<SVGGElement>(null);
	const gazeRef = useRef<SVGGElement>(null);
	const reactRef = useRef<SVGGElement>(null);
	const lidsRef = useRef<SVGGElement>(null);
	const sparkleRef = useRef<SVGPathElement>(null);
	const sweepRef = useRef<SVGPathElement>(null);
	const prevShownRef = useRef<Shown | null>(null);
	// When listening was last entered and left, so a stray keystroke (type, then delete) stays light.
	const listeningAtRef = useRef({ entered: -Infinity, left: -Infinity });

	// Per state change: swap the idle loops (blending the old pose out) and play the reaction.
	useIsoLayoutEffect(() => {
		const prev = prevShownRef.current;
		prevShownRef.current = shown;
		const reduce = prefersReducedMotion();
		const blend = prev !== null && !reduce;
		setLoop(loopRef.current, 'rr-mascot-loop', LOOPS[shown], blend);
		setLoop(gazeRef.current, 'rr-mascot-gaze', shown === 'thinking' ? 'rr-mascot-glance' : '', blend);
		const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
		const seen = listeningAtRef.current;
		// Re-entering listening within RELISTEN_MS of leaving it gets a small nod, not the full perk.
		const relisten = shown === 'listening' && now - seen.left < RELISTEN_MS;
		// Leaving a listening that lasted under RELISTEN_MS / 2 skips the settle bob (the CSS still eases back).
		const blip = prev === 'listening' && now - seen.entered < RELISTEN_MS / 2;
		if (shown === 'listening') seen.entered = now;
		if (prev === 'listening') seen.left = now;
		const d = dramaRef.current;
		if (prev === null || !blend || d <= 0 || blip) return;
		const r = reactionFor(prev, shown, relisten ? d * 0.35 : d);
		if (!r) return;
		if (relisten) {
			r.ms = 360;
			r.lids = r.sparkle = r.sweep = false;
		}
		const play = (el: Element | null, kf: Keyframe[], ms: number, easing = 'linear', delay = 0) => {
			if (el && typeof (el as SVGElement).animate === 'function') (el as SVGElement).animate(kf, { duration: ms, easing, delay });
		};
		play(reactRef.current, r.body, r.ms);
		if (r.lids) {
			play(lidsRef.current, [{ transform: 'scaleY(1)' }, { offset: 0.2, transform: 'scaleY(0.15)', easing: EASE_PERK }, { offset: 0.6, transform: 'scaleY(1)' }, { transform: 'scaleY(1)' }], 380);
		}
		if (r.sparkle) {
			play(
				sparkleRef.current,
				[
					{ transform: 'scale(0) rotate(-45deg)', opacity: 0, easing: EASE_PERK },
					{ offset: 0.35, transform: 'scale(1.25) rotate(0deg)', opacity: 1 },
					{ offset: 0.65, transform: 'scale(1) rotate(15deg)', opacity: 1, easing: EASE_ANTICIPATE },
					{ transform: 'scale(0) rotate(45deg)', opacity: 0 },
				],
				600,
				'linear',
				// After the ready star has faded out (.rr-mascot-p fades in 90ms), so two stars never show at once.
				SPARKLE_DELAY_MS
			);
		}
		if (r.sweep) {
			play(
				sweepRef.current,
				[
					{ strokeDashoffset: 0, opacity: 0 },
					{ offset: 0.25, opacity: 0.9 },
					{ strokeDashoffset: -100, opacity: 0 },
				],
				700,
				'ease-out'
			);
		}
	}, [shown]);

	const labelled = !!title;
	const svgClass = `rr-mascot rr-mascot-s-${shown}${compact ? ' rr-mascot-compact' : ''}`;
	const eye = (side: 'l' | 'r', cx: number) => (
		<g className={`rr-mascot-t rr-mascot-eye rr-mascot-eye-${side}`}>
			<ellipse className="rr-mascot-blinker" cx={cx} cy="10.6" rx="0.65" ry="0.85" />
		</g>
	);
	const blush = ({ x, y }: { x: number; y: number }) => (
		<>
			<ellipse cx={x} cy={y} rx="1.05" ry="0.55" fill={`url(#${blushId})`} stroke="none" />
			<path className="rr-mascot-hatch" d={hatch(x, y)} stroke={BLUSH_HATCH} strokeWidth={0.16} />
		</>
	);
	return (
		<svg xmlns="http://www.w3.org/2000/svg" {...(labelled ? { role: 'img' } : { 'aria-hidden': true })} focusable="false" width={size} height={size} viewBox={`${origin} ${origin} ${span} ${span}`} overflow={zoom > 1 ? 'visible' : undefined} className={svgClass} style={compact ? ({ '--rr-mascot-ring-w': `${ringWidth}px` } as React.CSSProperties) : undefined} fill="none" stroke="currentColor" strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round">
			{labelled && <title>{title}</title>}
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
					<stop className="rr-mascot-blush-stop" offset="0" stopColor={BLUSH} stopOpacity="1" />
					<stop className="rr-mascot-blush-stop" offset="0.55" stopColor={BLUSH} stopOpacity="0.85" />
					<stop className="rr-mascot-blush-stop" offset="1" stopColor={BLUSH} stopOpacity="0" />
				</radialGradient>
			</defs>
			<g className="rr-mascot-t rr-mascot-root">
				<g className="rr-mascot-t rr-mascot-pose">
					<g ref={reactRef} className="rr-mascot-react">
						<g ref={loopRef}>
							<circle className="rr-mascot-body" cx="12" cy="12" r="6" mask={`url(#${maskId})`} />
							<g className="rr-mascot-t rr-mascot-tilt">
								<path className="rr-mascot-ring rr-mascot-p rr-mascot-p-ring" d={RING_D} />
								<path className="rr-mascot-ring rr-mascot-p rr-mascot-p-ring-dashed" pathLength={100} strokeDasharray="5 7" d={RING_D} />
								<path className="rr-mascot-ring rr-mascot-p rr-mascot-p-ring-light rr-mascot-dash" pathLength={100} strokeDasharray="22 78" d={RING_D} />
								<path ref={sweepRef} className="rr-mascot-detail rr-mascot-sweep" pathLength={100} strokeDasharray="10 90" d={RING_D} strokeWidth={strokeWidth * 1.3} />
							</g>
							<g className="rr-mascot-detail rr-mascot-t rr-mascot-blush">
								{blush(BLUSH_L)}
								{blush(BLUSH_R)}
							</g>
							<g ref={gazeRef}>
								<g ref={lidsRef} className="rr-mascot-lids" fill="currentColor" stroke="none">
									{eye('l', 10.2)}
									{eye('r', 13.8)}
								</g>
							</g>
							<path className="rr-mascot-p rr-mascot-p-v-closed" d="M9.5 10.4Q10.2 11.3 10.9 10.4M13.1 10.4Q13.8 11.3 14.5 10.4" />
							<path className="rr-mascot-p rr-mascot-p-v-happy" d="M9.5 10.9Q10.2 9.9 10.9 10.9M13.1 10.9Q13.8 9.9 14.5 10.9" />
							<path className="rr-mascot-p rr-mascot-p-v-flat" d="M9.6 10.8H10.8M13.2 10.8H14.4" />
							<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-smile" d="M11 12.5Q12 13.3 13 12.5" />
							<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-small" d="M11.3 12.7Q12 13.1 12.7 12.7" />
							<circle className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-o" cx="12" cy="13.2" r="0.45" />
							<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-hmm" d="M11.6 12.9H13" />
							<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-flat" d="M11.4 12.95H12.6" />
							<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-grin" d="M10.7 12.4Q12 13.6 13.3 12.4" />
							<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-m-wavy" d="M10.8 13Q11.4 12.5 12 13T13.2 13" />
							<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-b-focus" d="M9.4 9.4L10.9 9.7M14.6 9.4L13.1 9.7" />
							<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-b-raised" d="M9.3 8.9Q10.2 8.3 11.1 8.9M12.9 8.9Q13.8 8.3 14.7 8.9" />
							<path className="rr-mascot-detail rr-mascot-p rr-mascot-p-b-worried" d="M9.2 9.2L10.9 8.6M14.8 9.2L13.1 8.6" />
						</g>
					</g>
				</g>
				{/* Ornaments sit outside the body so its loops don't carry them. */}
				<g className="rr-mascot-p rr-mascot-p-star">
					<path key={doneRun} className="rr-mascot-star" d={STAR_D} fill="currentColor" onAnimationEnd={onStarAnimationEnd} />
				</g>
				<path ref={sparkleRef} className="rr-mascot-detail rr-mascot-sparkle" d={SPARKLE_D} fill="currentColor" />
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
