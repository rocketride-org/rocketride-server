// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// NAME AVATAR: the face on the first-use name step
// =============================================================================
//
// Empty, it is a pearl with two blinking eyes. The first letter turns it into
// the person's flat tone with their initial; deleting to empty turns it back.
// A second word slides the first initial aside as the second flips in, with a
// soft pulse of the tone. `refused` counting up gives a small "no" (an empty
// Continue, or a key the field would not take).
//
// The parts are drawn once and changed by class, as the animations need the
// old letter to leave while the new one arrives. The first draw has no motion,
// and reduced motion swaps the letters with none.

import React, { useEffect, useLayoutEffect, useRef } from 'react';
import { nameInitials } from './nameRule';

// =============================================================================
// STYLES
// =============================================================================

const STYLE_ID = 'rr-dk-nav';
/** The springy curve the letters and the pearl's squash use. */
const SPRING = 'cubic-bezier(.34,1.56,.64,1)';
const GRAIN = "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='120' height='120'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='1.1' numOctaves='2' stitchTiles='stitch'/%3E%3CfeColorMatrix values='0 0 0 0 0.5 0 0 0 0 0.5 0 0 0 0 0.5 0 0 0 1.1 -0.2'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E\")";
const CSS = [
	`.rr-dk-nav{position:absolute;top:0;left:0;display:block;width:56px;height:56px;border-radius:50%;font-size:18px;font-weight:700;line-height:1.3;letter-spacing:.5px;color:var(--rr-text-primary);-webkit-user-select:none;user-select:none}`,
	`.rr-dk-nav>span{position:absolute;top:0;right:0;bottom:0;left:0;border-radius:50%}`,
	// The pearl: a highlight up and to the right, a clay shade low on the left, a faint rim, a whisper of grain
	`.rr-dk-nav-orb{overflow:hidden;background:radial-gradient(85% 85% at 26% 92%,rgba(150,112,76,.26) 0%,transparent 70%),var(--rr-bg-surface-alt);box-shadow:inset 0 0 0 1px rgba(10,10,10,.07),inset 0 -6px 12px -6px rgba(110,84,58,.18);opacity:0;transition:opacity 140ms linear 220ms}`,
	`.rr-dk-nav-hi{position:absolute;top:0;right:0;bottom:0;left:0;border-radius:50%;background:radial-gradient(60% 60% at 64% 28%,rgba(255,252,244,.9) 0%,rgba(255,249,236,.35) 45%,transparent 75%);opacity:0;-webkit-transform:translate(34%,-30%) scale(.85);transform:translate(34%,-30%) scale(.85);transition:opacity 260ms ease-in 60ms,-webkit-transform 360ms cubic-bezier(.45,0,.6,1);transition:opacity 260ms ease-in 60ms,transform 360ms cubic-bezier(.45,0,.6,1)}`,
	`.rr-dk-nav-orb::after{content:'';position:absolute;top:0;right:0;bottom:0;left:0;border-radius:inherit;pointer-events:none;background-image:${GRAIN};background-size:120px 120px;opacity:.22;mix-blend-mode:multiply}`,
	`[data-rr-mode='dark'] .rr-dk-nav-orb{background:radial-gradient(85% 85% at 26% 92%,rgba(0,0,0,.42) 0%,transparent 70%),var(--rr-bg-surface-alt);box-shadow:inset 0 0 0 1px rgba(255,255,255,.09),inset 0 -6px 12px -6px rgba(0,0,0,.45)}`,
	`[data-rr-mode='dark'] .rr-dk-nav-hi{background:radial-gradient(60% 60% at 64% 28%,rgba(255,234,204,.26) 0%,rgba(255,226,190,.08) 45%,transparent 75%)}`,
	`[data-rr-mode='dark'] .rr-dk-nav-orb::after{opacity:.2;mix-blend-mode:soft-light}`,
	`.rr-dk-nav.is-empty .rr-dk-nav-orb{opacity:1;transition:opacity 80ms linear}`,
	`.rr-dk-nav.is-empty .rr-dk-nav-hi{opacity:1;-webkit-transform:none;transform:none;transition:opacity 280ms ease-out 140ms,-webkit-transform 440ms cubic-bezier(.2,.8,.25,1) 140ms;transition:opacity 280ms ease-out 140ms,transform 440ms cubic-bezier(.2,.8,.25,1) 140ms}`,
	// The flat tone floods out from the centre as the first letter lands, and drains back to it
	`.rr-dk-nav-fill{background:var(--rr-bg-surface-alt);-webkit-transform:none;transform:none;transition:-webkit-transform 440ms cubic-bezier(.32,.72,.3,1) 40ms;transition:transform 440ms cubic-bezier(.32,.72,.3,1) 40ms}`,
	`.rr-dk-nav.is-empty .rr-dk-nav-fill{-webkit-transform:scale(0);transform:scale(0);transition:-webkit-transform 320ms cubic-bezier(.5,0,.3,1) 60ms;transition:transform 320ms cubic-bezier(.5,0,.3,1) 60ms}`,
	// The dashed ring only shows to say "no" with reduced motion
	`.rr-dk-nav-ring{border:1.5px dashed rgba(166,61,31,.7);opacity:0}`,
	`[data-rr-mode='dark'] .rr-dk-nav-ring{border-color:rgba(239,122,85,.7)}`,
	`.rr-dk-nav.is-no-still .rr-dk-nav-ring{opacity:1;border-color:#a63d1f}`,
	`[data-rr-mode='dark'] .rr-dk-nav.is-no-still .rr-dk-nav-ring{border-color:#ef7a55}`,
	// Two eyes that blink
	`.rr-dk-nav-eyes{z-index:1;display:-webkit-box;display:-webkit-flex;display:flex;-webkit-box-align:center;-webkit-align-items:center;align-items:center;-webkit-box-pack:center;-webkit-justify-content:center;justify-content:center;opacity:0;-webkit-transform:scaleY(.1);transform:scaleY(.1);transition:opacity 80ms linear 80ms,-webkit-transform 100ms cubic-bezier(.4,0,1,1);transition:opacity 80ms linear 80ms,transform 100ms cubic-bezier(.4,0,1,1)}`,
	`.rr-dk-nav-eyes>i{display:block;width:5px;height:6px;border-radius:3px;background:var(--rr-text-primary);-webkit-animation:rr-dk-nav-blink 4.6s ease-in-out infinite;animation:rr-dk-nav-blink 4.6s ease-in-out infinite}`,
	`.rr-dk-nav-eyes>i+i{margin-left:9px}`,
	`.rr-dk-nav.is-empty .rr-dk-nav-eyes{opacity:.75;-webkit-transform:none;transform:none;transition:opacity 120ms ease-out 220ms,-webkit-transform 240ms cubic-bezier(.3,1.4,.6,1) 230ms;transition:opacity 120ms ease-out 220ms,transform 240ms cubic-bezier(.3,1.4,.6,1) 230ms}`,
	// The letters: one centred; when a second word starts the first steps aside
	`.rr-dk-nav-ls{z-index:1;overflow:visible}`,
	`.rr-dk-nav-slot{position:absolute;top:0;right:0;bottom:0;left:0;display:-webkit-box;display:-webkit-flex;display:flex;-webkit-box-align:center;-webkit-align-items:center;align-items:center;-webkit-box-pack:center;-webkit-justify-content:center;justify-content:center;-webkit-perspective:120px;perspective:120px;transition:-webkit-transform 320ms cubic-bezier(.2,.8,.2,1);transition:transform 320ms cubic-bezier(.2,.8,.2,1)}`,
	`.rr-dk-nav.is-part .rr-dk-nav-slot{transition-delay:60ms}`,
	`.rr-dk-nav.is-two .rr-dk-nav-slot:first-child{-webkit-transform:translateX(-.36em);transform:translateX(-.36em)}`,
	`.rr-dk-nav.is-two .rr-dk-nav-slot:last-child{-webkit-transform:translateX(.36em);transform:translateX(.36em)}`,
	`.rr-dk-nav-ch{position:absolute;display:inline-block;line-height:1}`,
	`.rr-dk-nav-ch.is-in{-webkit-animation:rr-dk-nav-in 420ms ${SPRING} both;animation:rr-dk-nav-in 420ms ${SPRING} both}`,
	`.rr-dk-nav-slot:last-child .rr-dk-nav-ch.is-in{-webkit-animation-name:rr-dk-nav-in-side;animation-name:rr-dk-nav-in-side}`,
	`.rr-dk-nav-ch.is-out{-webkit-animation:rr-dk-nav-out 120ms cubic-bezier(.4,0,1,1) both;animation:rr-dk-nav-out 120ms cubic-bezier(.4,0,1,1) both}`,
	// A soft pulse of the tone when the second word starts
	`.rr-dk-nav-echo{pointer-events:none;background:var(--rr-bg-surface-alt);opacity:0}`,
	`.rr-dk-nav-echo.is-on{-webkit-animation:rr-dk-nav-echo 480ms cubic-bezier(.32,.72,.3,1);animation:rr-dk-nav-echo 480ms cubic-bezier(.32,.72,.3,1)}`,
	// Moments for the whole face
	`.rr-dk-nav.is-wake{-webkit-animation:rr-dk-nav-squash 480ms cubic-bezier(.3,.6,.35,1);animation:rr-dk-nav-squash 480ms cubic-bezier(.3,.6,.35,1)}`,
	`.rr-dk-nav.is-sleep{-webkit-animation:rr-dk-nav-puff 480ms cubic-bezier(.3,.6,.35,1);animation:rr-dk-nav-puff 480ms cubic-bezier(.3,.6,.35,1)}`,
	`.rr-dk-nav.is-join,.rr-dk-nav.is-part{-webkit-animation:rr-dk-nav-nod 480ms cubic-bezier(.3,.6,.35,1);animation:rr-dk-nav-nod 480ms cubic-bezier(.3,.6,.35,1)}`,
	`.rr-dk-nav.is-no{-webkit-animation:rr-dk-nav-no 420ms cubic-bezier(.36,.07,.19,.97);animation:rr-dk-nav-no 420ms cubic-bezier(.36,.07,.19,.97)}`,
	`.rr-dk-nav.is-no .rr-dk-nav-eyes>i{-webkit-animation:rr-dk-nav-look 420ms cubic-bezier(.36,.07,.19,.97);animation:rr-dk-nav-look 420ms cubic-bezier(.36,.07,.19,.97)}`,
	// Flat, a hairline ring keeps the sand face clear of the sand window
	`.rr-dk-nav:not(.is-empty){box-shadow:inset 0 0 0 1px rgba(10,10,10,.1);transition:box-shadow 200ms ease 300ms}`,
	`[data-rr-mode='dark'] .rr-dk-nav:not(.is-empty){box-shadow:inset 0 0 0 1px rgba(240,239,233,.16)}`,
	// Drawn in place: no motion at all
	`.rr-dk-nav.is-hush,.rr-dk-nav.is-hush *{transition:none!important;-webkit-animation:none!important;animation:none!important}`,
	`@-webkit-keyframes rr-dk-nav-blink{0%,92%,100%{-webkit-transform:scaleY(1);transform:scaleY(1)}95%{-webkit-transform:scaleY(.15);transform:scaleY(.15)}}`,
	`@keyframes rr-dk-nav-blink{0%,92%,100%{-webkit-transform:scaleY(1);transform:scaleY(1)}95%{-webkit-transform:scaleY(.15);transform:scaleY(.15)}}`,
	`@keyframes rr-dk-nav-in{from{opacity:0;-webkit-transform:translateY(-55%) rotateX(75deg) scale(.6);transform:translateY(-55%) rotateX(75deg) scale(.6)}60%{opacity:1}to{opacity:1;-webkit-transform:none;transform:none}}`,
	`@keyframes rr-dk-nav-in-side{from{opacity:0;-webkit-transform:translateX(.25em) scale(.85);transform:translateX(.25em) scale(.85)}60%{opacity:1}to{opacity:1;-webkit-transform:none;transform:none}}`,
	`@keyframes rr-dk-nav-out{to{opacity:0;-webkit-transform:translateY(30%) scale(.4);transform:translateY(30%) scale(.4)}}`,
	`@keyframes rr-dk-nav-echo{0%{opacity:.9;-webkit-transform:scale(.96);transform:scale(.96)}100%{opacity:0;-webkit-transform:scale(1.22);transform:scale(1.22)}}`,
	`@keyframes rr-dk-nav-squash{0%{-webkit-transform:none;transform:none}24%{-webkit-transform:scale(1.06,.95);transform:scale(1.06,.95)}54%{-webkit-transform:scale(.985,1.02);transform:scale(.985,1.02)}80%{-webkit-transform:scale(1.004,.997);transform:scale(1.004,.997)}100%{-webkit-transform:none;transform:none}}`,
	`@keyframes rr-dk-nav-nod{0%{-webkit-transform:none;transform:none}26%{-webkit-transform:scale(1.03,.975);transform:scale(1.03,.975)}58%{-webkit-transform:scale(.993,1.01);transform:scale(.993,1.01)}100%{-webkit-transform:none;transform:none}}`,
	`@keyframes rr-dk-nav-puff{0%,30%{-webkit-transform:none;transform:none}62%{-webkit-transform:scale(1.035,.975);transform:scale(1.035,.975)}100%{-webkit-transform:none;transform:none}}`,
	`@keyframes rr-dk-nav-no{0%,100%{-webkit-transform:none;transform:none}15%{-webkit-transform:translateX(-4px) rotate(-4deg);transform:translateX(-4px) rotate(-4deg)}30%{-webkit-transform:translateX(3px) rotate(3deg);transform:translateX(3px) rotate(3deg)}45%{-webkit-transform:translateX(-2px) rotate(-2deg);transform:translateX(-2px) rotate(-2deg)}60%{-webkit-transform:translateX(1px) rotate(1deg);transform:translateX(1px) rotate(1deg)}75%{-webkit-transform:none;transform:none}}`,
	`@keyframes rr-dk-nav-look{0%,100%{-webkit-transform:none;transform:none}15%{-webkit-transform:translateX(-1px);transform:translateX(-1px)}30%{-webkit-transform:translateX(1px);transform:translateX(1px)}45%{-webkit-transform:translateX(-.5px);transform:translateX(-.5px)}}`,
	`@media (prefers-reduced-motion:reduce){.rr-dk-nav,.rr-dk-nav *{-webkit-animation:none!important;animation:none!important;transition:none!important}.rr-dk-nav-ch.is-out,.rr-dk-nav-echo{display:none}}`,
].join('');

