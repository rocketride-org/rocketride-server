// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The agent's planet dressed for the kind of model being chosen: plain for coding, a painter for image, a DJ for
 * audio, a film director for video. The planet is the shared drawing, nested once in this one; every costume is
 * always mounted around it and the kind is a class on the <svg>, so a change of kind is CSS transitions from
 * wherever each part is now: it can be interrupted at any point, and no timer runs.
 */

import React, { useId, useLayoutEffect, useRef } from 'react';
import { AgentMascot } from 'shared/tools/agent/AgentMascot';
import type { AgentMascotState } from 'shared/modules/agent/agentStatus';
import type { ModelKind } from 'shared/tools/agent/ModelPanel';

/** The planet's 24-unit canvas, carried on below it for what stands in front. */
const HEIGHT = 30;

/** The planet's lines are drawn at the weight the start screen's mascot has (AgentMascot's zoom). */
const ZOOM = 1.25;

/** The loop AgentMascot plays in each state (its LOOPS): what the planet wears plays the same one, so it never slides off. */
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

type Costume = Exclude<ModelKind, 'coding'>;

// =============================================================================
// THE RING, HIS ARMS
// =============================================================================

const RING_TILT = 'rotate(-12 12 12)';
/** The near side of the planet's ring, untilted: what is held at an end of the ring is held under it. */
const RING_FRONT_D = 'M2.4 12A9.6 2.8 0 0 0 21.6 12';

type Point = [x: number, y: number];
const rad = (deg: number): number => (deg * Math.PI) / 180;
const turned = ([x, y]: Point, about: Point, deg: number): Point => {
	const [dx, dy, t] = [x - about[0], y - about[1], rad(deg)];
	return [about[0] + dx * Math.cos(t) - dy * Math.sin(t), about[1] + dx * Math.sin(t) + dy * Math.cos(t)];
};
/** A point of the ring: 0 is its right end, 90 the middle of its near side, 180 its left end. */
const ringAt = (deg: number): Point => turned([12 + 9.6 * Math.cos(rad(deg)), 12 + 2.8 * Math.sin(rad(deg))], [12, 12], -12);

// =============================================================================
// PAINTER
// =============================================================================

const circle = (x: number, y: number, r: number): string => `M${x - r} ${y}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0 ${-2 * r} 0Z`;
/** The palette hangs on the ring's left end, which comes up through its thumb hole. */
const PALETTE_D = 'M.8 19.8C4 20.8 7.1 19 7.3 16.4C7.4 14.7 6.4 14.4 5.6 13.7C4.8 13 4.9 11.9 3.9 11.1C2.4 10 -1.8 10.7 -3.2 12.9C-4.7 15.4 -2.6 18.7 .8 19.8Z';
const THUMB_D = circle(2.3, 14, 1.45);
const DABS_D = circle(4.7, 17, 0.8) + circle(1.7, 17.9, 0.95) + circle(-1.1, 16.3, 0.85) + circle(-1.2, 13.4, 0.7);
const CANVAS_D = 'M18.2 15.2L27.3 14.8L27.7 25.2L18.6 25.6Z';
const EASEL_D = 'M22.8 13.6V14.9M20.6 25.6L19.4 29.2M25.6 25.4L27 29';
/** Its tip at 0,0 and the handle below it; the wet end is solid. */
const BRUSH_D = 'M0 0C1.4 1.1 1.5 2.6 .8 4H-.8C-1.5 2.6 -1.4 1.1 0 0ZM-.8 4H.8C1.1 5.4 1.1 6.4 .9 7.6L.45 13.4Q0 14 -.45 13.4L-.9 7.6C-1.1 6.4 -1.1 5.4 -.8 4Z';
const WET_D = 'M0 0C1.1 .9 1.4 1.7 1.2 2.6Q0 1.9 -1.2 2.6C-1.4 1.7 -1.1 .9 0 0Z';

/** The self-portrait on the canvas: the planet's centre and radius, and its ring's radii and tilt. */
const PORTRAIT = { x: 22.9, y: 21, r: 1.95, rx: 3.1, ry: 0.95, tilt: -12 };
const onLimb = (deg: number): Point => [PORTRAIT.x + PORTRAIT.r * Math.cos(rad(deg)), PORTRAIT.y + PORTRAIT.r * Math.sin(rad(deg))];
const onRing = (deg: number): Point => turned([PORTRAIT.x + PORTRAIT.rx * Math.cos(rad(deg)), PORTRAIT.y + PORTRAIT.ry * Math.sin(rad(deg))], [PORTRAIT.x, PORTRAIT.y], PORTRAIT.tilt);
const points = (at: (deg: number) => Point, from: number, to: number): Point[] => Array.from({ length: 25 }, (_, i) => at(from + ((to - from) * i) / 24));
/** Each stroke of paint, and the part of the painter's loop (in %) it is painted in. */
const PAINT = [
	{ line: points(onLimb, -90, 270), from: 22, until: 42 },
	{ line: points(onRing, -50, 230), from: 46, until: 60 },
];
const PAINT_MS = 7000;
/** The loop starts here, the portrait done: the painter never arrives with an empty canvas. */
const PAINTED = `${-0.7 * PAINT_MS}ms`;

