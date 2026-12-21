// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// GUIDED TOUR — a first-run walk through the elements of a screen
// =============================================================================
//
// The one tour every app uses. An app hands it an ordered list of STOPS, each
// a CSS selector plus a title and a sentence or two. The tour dims the page,
// puts a spotlight on the stop's element and shows a card that points at it,
// with Back, Next and Skip. An optional WELCOME card opens the tour and an
// optional FINISH card closes it. A tour that must be seen through to its end
// (`skippable` false) has no Skip, no dismiss link, and ignores Escape.
//
// The tour knows nothing about the screen it explains:
//
//   - A stop whose element is not on the page (a tile the user removed, a
//     control a narrow layout hides) is passed over in the direction of
//     travel, so one list of stops serves every state of the screen.
//   - A stop whose element goes away while it is shown is passed over the
//     same way, so the spotlight never frames an empty spot.
//   - A stop that needs the screen prepared (a hover card opened, a menu
//     unfolded) is announced through `onStop`; the host reacts and the tour
//     follows the element wherever it then appears.
//
// The tour is modal. A blocker over the whole page takes every click, it
// takes focus when it opens and gives it back when it closes, Tab stays inside
// its card, and no key reaches the page under it.
//
// A screen reader hears each stop as it comes up: the card's status line
// reads out the step, its title and its text once the stop's element is
// found, and each card's dialog is described by its text.
//
// Whether to show a tour at all is the app's decision: see `useFirstUse`
// (components/workspace/firstUse), which remembers per app that its
// introduction has been seen.