/** Inject the avatar's stylesheet once per document. */
function injectNavStyles(): void {
	if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

/** True when the person asked for less motion (read at each change). */
function still(): boolean {
	return typeof window !== 'undefined' && !!window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/** Restart a one-shot animation class. */
function replay(el: HTMLElement, cls: string): void {
	el.classList.remove(cls);
	void el.offsetWidth;
	el.classList.add(cls);
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link NameAvatar}. */
export interface INameAvatarProps {
	/** The name in the field, as typed. */
	name: string;
	/** Bumped each time the field says "no"; each new value plays it once. */
	refused: number;
}

/**
 * The live face over the name field.
 *
 * @param props - {@link INameAvatarProps}.
 * @returns The 56px face.
 */
export function NameAvatar({ name, refused }: INameAvatarProps): React.ReactElement {
	injectNavStyles();
	const rootRef = useRef<HTMLSpanElement>(null);
	const echoRef = useRef<HTMLSpanElement>(null);
	const slotRefs = useRef<(HTMLSpanElement | null)[]>([]);
	const shown = useRef<string[] | null>(null);
	const timers = useRef<number[]>([]);

	useEffect(
		() => () => {
			timers.current.forEach((t) => window.clearTimeout(t));
		},
		[]
	);

	// The letters follow the name
	useLayoutEffect(() => {
		const root = rootRef.current;
		if (!root) return;
		const next = nameInitials(name);
		const cur = shown.current ?? [];
		const quiet = shown.current === null || still();
		shown.current = next;
		const swap = (slot: HTMLSpanElement | null, ch: string, delay: number): void => {
			if (!slot) return;
			const old = slot.querySelector<HTMLElement>('.rr-dk-nav-ch:not(.is-out)');
			if (old && old.textContent === ch) return;
			if (old) {
				if (quiet) old.remove();
				else {
					old.classList.add('is-out');
					timers.current.push(window.setTimeout(() => old.remove(), 160));
				}
			}
			if (!ch) return;
			const n = document.createElement('span');
			n.className = quiet ? 'rr-dk-nav-ch' : 'rr-dk-nav-ch is-in';
			n.textContent = ch;
			if (!quiet && delay) n.style.animationDelay = `${delay}ms`;
			slot.appendChild(n);
		};
		const wake = !quiet && next.length > 0 && cur.length === 0;
		const sleep = !quiet && next.length === 0 && cur.length > 0;
		const join = !quiet && next.length === 2 && cur.length < 2 && !wake;
		if (quiet) root.classList.add('is-hush');
		// The tone turns flat first; the initial lands as it fills. A second initial comes in just behind the first's slide.
		swap(slotRefs.current[0], next[0] ?? '', wake ? 120 : 0);
		swap(slotRefs.current[1], next[1] ?? '', wake ? 120 : join ? 60 : 0);
		root.classList.toggle('is-empty', next.length === 0);
		root.classList.toggle('is-two', next.length === 2);
		if (quiet) {
			void root.offsetWidth;
			root.classList.remove('is-hush');
		}
		if (wake) {
			root.classList.remove('is-sleep');
			replay(root, 'is-wake');
		} else if (sleep) {
			root.classList.remove('is-wake', 'is-join', 'is-part');
			replay(root, 'is-sleep');
		} else if (join) {
			root.classList.remove('is-part');
			replay(root, 'is-join');
			if (echoRef.current) replay(echoRef.current, 'is-on');
		} else if (!quiet && next.length === 1 && cur.length === 2) {
			root.classList.remove('is-join');
			replay(root, 'is-part');
		}
	}, [name]);

	// The "no"
	useEffect(() => {
		const root = rootRef.current;
		if (!root || refused === 0) return;
		if (still()) {
			replay(root, 'is-no-still');
			timers.current.push(window.setTimeout(() => root.classList.remove('is-no-still'), 700));
		} else replay(root, 'is-no');
	}, [refused]);

	const onEnd = (e: React.AnimationEvent<HTMLSpanElement>): void => {
		const t = e.target as HTMLElement;
		if (t === rootRef.current) t.classList.remove('is-join', 'is-part', 'is-wake', 'is-sleep', 'is-no');
		else if (t === echoRef.current) t.classList.remove('is-on');
		else if (t.classList.contains('rr-dk-nav-ch')) {
			if (t.classList.contains('is-out')) t.remove();
			else t.classList.remove('is-in');
		}
	};

	return (
		<span ref={rootRef} className="rr-dk-nav is-empty" aria-hidden="true" onAnimationEnd={onEnd}>
			<span ref={echoRef} className="rr-dk-nav-echo" />
			<span className="rr-dk-nav-orb">
				<span className="rr-dk-nav-hi" />
			</span>
			<span className="rr-dk-nav-fill" />
			<span className="rr-dk-nav-ring" />
			<span className="rr-dk-nav-eyes">
				<i />
				<i />
			</span>
			<span className="rr-dk-nav-ls">
				<span
					className="rr-dk-nav-slot"
					ref={(el) => {
						slotRefs.current[0] = el;
					}}
				/>
				<span
					className="rr-dk-nav-slot"
					ref={(el) => {
						slotRefs.current[1] = el;
					}}
				/>
			</span>
		</span>
	);
}