/** Where a head turned by `lean` about the planet's foot has a point of the page. */
const FOOT: Point = [12, 18];
const inHead = (point: Point, lean: number): Point => turned(point, FOOT, -lean);
/** The brush with its tip at one point and its handle through another. */
const brushThrough = ([x, y]: Point, [gx, gy]: Point): string => `transform:translate(${x.toFixed(2)}px,${y.toFixed(2)}px) rotate(${(((Math.atan2(x - gx, gy - y) * 180) / Math.PI + 360) % 360).toFixed(1)}deg)`;
const GRIP = ringAt(-4);
/** The brush lifted off the finished portrait, and its tip in the palette, held halfway along the ring. */
const REST: Point = [23.4, 17.1];
const DAB: Point = [4, 18.2];
const DAB_GRIP = 62;

/** One moment of the painter: the brush's tip in the head, the ring's hold on it, how far the head leans and where it looks. */
interface Moment {
	at: number;
	tip: Point;
	grip: Point;
	lean: number;
	look: Point;
	ease?: string;
}
/** The hand slides along the ring's near side, from the canvas (0) to the palette (1). */
const slide = (at: number, way: number): Moment => {
	const grip = ringAt(-4 + (DAB_GRIP + 4) * way);
	const end = ringAt(DAB_GRIP);
	const angle = (tip: Point, hold: Point): number => (Math.atan2(tip[1] - hold[1], tip[0] - hold[0]) * 180) / Math.PI;
	const reach = (tip: Point, hold: Point): number => Math.hypot(tip[0] - hold[0], tip[1] - hold[1]);
	const turn = rad(angle(REST, GRIP) + (angle(DAB, end) - angle(REST, GRIP)) * way);
	const far = reach(REST, GRIP) + (reach(DAB, end) - reach(REST, GRIP)) * way;
	return { at, tip: [grip[0] + far * Math.cos(turn), grip[1] + far * Math.sin(turn)], grip, lean: -3 * way, look: [-0.7 * way, 0.5 * way] };
};
const slides = (from: number, until: number, back: boolean): Moment[] =>
	Array.from({ length: 9 }, (_, i) => {
		const t = i / 8;
		const eased = t * t * (3 - 2 * t);
		return slide(from + (until - from) * t, back ? 1 - eased : eased);
	});
const dab = (at: number, [x, y]: Point): Moment => ({ ...slide(at, 1), tip: [DAB[0] + x, DAB[1] + y] });
const MOMENTS: Moment[] = [
	dab(0, [0, 0]),
	dab(2.5, [-0.9, 0.7]),
	dab(5, [0.2, 0.3]),
	...slides(7, 18, true),
	...PAINT.flatMap(({ line, from, until }) =>
		line
			.filter((_, i) => i % 2 === 0)
			.map(([x, y], i, all): Moment => {
				const lean = (y - PORTRAIT.y) * 1.5 + (x - PORTRAIT.x) * 0.5;
				return { at: from + ((until - from) * i) / (all.length - 1), tip: inHead([x, y], lean), grip: GRIP, lean, look: [0.6 + (x - PORTRAIT.x) * 0.08, 0.55 + (y - PORTRAIT.y) * 0.08], ease: i === all.length - 1 ? 'ease-in-out' : undefined };
			})
	),
	{ ...slide(65, 0), ease: 'ease-in-out' },
	...slides(87, 98, false),
	dab(100, [0, 0]),
];
const moments = (style: (moment: Moment) => string): string => MOMENTS.map((moment) => `${moment.at.toFixed(2)}%{${style(moment)};animation-timing-function:${moment.ease ?? 'linear'}}`).join('');

// =============================================================================
// DJ
// =============================================================================