import React, { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { commonStyles } from '../../themes/styles';
import { Button } from '../button/Button';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Space kept between the spotlight's edge and the element it frames. */
const SPOT_PAD = 8;
/** Space between the spotlight and the card that points at it. */
const TIP_GAP = 20;
/** Closest the card may come to a viewport edge. */
const EDGE = 12;
/** How long a stop waits for its element (or for it to come back) before the tour passes it over. */
const MISSING_MS = 600;
/** Above every host's sticky chrome and the shell's own overlays. */
const Z = 10000;

/** What the tour lays over the page around the spotlight. */
const DIM = 'rgba(14,13,24,0.58)';
/** Covers the whole viewport: four offsets, since Chrome 81-86 and Safari 13-14.0 drop the shorthand that sets them all. */
const COVER = { position: 'fixed', top: 0, right: 0, bottom: 0, left: 0 } as const;
/** Motion for the spotlight and the card as they travel between stops. */
const GLIDE = '0.32s cubic-bezier(.2,.8,.2,1)';

const KEYFRAMES = `
@keyframes rr-tour-pulse { 0% { opacity: 0.9; transform: scale(1); } 100% { opacity: 0; transform: scale(1.06); } }
@keyframes rr-tour-fade { from { opacity: 0; } to { opacity: 1; } }
@keyframes rr-tour-slide { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }
@keyframes rr-tour-pop { from { opacity: 0; transform: translate(-50%, -46%) scale(0.94); } to { opacity: 1; transform: translate(-50%, -50%) scale(1); } }
@media (prefers-reduced-motion: reduce) {
	.rr-tour-spot, .rr-tour-glow, .rr-tour-tip { transition: none !important; }
	.rr-tour-ring, .rr-tour-body, .rr-tour-card, .rr-tour-dim { animation: none !important; }
}
`;

// =============================================================================
// TYPES
// =============================================================================

/** One stop of a tour: an element of the screen and what to say about it. */
export interface IGuidedTourStop {
	/** Stable id, reported through `onStop` while this stop is shown. */
	id: string;
	/** CSS selector of the element; when several match, one spotlight frames them all. */
	selector: string;
	/** The card's heading. */
	title: string;
	/** One or two sentences about the element. */
	text: string;
	/** A small icon beside the heading. */
	icon?: ReactNode;
}

/** The card that opens or closes a tour. */
export interface IGuidedTourCard {
	/** The card's heading. */
	title: string;
	/** One or two sentences under it. */
	text: string;
	/** A large icon above the heading. */
	icon?: ReactNode;
	/** Short labels naming what the tour covers. */
	chips?: readonly string[];
	/** Label of the card's one button. */
	action: string;
	/** Label of the quiet "not now" link; omitted, the card has none. */
	dismiss?: string;
}

/** Props for {@link GuidedTour}. */
export interface IGuidedTourProps {
	/** The stops, in order. */
	stops: readonly IGuidedTourStop[];
	/** Opening card; omitted, the tour starts on its first stop. */
	welcome?: IGuidedTourCard;
	/** Closing card; omitted, the last stop's button ends the tour. */
	finish?: IGuidedTourCard;
	/**
	 * Called with the id of the stop being shown, and with null on the
	 * welcome and finish cards. A host uses it to prepare the screen for a
	 * stop, such as opening the hover card the stop points at.
	 */
	onStop?: (stopId: string | null) => void;
	/**
	 * Called once when the tour ends.
	 *
	 * @param completed - True when the user went through to the end, false when they skipped.
	 */
	onClose: (completed: boolean) => void;
	/**
	 * Whether the user may leave the tour before its end. Default true: a
	 * Skip button on each stop, the cards' `dismiss` link, and Escape. False:
	 * none of these, so the tour ends only through its last button.
	 */
	skippable?: boolean;
}

/** Where the tour is: its opening card, a stop by index, or its closing card. */
type Phase = 'welcome' | 'finish' | number;

/** A viewport rectangle. */
interface IRect {
	left: number;
	top: number;
	width: number;
	height: number;
}

/** Where the card sits and where its arrow points from. */
interface ITipPlace {
	left: number;
	top: number;
	/** The card edge the arrow sits on (the edge facing the element). */
	arrow: 'top' | 'bottom' | 'left';
	/** The arrow's offset along that edge. */
	offset: number;
	/** False on the card's first placement, which jumps there: gliding would fly it in from off-screen. */
	glide: boolean;
}

// =============================================================================
// STYLES
// =============================================================================

const S = {
	/** Swallows every click on the page while the tour is open. */
	block: { ...COVER, zIndex: Z } as CSSProperties,
	/** The same, dimmed: behind the welcome and finish cards, which have no spotlight. */
	dim: { ...COVER, zIndex: Z, backgroundColor: DIM, WebkitBackdropFilter: 'blur(2px)', backdropFilter: 'blur(2px)', animation: 'rr-tour-fade 0.25s ease' } as CSSProperties,
	/**
	 * The lit window: its huge shadow is what dims the rest of the page. Plain
	 * colours only: one value an older browser cannot read drops the whole
	 * shadow, and with it the dim.
	 */
	spot: {
		position: 'fixed',
		zIndex: Z + 1,
		borderRadius: 16,
		pointerEvents: 'none',
		boxShadow: `0 0 0 9999px ${DIM}, 0 0 0 2px rgba(255,255,255,0.95)`,
		transition: `left ${GLIDE}, top ${GLIDE}, width ${GLIDE}, height ${GLIDE}`,
	} as CSSProperties,
	/** The brand glow around the spotlight, drawn under the spotlight's dim; its opacity tints the brand colour in every browser. */
	glow: {
		position: 'fixed',
		zIndex: Z,
		borderRadius: 16,
		pointerEvents: 'none',
		boxShadow: '0 0 26px 6px var(--rr-brand)',
		opacity: 0.55,
		transition: `left ${GLIDE}, top ${GLIDE}, width ${GLIDE}, height ${GLIDE}`,
	} as CSSProperties,
	/** The slow ring that breathes around the spotlight. */
	ring: { position: 'absolute', top: -5, right: -5, bottom: -5, left: -5, border: '2px solid var(--rr-brand)', borderRadius: 20, animation: 'rr-tour-pulse 1.8s ease-out infinite' } as CSSProperties,
	/** The card that explains the lit element. */
	tip: {
		position: 'fixed',
		zIndex: Z + 2,
		width: 368,
		maxWidth: `calc(100vw - ${EDGE * 2}px)`,
		boxSizing: 'border-box',
		padding: '18px 20px 16px',
		borderRadius: 16,
		backgroundColor: 'var(--rr-bg-paper)',
		color: 'var(--rr-text-primary)',
		fontFamily: 'var(--rr-font-family)',
		boxShadow: '0 24px 60px rgba(14,13,24,0.38), 0 2px 6px rgba(14,13,24,0.12)',
		transition: `left ${GLIDE}, top ${GLIDE}`,
	} as CSSProperties,
	arrow: { position: 'absolute', width: 16, height: 16, borderRadius: 3, backgroundColor: 'var(--rr-bg-paper)', transform: 'rotate(45deg)' } as CSSProperties,
	body: { animation: 'rr-tour-slide 0.28s ease' } as CSSProperties,
	// Margins, not flex gap, space the rows below: flex gap is Chrome 84 and Safari 14.1.
	head: { display: 'flex', alignItems: 'center', marginBottom: 8 } as CSSProperties,
	icon: {
		// Its own stacking context, so its wash sits behind the icon and above the card.
		position: 'relative',
		zIndex: 0,
		width: 40,
		height: 40,
		flexShrink: 0,
		marginRight: 12,
		borderRadius: 11,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		color: 'var(--rr-brand)',
	} as CSSProperties,
	/** A faint brand tint behind an icon or a chip: the brand colour at a low opacity, which every browser draws. */
	wash: { position: 'absolute', top: 0, right: 0, bottom: 0, left: 0, zIndex: -1, borderRadius: 'inherit', backgroundColor: 'var(--rr-brand)', opacity: 0.14, pointerEvents: 'none' } as CSSProperties,
	// Not the brand colour: as small text on the card it is too faint in some themes.
	step: { fontSize: 11, fontWeight: 700, letterSpacing: '0.09em', textTransform: 'uppercase', color: 'var(--rr-text-primary)' } as CSSProperties,
	title: { margin: 0, fontSize: 18, fontWeight: 700, lineHeight: 1.25, letterSpacing: -0.2 } as CSSProperties,
	text: { margin: '0 0 16px', fontSize: 14.5, lineHeight: 1.55, color: 'var(--rr-text-secondary)' } as CSSProperties,
	/** The dots take the free space; Back and Next sit after them. */
	foot: { display: 'grid', gridTemplateColumns: '1fr', gridAutoFlow: 'column', gridAutoColumns: 'max-content', alignItems: 'center', columnGap: 8 } as CSSProperties,
	dots: { display: 'flex', alignItems: 'center' } as CSSProperties,
	dot: { width: 6, height: 6, marginRight: 5, borderRadius: 3, backgroundColor: 'var(--rr-border)', transition: 'all 0.25s ease' } as CSSProperties,
	dotDone: { backgroundColor: 'var(--rr-brand)', opacity: 0.45 } as CSSProperties,
	dotOn: { width: 20, backgroundColor: 'var(--rr-brand)' } as CSSProperties,
	skipWrap: { marginLeft: 'auto', paddingLeft: 12, alignSelf: 'flex-start' } as CSSProperties,
	/** The welcome and finish cards. */
	card: {
		position: 'fixed',
		zIndex: Z + 2,
		left: '50%',
		top: '50%',
		transform: 'translate(-50%, -50%)',
		width: 460,
		maxWidth: '92vw',
		boxSizing: 'border-box',
		padding: '38px 36px 30px',
		borderRadius: 22,
		textAlign: 'center',
		backgroundColor: 'var(--rr-bg-paper)',
		color: 'var(--rr-text-primary)',
		fontFamily: 'var(--rr-font-family)',
		boxShadow: '0 30px 80px rgba(14,13,24,0.45)',
		animation: 'rr-tour-pop 0.32s cubic-bezier(.2,.9,.3,1.2)',
	} as CSSProperties,
	hero: {
		width: 84,
		height: 84,
		margin: '0 auto 20px',
		borderRadius: 26,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		// Neutral, so an app's own mark keeps its colours on it.
		color: 'var(--rr-text-primary)',
		backgroundColor: 'var(--rr-bg-surface-alt)',
		boxShadow: '0 12px 28px rgba(14,13,24,0.14)',
	} as CSSProperties,
	cardTitle: { margin: '0 0 8px', fontSize: 26, fontWeight: 800, letterSpacing: -0.5 } as CSSProperties,
	cardText: { margin: '0 auto 24px', maxWidth: 340, fontSize: 15, lineHeight: 1.55, color: 'var(--rr-text-secondary)' } as CSSProperties,
	// Each chip's 4px margin makes the 8px between chips.
	chips: { display: 'flex', justifyContent: 'center', flexWrap: 'wrap', margin: '-12px 0 20px' } as CSSProperties,
	chip: {
		position: 'relative',
		zIndex: 0,
		margin: 4,
		padding: '4px 11px',
		borderRadius: 999,
		fontSize: 12.5,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,
	cardActions: { display: 'grid', justifyItems: 'center', rowGap: 10 } as CSSProperties,
};

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The viewport box around every element a selector matches.
 *
 * @param selector - The stop's CSS selector.
 * @returns The box, or null when nothing matches or the match takes no space.
 */
function rectOf(selector: string): IRect | null {
	const rects = [...document.querySelectorAll(selector)].map((el) => el.getBoundingClientRect()).filter((r) => r.width > 0 && r.height > 0);
	if (!rects.length) return null;
	const left = Math.min(...rects.map((r) => r.left));
	const top = Math.min(...rects.map((r) => r.top));
	const right = Math.max(...rects.map((r) => r.right));
	const bottom = Math.max(...rects.map((r) => r.bottom));
	return { left, top, width: right - left, height: bottom - top };
}

/** True when two boxes are the same to the pixel. */
function sameRect(a: IRect | null, b: IRect): boolean {
	return !!a && Math.round(a.left) === Math.round(b.left) && Math.round(a.top) === Math.round(b.top) && Math.round(a.width) === Math.round(b.width) && Math.round(a.height) === Math.round(b.height);
}

/**
 * Where the card goes: under the element when there is room, over it
 * otherwise, beside it as a last resort.
 *
 * @param rect - The lit element.
 * @param width - The card's measured width.
 * @param height - The card's measured height.
 * @returns The card's position and its arrow.
 */
function placeTip(rect: IRect, width: number, height: number): Omit<ITipPlace, 'glide'> {
	const below = rect.top + rect.height + SPOT_PAD + TIP_GAP;
	const above = rect.top - SPOT_PAD - TIP_GAP - height;
	const fitsBelow = below + height < window.innerHeight - EDGE;
	const fitsAbove = above >= EDGE;
	if (fitsBelow || fitsAbove) {
		// Left edges line up, unless the element is narrower than the card: then they share a centre.
		const left = Math.max(EDGE, Math.min(window.innerWidth - width - EDGE, rect.left + Math.min(0, (rect.width - width) / 2)));
		const offset = Math.max(22, Math.min(width - 38, rect.left + rect.width / 2 - left - 8));
		return { left, top: fitsBelow ? below : above, arrow: fitsBelow ? 'top' : 'bottom', offset };
	}
	const top = Math.max(EDGE, Math.min(window.innerHeight - height - EDGE, rect.top));
	const left = Math.min(window.innerWidth - width - EDGE, rect.left + rect.width + SPOT_PAD + TIP_GAP);
	return { left, top, arrow: 'left', offset: Math.max(22, Math.min(height - 38, rect.top + rect.height / 2 - top - 8)) };
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * A guided tour over the current screen. Mount it to start the tour; it calls
 * `onClose` when the user finishes or skips, and the host unmounts it.
 *
 * @param props - {@link IGuidedTourProps}.
 * @returns The tour, drawn over the whole page.
 */
export function GuidedTour({ stops, welcome, finish, onStop, onClose, skippable = true }: IGuidedTourProps): React.ReactElement | null {
	const [phase, setPhase] = useState<Phase>(welcome ? 'welcome' : 0);
	const [rect, setRect] = useState<IRect | null>(null);
	const [place, setPlace] = useState<ITipPlace | null>(null);
	const tipRef = useRef<HTMLDivElement>(null);
	const cardRef = useRef<HTMLDivElement>(null);
	// The stop whose element was found, for the status line: a stop passed over is never read out.
	const [heard, setHeard] = useState<number | null>(null);
	const stepId = useId();
	const textId = useId();
	// The way the user is travelling: a stop with no element is passed over that way.
	const dirRef = useRef<1 | -1>(1);
	// Latest callbacks, so the effects below do not restart when a host passes new closures.
	const onStopRef = useRef(onStop);
	onStopRef.current = onStop;
	const onCloseRef = useRef(onClose);
	onCloseRef.current = onClose;

	/** Go to stop `index`, or off either end of the list. */
	const go = useCallback(
		(index: number, dir: 1 | -1) => {
			dirRef.current = dir;
			if (index < 0) setPhase(welcome ? 'welcome' : 0);
			else if (index >= stops.length) {
				if (finish) setPhase('finish');
				else onCloseRef.current(true);
			} else setPhase(index);
		},
		[stops.length, welcome, finish],
	);

	// Tell the host which stop is up, so it can prepare the screen for it.
	useEffect(() => {
		onStopRef.current?.(typeof phase === 'number' ? (stops[phase]?.id ?? null) : null);
	}, [phase, stops]);
	useEffect(() => () => onStopRef.current?.(null), []);

	// Each stop is read afresh: the status line empties as the tour moves and fills once the next stop is found.
	useEffect(() => {
		setHeard(null);
	}, [phase]);

	// Follow the stop's element every frame: it may appear a moment after the
	// host prepares the screen, and it moves when the page scrolls or resizes.
	useEffect(() => {
		if (typeof phase !== 'number') {
			setRect(null);
			// The card goes with it: back on a stop it is measured and placed afresh.
			setPlace(null);
			return;
		}
		const stop = stops[phase];
		if (!stop) return;
		const started = performance.now();
		let seen = false;
		// When the element was last found: one that goes away is waited for as long as one that has not come yet.
		let found = started;
		let frame = 0;
		const tick = (): void => {
			const next = rectOf(stop.selector);
			const now = performance.now();
			if (next) {
				if (!seen) {
					seen = true;
					setHeard(phase);
					document.querySelector(stop.selector)?.scrollIntoView({ block: 'nearest' });
				}
				found = now;
				setRect((prev) => (sameRect(prev, next) ? prev : next));
			} else if (now - found > MISSING_MS) {
				// Not on this screen, or gone from it: pass it over the way the user is travelling.
				go(phase + dirRef.current, dirRef.current);
				return;
			}
			frame = requestAnimationFrame(tick);
		};
		frame = requestAnimationFrame(tick);
		return () => cancelAnimationFrame(frame);
	}, [phase, stops, go]);

	// The card is placed once it has been measured with this stop's text in it.
	useLayoutEffect(() => {
		const tip = tipRef.current;
		if (!rect || !tip) return;
		const at = placeTip(rect, tip.offsetWidth, tip.offsetHeight);
		setPlace((prev) => ({ ...at, glide: prev !== null }));
	}, [rect, phase]);

	// True once the card is on screen: the welcome or finish card at once, a stop's card once its element is found.
	const shown = typeof phase !== 'number' || !!rect;

	// Focus moves into the tour when it opens and back where it was when it closes.
	useEffect(() => {
		const before = typeof document === 'undefined' ? null : document.activeElement;
		return () => {
			const now = document.activeElement;
			// Only when focus is still the tour's (now gone) or nowhere: a host that moved it on keeps its choice.
			if ((!now || now === document.body) && before instanceof HTMLElement && before.isConnected) before.focus();
		};
	}, []);

	// Each card, as it comes up, puts focus on its main button: the welcome or finish action, a stop's Next.
	useEffect(() => {
		if (!shown) return;
		const box = typeof phase === 'number' ? tipRef.current : cardRef.current;
		const buttons = box?.querySelectorAll<HTMLButtonElement>('button:not([disabled])');
		if (!buttons || !buttons.length) return;
		// preventScroll: the card may still be parked off-screen while it is measured
		(typeof phase === 'number' ? buttons[buttons.length - 1] : buttons[0]).focus({ preventScroll: true });
	}, [phase, shown]);

	// Keys belong to the tour while it is open: Escape skips (when it may), the arrow keys
	// travel, Tab stays in the card. Caught before anything on the page sees
	// them (capture phase on window), so a control under the dim never acts on
	// one, and a shell overlay's own Escape does not close along with the tour.
	useEffect(() => {
		const onKey = (e: KeyboardEvent): void => {
			const stopIndex = typeof phase === 'number' ? phase : null;
			const box = stopIndex === null ? cardRef.current : tipRef.current;
			const own = e.key === 'Escape' || e.key === 'Tab' || (stopIndex !== null && (e.key === 'ArrowRight' || e.key === 'ArrowLeft'));
			// step: any other key on the tour's own card (Enter on a button) goes through; one aimed at the page never reaches it
			if (!own && box && e.target instanceof Node && box.contains(e.target)) return;
			e.stopPropagation();
			// step: a Ctrl or Cmd shortcut aimed at the page still reaches the browser
			if (!own && (e.ctrlKey || e.metaKey)) return;
			e.preventDefault();
			if (e.key === 'Escape') {
				if (skippable) onCloseRef.current(false);
			} else if (stopIndex !== null && e.key === 'ArrowRight') go(stopIndex + 1, 1);
			else if (stopIndex !== null && e.key === 'ArrowLeft') go(stopIndex - 1, -1);
			else if (e.key === 'Tab' && box) {
				const buttons = box.querySelectorAll<HTMLButtonElement>('button:not([disabled])');
				if (!buttons.length) return;
				const at = Array.prototype.indexOf.call(buttons, document.activeElement) as number;
				const to = at < 0 ? (e.shiftKey ? buttons.length - 1 : 0) : (at + (e.shiftKey ? -1 : 1) + buttons.length) % buttons.length;
				buttons[to].focus({ preventScroll: true });
			}
		};
		window.addEventListener('keydown', onKey, true);
		return () => window.removeEventListener('keydown', onKey, true);
	}, [phase, go, skippable]);

	if (typeof document === 'undefined') return null;

	// --- Welcome and finish cards ------------------------------------------------
	if (typeof phase !== 'number') {
		const card = phase === 'welcome' ? welcome : finish;
		if (!card) return null;
		const act = phase === 'welcome' ? () => go(0, 1) : () => onClose(true);
		return createPortal(
			<>
				<style>{KEYFRAMES}</style>
				<div className="rr-tour-dim" style={S.dim} />
				{/* Raw dialog element: the shell's Modal has a title bar and a footer row, and this card is neither (a hero icon, chips, one action). */}
				<div ref={cardRef} className="rr-tour-card" style={S.card} role="dialog" aria-modal="true" aria-label={card.title} aria-describedby={textId}>
					{card.icon && <div style={S.hero}>{card.icon}</div>}
					<h2 style={S.cardTitle}>{card.title}</h2>
					<p id={textId} style={S.cardText}>
						{card.text}
					</p>
					{card.chips && card.chips.length > 0 && (
						<div style={S.chips}>
							{card.chips.map((chip) => (
								<span key={chip} style={S.chip}>
									<span aria-hidden="true" style={S.wash} />
									{chip}
								</span>
							))}
						</div>
					)}
					<div style={S.cardActions}>
						<Button onClick={act}>{card.action}</Button>
						{skippable && card.dismiss && (
							<Button variant="ghost" small onClick={() => onClose(false)}>
								{card.dismiss}
							</Button>
						)}
					</div>
				</div>
			</>,
			document.body,
		);
	}

	// --- A stop ------------------------------------------------------------------
	const stop = stops[phase];
	if (!stop) return null;
	const last = phase === stops.length - 1;
	// Until the element is found there is nothing to point at: only the dimmed click blocker shows.
	const arrowStyle: CSSProperties | null = place
		? place.arrow === 'top'
			? { top: -7, left: place.offset }
			: place.arrow === 'bottom'
				? { bottom: -7, left: place.offset }
				: { left: -7, top: place.offset }
		: null;
	// The spotlight's box, a little larger than the element it frames.
	const spotBox = rect ? { left: rect.left - SPOT_PAD, top: rect.top - SPOT_PAD, width: rect.width + SPOT_PAD * 2, height: rect.height + SPOT_PAD * 2 } : null;
	return createPortal(
		<>
			<style>{KEYFRAMES}</style>
			{/* Dimmed until the spotlight takes over, so the page does not flash undimmed between the welcome card and the first stop. */}
			<div style={rect ? S.block : { ...S.block, backgroundColor: DIM }} />
			{spotBox && <div className="rr-tour-glow" style={{ ...S.glow, ...spotBox }} />}
			{spotBox && (
				<div className="rr-tour-spot" style={{ ...S.spot, ...spotBox }}>
					<div className="rr-tour-ring" style={S.ring} />
				</div>
			)}
			{rect && (
				// Raw dialog element: the shell has no anchored coach-mark or spotlight control (Modal is centred; AnchoredPopup has no arrow and no page dimming).
				<div
					ref={tipRef}
					className="rr-tour-tip"
					role="dialog"
					aria-modal="true"
					aria-label={stop.title}
					aria-describedby={`${stepId} ${textId}`}
					// Measured off-screen first, then placed: the card never shows at a stale position, and it glides only from one place to the next.
					style={{ ...S.tip, ...(place ? { left: place.left, top: place.top } : { left: -9999, top: -9999 }), ...(place?.glide ? null : { transition: 'none' }) }}
				>
					{arrowStyle && <span style={{ ...S.arrow, ...arrowStyle }} />}
					{/* Read out on each stop. It sits outside the stop's body, which is drawn afresh for each stop: a status line that changes is read, one put in already holding its text usually is not. */}
					<span role="status" aria-live="polite" aria-atomic="true" style={commonStyles.srOnly}>
						{heard === phase ? `Step ${phase + 1} of ${stops.length}. ${stop.title}. ${stop.text}` : ''}
					</span>
					<div key={stop.id} className="rr-tour-body" style={S.body}>
						<div style={S.head}>
							{stop.icon && (
								<span style={S.icon}>
									<span aria-hidden="true" style={S.wash} />
									{stop.icon}
								</span>
							)}
							<div>
								<div id={stepId} style={S.step}>
									Step {phase + 1} of {stops.length}
								</div>
								<h3 style={S.title}>{stop.title}</h3>
							</div>
							{skippable && (
								<span style={S.skipWrap}>
									<Button variant="ghost" small onClick={() => onClose(false)}>
										Skip tour
									</Button>
								</span>
							)}
						</div>
						<p id={textId} style={S.text}>
							{stop.text}
						</p>
						<div style={S.foot}>
							<span style={S.dots} aria-hidden="true">
								{stops.map((s, i) => (
									<span key={s.id} style={{ ...S.dot, ...(i < phase ? S.dotDone : null), ...(i === phase ? S.dotOn : null) }} />
								))}
							</span>
							{phase > 0 && (
								// Ghost, not secondary: the brand colour is too faint as text on the card in some themes.
								<Button variant="ghost" onClick={() => go(phase - 1, -1)}>
									Back
								</Button>
							)}
							<Button onClick={() => go(phase + 1, 1)}>{last ? 'Finish' : 'Next'}</Button>
						</div>
					</div>
				</div>
			)}
		</>,
		document.body,
	);
}