/** Headphones, drawn upright and turned with the planet's ring, whose near side passes under the cups. */
const BAND_D = 'M5.2 8C4.6 1.7 19.4 1.7 18.8 8';
const CUPS_D = 'M6.9 7.3V11.9Q6.9 12.5 6.3 12.5C4.7 12.3 4 11.2 4 9.6S4.7 6.8 6.3 6.7Q6.9 6.7 6.9 7.3ZM17.1 7.3V11.9Q17.1 12.5 17.7 12.5C19.3 12.3 20 11.2 20 9.6S19.3 6.8 17.7 6.7Q17.1 6.7 17.1 7.3Z';
const DECK_D = 'M5.2 18.4H18.8Q19.6 18.4 19.8 19.2L21.6 27.6Q21.9 29.2 20.4 29.2H3.6Q2.1 29.2 2.4 27.6L4.2 19.2Q4.4 18.4 5.2 18.4Z';
/** The record lies on the deck: it turns as a circle about 0,0 and is flattened after. */
const RECORD_PLACE = 'translate(9.9 24) scale(1 .7)';
const RECORD_D = circle(0, 0, 4.7) + circle(0, 0, 1.1);
const GLINTS_D = 'M-3 -.6A3.06 3.06 0 0 1 -.6 -3M3 .6A3.06 3.06 0 0 1 .6 3';
const ARM_D = 'M18.2 21.6L17.8 24.4L14.2 25.6';
/** Sound bars: where each stands and its top, and how much of it is hidden through the loop. */
const BARS = [
	{ x: 19.5, top: 1.4, hidden: [0.35, 0.8, 0.5] },
	{ x: 21.4, top: 0.5, hidden: [0.05, 0.6, 0.25] },
	{ x: 23.3, top: 1.2, hidden: [0.5, 0.1, 0.75] },
];

// =============================================================================
// DIRECTOR
// =============================================================================

/** A cap worn backwards, its peak out of the viewfinder's way. */
const CAP_D = 'M7.4 8.3C6.2 8.4 4.6 8.9 3.3 9.1C2.6 9.2 2.4 8.4 3 8C4.2 7.2 5.6 6.7 6.7 6.5C7 3.9 9.2 2.3 11.8 2.3C14.8 2.3 17 4.2 17.1 7.2Q17.1 7.9 16.4 7.7Q12 6.5 7.4 8.3Z';
/** The camera at the planet's right, the ring's end behind it: its body with the viewfinder at the eye and the lens looking away. */
const CAMERA_D = 'M20.8 7.2H24.6Q25.4 7.2 25.4 8V8.8L27.8 7.6V12.4L25.4 11.2V12Q25.4 12.8 24.6 12.8H20.8Q20 12.8 20 12V10.7H18.8V8.5H20V8Q20 7.2 20.8 7.2Z';
const MOUNT_D = 'M25.4 8.8V11.2';
const TRIPOD_D = 'M22.7 12.8V15.4L19.5 28.8M22.7 15.4V27.6M22.7 15.4L25.9 28.8';
const REELS = [
	{ x: 21, y: 4.7, r: 1.9 },
	{ x: 25, y: 4.9, r: 1.6 },
];
/** The clapperboard, drawn level and tilted in the ring's hold; its striped stick is hinged at the planet's side. */
const BOARD_TILT = 'rotate(-10 1 16)';
const BOARD_D = 'M-3.4 13.2H5.4V20.2H-3.4Z';
/** Where the board and its stick hide the ring's far side, and where the viewfinder at the eye does. */
const BEHIND_BOARD_D = 'M-3.4 9H7V20.2H-3.4Z';
const BEHIND_FINDER_D = 'M16 6.4H20.5V10.9H16Z';
const SLATE_D = 'M-3.4 17.6H5.4M1 17.6V20.2';
const STICK_D = 'M-3.4 11.3H5.4V13.2H-3.4Z';
const STRIPES_D = 'M-2.6 11.3H-1.2L-2 13.2H-3.4ZM.2 11.3H1.6L.8 13.2H-.6ZM3 11.3H4.4L3.6 13.2H2.2Z';
/** How the stick stands between claps. */
const OPEN = 'rotate(20deg)';

// =============================================================================
// THE CHANGE OF KIND
// =============================================================================

/** What moves with the head settles on this curve. */
const EASE = 'cubic-bezier(.25,.6,.25,1)';
/** Props are drawn in behind the planet, faster and faster, and the next ones spring out from behind it, a little too far. */
const EASE_IN = 'cubic-bezier(.5,0,.9,.6)';
const EASE_OUT = 'cubic-bezier(.3,1.4,.5,1)';
const SWAP_MS = 460;
const LEAVE_MS = 160;

/** A prop's place out of sight: small enough to be hidden by the planet, whose mask cuts it. */
const BEHIND = 'scale(.2)';
/** What the ring holds goes in and out along it: straight to the planet's middle. */
const ALONG = 'scale(.3)';
const PLANET = '12px 12px';

/**
 * Every part of every costume: where it comes from and goes back to, the point it turns about, and when it starts
 * to arrive (ms, once the old costume is out of sight); all of them land at SWAP_MS. Props go behind the planet, and
 * what is mounted on one turns as it goes; only what the planet wears, and the sound, has nothing to hide behind and fades.
 */
const PARTS: Record<string, { kind: Costume; away: string; about: string; wait: number; fades?: true }> = {
	palette: { kind: 'image', away: ALONG, about: PLANET, wait: 120 },
	easel: { kind: 'image', away: `rotate(-50deg) ${BEHIND}`, about: PLANET, wait: 140 },
	brush: { kind: 'image', away: ALONG, about: PLANET, wait: 160 },
	headphones: { kind: 'audio', away: 'translateY(-3px)', about: PLANET, wait: 150, fades: true },
	deck: { kind: 'audio', away: BEHIND, about: PLANET, wait: 120 },
	record: { kind: 'audio', away: 'rotate(-160deg)', about: '0 0', wait: 120 },
	arm: { kind: 'audio', away: 'rotate(-34deg)', about: '18.2px 21.6px', wait: 200 },
	sound: { kind: 'audio', away: 'scaleY(.1)', about: '21.4px 4.8px', wait: 200, fades: true },
	cap: { kind: 'video', away: 'translate(-.6px,-3px) rotate(-9deg)', about: '12px 6px', wait: 150, fades: true },
	camera: { kind: 'video', away: BEHIND, about: PLANET, wait: 120 },
	'reel-0': { kind: 'video', away: 'rotate(-160deg)', about: `${REELS[0].x}px ${REELS[0].y}px`, wait: 120 },
	'reel-1': { kind: 'video', away: 'rotate(-160deg)', about: `${REELS[1].x}px ${REELS[1].y}px`, wait: 120 },
	board: { kind: 'video', away: ALONG, about: PLANET, wait: 140 },
};

/** What fades lifts off whole, and is gone at the end of the lift. */
const LIFTS = `;opacity:0;transition:transform ${LEAVE_MS}ms ${EASE},opacity 60ms ease-in ${LEAVE_MS - 60}ms,visibility 0s ${LEAVE_MS}ms`;

const PART_CSS = Object.entries(PARTS)
	.map(
		([name, { kind, away, about, wait, fades }]) => `.rr-kind .rr-kind-p-${name}{transform:${away};transform-origin:${about}${fades ? LIFTS : ''}}
.rr-kind-${kind} .rr-kind-p-${name}{opacity:1;visibility:visible;transform:none;transition:transform ${SWAP_MS - wait}ms ${EASE_OUT} ${wait}ms,opacity 60ms ease-out ${wait}ms,visibility 0s ${wait}ms}`
	)
	.join('\n');

/**
 * How far the planet's own sway, the painter's lean, the DJ's bob and the director's lean go: 0 to 1, moved with the
 * costume, so a head caught mid-bob eases back. The painter's look is moved by the painter's loop. A browser without @property switches them at once.
 */
const amount = (name: string): string => `@property ${name}{syntax:'<number>';inherits:true;initial-value:0}`;

/** Idle loops run only for the kind worn, and hold where they are while it leaves. Below them, the face each costume pulls. */
const CSS = `
${['sway', 'paint', 'bob', 'peer', 'look-x', 'look-y'].map((name) => amount(`--rr-kind-${name}`)).join('\n')}
.rr-kind{--rr-kind-sway:1;--rr-kind-paint:0;--rr-kind-bob:0;--rr-kind-peer:0;transition:--rr-kind-sway ${SWAP_MS}ms ${EASE},--rr-kind-paint ${LEAVE_MS}ms ${EASE},--rr-kind-bob ${SWAP_MS}ms ${EASE},--rr-kind-peer ${SWAP_MS}ms ${EASE}}
.rr-kind-image{--rr-kind-sway:0;--rr-kind-paint:1}
.rr-kind-audio{--rr-kind-bob:1}
.rr-kind-video{--rr-kind-sway:.4;--rr-kind-peer:1}
.rr-kind .rr-kind-p{transform-box:view-box;visibility:hidden;transition:transform ${LEAVE_MS}ms ${EASE_IN},visibility 0s ${LEAVE_MS}ms}
${PART_CSS}
.rr-kind-swap,.rr-kind-lean,.rr-kind-bob,.rr-kind-peer{transform-box:view-box;transform-origin:${FOOT[0]}px ${FOOT[1]}px}
.rr-kind-loop{animation-play-state:paused!important}
${['image', 'audio', 'video'].map((kind) => `.rr-kind-${kind} .rr-kind-loop-${kind}`).join(',')}{animation-play-state:running!important}

.rr-kind-brush{transform-box:view-box;transform-origin:0 0;${brushThrough(REST, GRIP)};animation:rr-kind-brush ${PAINT_MS}ms linear ${PAINTED} infinite}
@keyframes rr-kind-brush{${moments(({ tip, grip }) => brushThrough(tip, grip))}}
.rr-kind-lean{animation:rr-kind-lean ${PAINT_MS}ms linear ${PAINTED} infinite}
@keyframes rr-kind-lean{${moments(({ lean, look }) => `transform:rotate(calc(var(--rr-kind-paint)*${lean.toFixed(2)}deg));--rr-kind-look-x:${look[0].toFixed(2)};--rr-kind-look-y:${look[1].toFixed(2)}`)}}
.rr-kind-over{animation:rr-kind-over ${PAINT_MS}ms linear ${PAINTED} infinite}
@keyframes rr-kind-over{0%,16.6%,88.4%,100%{opacity:calc(1 - var(--rr-kind-paint))}18%,87%{opacity:1}}
.rr-kind-paint{stroke-dasharray:1 2}
${PAINT.map(
	({ from, until }, i) => `.rr-kind-paint-${i}{animation:rr-kind-paint-${i} ${PAINT_MS}ms linear ${PAINTED} infinite}
@keyframes rr-kind-paint-${i}{0%,${from}%{stroke-dashoffset:1;opacity:0}${from + 0.1}%{stroke-dashoffset:1;opacity:1}${until}%,85%{stroke-dashoffset:0;opacity:1}93%,100%{stroke-dashoffset:0;opacity:0}}`
).join('\n')}

.rr-kind-bob{animation:rr-kind-bob 2.4s ease-in-out infinite}
@keyframes rr-kind-bob{0%,50%,100%{transform:translateY(0) rotate(0)}22%{transform:translateY(calc(var(--rr-kind-bob)*.7px)) rotate(calc(var(--rr-kind-bob)*-3deg))}72%{transform:translateY(calc(var(--rr-kind-bob)*.7px)) rotate(calc(var(--rr-kind-bob)*3deg))}}
.rr-kind-spin{transform-origin:0 0;animation:rr-kind-spin 4.8s linear infinite}
@keyframes rr-kind-spin{to{transform:rotate(360deg)}}
.rr-kind-bar{stroke-dasharray:1 2}
${BARS.map(
	({ hidden: [a, b, c] }, i) => `.rr-kind-bar-${i}{stroke-dashoffset:${a};animation:rr-kind-bar-${i} 2.4s ease-in-out infinite}
@keyframes rr-kind-bar-${i}{0%,100%{stroke-dashoffset:${a}}25%{stroke-dashoffset:${b}}50%{stroke-dashoffset:${c}}75%{stroke-dashoffset:${(a + b) / 2}}}`
).join('\n')}

.rr-kind-peer{animation:rr-kind-peer 5s cubic-bezier(.45,0,.2,1) infinite}
@keyframes rr-kind-peer{0%,44%,92%,100%{transform:translate(0,0) rotate(0)}56%,80%{transform:translate(calc(var(--rr-kind-peer)*.6px),calc(var(--rr-kind-peer)*-.1px)) rotate(calc(var(--rr-kind-peer)*3deg))}}
.rr-kind-reel{transform-box:view-box;animation:rr-kind-spin 5s linear infinite}
.rr-kind-stick{transform-box:view-box;transform-origin:5.4px 13.2px;transform:${OPEN};animation:rr-kind-clap 5s ease-in infinite}
@keyframes rr-kind-clap{0%,14%{transform:${OPEN}}19%{transform:rotate(29deg)}22%,26%{transform:rotate(0)}34%,100%{transform:${OPEN}}}
.rr-kind-rec{animation:rr-kind-rec 2.5s ease-in-out infinite}
@keyframes rr-kind-rec{0%,50%,100%{opacity:1}62%,86%{opacity:.15}}

.rr-kind-ready .rr-mascot-sway{animation-name:rr-kind-sway}
@keyframes rr-kind-sway{0%,100%{transform:rotate(0)}25%{transform:rotate(calc(var(--rr-kind-sway)*-4deg))}75%{transform:rotate(calc(var(--rr-kind-sway)*4deg))}}
.rr-kind-ready .rr-mascot-gaze{transform:translate(calc(var(--rr-kind-paint)*var(--rr-kind-look-x)*1px + var(--rr-kind-peer)*.6px),calc(var(--rr-kind-paint)*var(--rr-kind-look-y)*1px - var(--rr-kind-peer)*.15px))}
.rr-kind-ready.rr-kind-video .rr-mascot-eye-l .rr-mascot-blinker{animation:rr-kind-squint 5s ease-in-out infinite}
@keyframes rr-kind-squint{0%,53%,84%,100%{transform:none}59%,79%{transform:scale(1.35,.36)}}
.rr-kind-ready.rr-kind-audio .rr-mascot-eye{opacity:0;transform:translateY(.2px) scale(1,.1)}
.rr-kind-ready.rr-kind-audio .rr-mascot-p-v-happy,.rr-kind-ready.rr-kind-audio .rr-mascot-p-m-grin{opacity:1}
.rr-kind-ready.rr-kind-audio .rr-mascot-p-m-smile,.rr-kind-ready.rr-kind-audio .rr-mascot-p-star,.rr-kind-ready.rr-kind-image .rr-mascot-p-star,.rr-kind-ready.rr-kind-video .rr-mascot-p-star{opacity:0}
.rr-kind-ornament .rr-kind-p-sound{opacity:0!important}

.rr-kind-still,.rr-kind-still *{animation:none!important;transition:none!important}
@media (prefers-reduced-motion:reduce){.rr-kind.rr-kind,.rr-kind.rr-kind *{animation:none!important;transition:none!important}}
`;

/** States that put something of their own at the planet's top right, where the DJ's sound bars stand. */
const ORNAMENTED: ReadonlySet<AgentMascotState> = new Set<AgentMascotState>(['thinking', 'needs-you', 'done', 'stuck']);

const ORDER: readonly ModelKind[] = ['coding', 'image', 'audio', 'video'];

/** The planet's nod at a change of kind, towards the pill chosen, from wherever a nod still running has it. */
function nod(root: SVGSVGElement, towards: number): void {
	for (const el of Array.from(root.querySelectorAll('.rr-kind-swap'))) {
		// not in every DOM a test runs in
		if (typeof el.animate !== 'function') return;
		const from = getComputedStyle(el).transform;
		el.getAnimations?.().forEach((animation) => animation.cancel());
		el.animate([{ transform: from }, { transform: `translateY(.5px) rotate(${towards * 4}deg) scale(1.035,.955)`, offset: 0.36 }, { transform: 'none' }], { duration: SWAP_MS, easing: 'ease-out' });
	}
}

/** The prop each head loop keeps time with; the DJ's bob keeps its own. */
const LEADS: Partial<Record<ModelKind, string>> = { image: 'brush', video: 'board' };

/** The loops of a costume that is out of sight start over as it is put on, so it always arrives in its best pose. */
function rewind(root: SVGSVGElement, kind: ModelKind): void {
	const lead = LEADS[kind] && root.querySelector(`.rr-kind-p-${LEADS[kind]}`);
	for (const el of Array.from(root.querySelectorAll(`.rr-kind-loop-${kind}`))) {
		if (getComputedStyle((el.classList.contains('rr-kind-led') && lead) || el).visibility !== 'hidden') continue;
		el.getAnimations?.().forEach((animation) => {
			animation.currentTime = 0;
		});
	}
}

// =============================================================================
// COMPONENT
// =============================================================================

export interface KindMascotProps {
	kind: ModelKind;
	/** Width in px of the planet's own 24 units. The box is a quarter taller; the props reach a sixth of the width past each side. */
	size: number;
	state?: AgentMascotState;
	/** No motion: each costume at rest, changed at once. */
	still?: boolean;
}

export const KindMascot: React.FC<KindMascotProps> = ({ kind, size, state = 'ready', still = false }) => {
	const root = useRef<SVGSVGElement>(null);
	const worn = useRef(kind);
	useLayoutEffect(() => {
		const before = worn.current;
		worn.current = kind;
		if (before === kind || still || !root.current || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
		rewind(root.current, kind);
		nod(root.current, ORDER.indexOf(kind) > ORDER.indexOf(before) ? 1 : -1);
	}, [kind, still]);

	// useId's colons do not belong in a url() reference
	const uid = `rr-kind-${useId().replace(/[^A-Za-z0-9_-]/g, '')}`;
	const planetPx = size / ZOOM;
	// the planet's own stroke at each size, and its clear air
	const stroke = (planetPx >= 48 ? 1 : 1.35) / ZOOM;
	const air = stroke + 2 * Math.max(0.6, 24 / size);
	const small = size < 48;

	const part = (name: keyof typeof PARTS, drawing: React.ReactNode) => <g className={`rr-kind-p rr-kind-p-${name}`}>{drawing}</g>;
	/** Carried by the whole head: the nod of a change, the painter's lean, the DJ's bob, the director's lean. */
	const onHead = (drawing: React.ReactNode) => (
		<g className="rr-kind-swap">
			<g className="rr-kind-lean rr-kind-led rr-kind-loop rr-kind-loop-image">
				<g className="rr-kind-bob rr-kind-loop rr-kind-loop-audio">
					<g className="rr-kind-peer rr-kind-led rr-kind-loop rr-kind-loop-video">{drawing}</g>
				</g>
			</g>
		</g>
	);
	/** And by the planet's own pose and loop, inside the head. */
	const onPlanet = (drawing: React.ReactNode) => (
		<g className="rr-mascot-t rr-mascot-pose">
			<g className={`rr-mascot-loop ${LOOPS[state]}`}>{drawing}</g>
		</g>
	);
	const mask = (name: string, cut: React.ReactNode) => (
		<mask id={uid + name} maskUnits="userSpaceOnUse" x="-10" y="-10" width="44" height="46">
			<rect x="-10" y="-10" width="44" height="46" fill="#fff" stroke="none" />
			{cut}
		</mask>
	);
	const cutBy = (name: string): string => `url(#${uid}${name})`;
	const brush = (drawing: React.ReactNode) => part('brush', <g className="rr-kind-brush rr-kind-loop rr-kind-loop-image">{drawing}</g>);
	const brushAir = (width: number) => brush(<path d={BRUSH_D} fill="#000" stroke="#000" strokeWidth={width} />);
	/** In a mask: the planet with its clear air, and the near side of its ring with the same. */
	const disc = (fill: string) => <circle cx="12" cy="12" r={6 + air / 2} fill={fill} stroke="none" />;
	const front = (color: string, width: number) => <path d={RING_FRONT_D} transform={RING_TILT} stroke={color} strokeWidth={width} />;
	const nearCut = (
		<>
			{disc('#000')}
			{front('#000', air)}
		</>
	);
	/** The same without the air, kept in what is cut around the hands: no hand ever hides the planet or what holds it. */
	const nearSide = (
		<>
			<circle cx="12" cy="12" r={6 + stroke / 2} fill="#fff" stroke="none" />
			{front('#fff', stroke * 1.1)}
		</>
	);
	/** All of that is in front of the brush, but while the brush is at the palette. */
	const over = (drawing: React.ReactNode) => <g className="rr-kind-over rr-kind-led rr-kind-loop rr-kind-loop-image">{drawing}</g>;

	const classes = ['rr-kind', `rr-kind-${kind}`, `rr-mascot-s-${state}`, state === 'ready' && 'rr-kind-ready', ORNAMENTED.has(state) && 'rr-kind-ornament', still && 'rr-kind-still'];
	return (
		<svg ref={root} className={classes.filter(Boolean).join(' ')} width={size} height={(size * HEIGHT) / 24} viewBox={`0 0 24 ${HEIGHT}`} overflow="visible" fill="none" stroke="currentColor" strokeWidth={stroke} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
			<style>{CSS}</style>
			<defs>
				{/* clear air, as the planet has around its ring: on what stands behind the planet, */}
				{mask('planet', onHead(onPlanet(nearCut)))}
				{mask('disc', onHead(onPlanet(disc('#000'))))}
				{/* the same on what the ring holds, inside the head, */}
				{mask('held', onPlanet(nearCut))}
				{mask('brushed', onPlanet(over(nearCut)))}
				{/* and on the ring where its far side passes behind them; */}
				{mask(
					'hands',
					onPlanet(
						<>
							{part('palette', <path d={PALETTE_D + THUMB_D} fill="#000" fillRule="evenodd" stroke="none" />)}
							{part(
								'board',
								<g transform={BOARD_TILT}>
									<path d={BEHIND_BOARD_D} fill="#000" stroke="none" />
								</g>
							)}
							{part('camera', <path d={BEHIND_FINDER_D} fill="#000" stroke="none" />)}
							{nearSide}
							{brushAir(1.7)}
							{over(nearSide)}
						</>
					)
				)}
				{/* on the planet's ring around the camera, */}
				{mask(
					'camera',
					<>
						{part('camera', <path d={CAMERA_D} fill="#000" stroke="#000" strokeWidth={air} />)}
						{onHead(onPlanet(disc('#fff')))}
					</>
				)}
				{/* on the planet around the headphones' cups and under the cap (inside the head, so without its moves), */}
				{mask(
					'cups',
					onPlanet(
						<>
							<g transform={RING_TILT} fill="#000" stroke="#000" strokeWidth={air}>
								{part('headphones', <path d={CUPS_D} />)}
							</g>
							{part('cap', <path d={CAP_D} fill="#000" stroke="none" />)}
						</>
					)
				)}
				{/* on the palette and the canvas around the brush, */}
				{mask('brush', onHead(onPlanet(brushAir(1.7))))}
				{mask('dabbing', onPlanet(brushAir(1.7)))}
				{/* and on the record around the arm */}
				{mask('arm', part('arm', <path d={ARM_D} stroke="#000" strokeWidth={air} />))}
			</defs>

			<g mask={cutBy('planet')}>
				<g mask={cutBy('brush')}>{part('easel', <path d={CANVAS_D + EASEL_D} />)}</g>
				{/* wet paint reaches the brush */}
				{part(
					'easel',
					PAINT.map(({ line }, i) => <path key={i} className={`rr-kind-paint rr-kind-paint-${i} rr-kind-loop rr-kind-loop-image`} pathLength={1} d={`M${line.map(([x, y]) => `${x.toFixed(2)} ${y.toFixed(2)}`).join('L')}`} strokeWidth={0.75} />)
				)}
				{part(
					'deck',
					<>
						<path d={DECK_D} />
						<g mask={cutBy('arm')}>
							<g transform={RECORD_PLACE}>
								{part(
									'record',
									<g className="rr-kind-spin rr-kind-loop rr-kind-loop-audio">
										{!small && mask('glints', <path d={GLINTS_D} stroke="#000" strokeWidth={0.8} />)}
										<path d={RECORD_D} fill="currentColor" fillRule="evenodd" stroke="none" mask={small ? undefined : cutBy('glints')} />
									</g>
								)}
							</g>
						</g>
						{part(
							'arm',
							<>
								<path d={ARM_D} />
								<circle cx="18.2" cy="21.6" r="0.6" fill="currentColor" />
							</>
						)}
					</>
				)}
			</g>
			<g mask={cutBy('disc')}>
				{part(
					'camera',
					<>
						{REELS.map(({ x, y, r }, i) => (
							<React.Fragment key={x}>
								{part(
									`reel-${i}`,
									<>
										<circle cx={x} cy={y} r={r} />
										<g className="rr-kind-reel rr-kind-loop rr-kind-loop-video" style={{ transformOrigin: `${x}px ${y}px` }} fill="currentColor" stroke="none">
											{small ? <circle cx={x} cy={y} r={0.65} /> : [0, 120, 240].map((turn) => <circle key={turn} cx={x} cy={y - r * 0.44} r={r * 0.2} transform={`rotate(${turn} ${x} ${y})`} />)}
										</g>
									</>
								)}
							</React.Fragment>
						))}
						<path d={CAMERA_D} fill="currentColor" fillOpacity={0.16} />
						<path d={MOUNT_D + TRIPOD_D} />
						{!small && <circle className="rr-kind-rec rr-kind-loop rr-kind-loop-video" cx="22" cy="10" r="0.75" fill="currentColor" stroke="none" />}
					</>
				)}
			</g>

			<g mask={cutBy('camera')}>
				{onHead(
					<>
						<g mask={cutBy('cups')}>
							<g mask={cutBy('hands')}>
								<g transform={`translate(${12 - 12 / ZOOM} ${12 - 12 / ZOOM}) scale(${24 / size})`}>
									<AgentMascot size={planetPx} zoom={ZOOM} state={state} still={still} />
								</g>
							</g>
						</g>
						{onPlanet(
							<>
								<g transform={RING_TILT}>
									{part(
										'headphones',
										<>
											<path d={BAND_D} />
											<path d={CUPS_D} fill="currentColor" />
										</>
									)}
								</g>
								{part('cap', <path d={CAP_D} fill="currentColor" fillOpacity={0.16} />)}
							</>
						)}
						<g mask={cutBy('held')}>
							<g mask={cutBy('dabbing')}>
								{onPlanet(
									part(
										'palette',
										<>
											<path d={PALETTE_D + THUMB_D} fill="currentColor" fillOpacity={0.16} fillRule="evenodd" stroke="none" />
											<path d={PALETTE_D} />
											<path d={THUMB_D} strokeWidth={0.5} />
											<path d={DABS_D} fill="currentColor" stroke="none" />
										</>
									)
								)}
							</g>
							{onPlanet(
								part(
									'board',
									<g transform={BOARD_TILT}>
										<path d={BOARD_D} fill="currentColor" fillOpacity={0.16} />
										{!small && <path d={SLATE_D} strokeWidth={0.55} />}
										<g className="rr-kind-stick rr-kind-loop rr-kind-loop-video">
											<path d={STICK_D} />
											<path d={STRIPES_D} fill="currentColor" stroke="none" />
										</g>
									</g>
								)
							)}
						</g>
						<g mask={cutBy('brushed')}>
							{onPlanet(
								brush(
									<>
										<path d={BRUSH_D} fill="currentColor" fillOpacity={0.16} strokeWidth={stroke * 0.65} />
										<path d={small ? BRUSH_D : WET_D} fill="currentColor" stroke="none" />
									</>
								)
							)}
						</g>
					</>
				)}
			</g>
			{part(
				'sound',
				BARS.map(({ x, top }, i) => <path key={x} className={`rr-kind-bar rr-kind-bar-${i} rr-kind-loop rr-kind-loop-audio`} pathLength={1} d={`M${x} 4.8V${top}`} />)
			)}
		</svg>
	);
};
