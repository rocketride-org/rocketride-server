// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * How Builder's start screen gives way to the chat (AgentStartScreen.leave): the typed words rise as the person's
 * message, the emptied box drops to its place under the thread, and the mascot watches it land and hops into the
 * thinking row. Decoration only: the message is already on its way and the chat already drawn, so the box takes typing
 * from the first frame. What flies is a copy in a layer over the conversation, or a drawn part under a transform that
 * ends on its own place; both are taken away at the end. A part it cannot find or measure means no transition, and the
 * conversation then draws its own short slide.
 */

import { reducedMotion } from 'shared/components/catalog/catalogStyles';
import { STOP_MARK } from 'shared/tools/agent/AgentConversation';
import { SHELF } from './StartShelf';

// =============================================================================
// TIMELINE
// =============================================================================

/** The whole transition, in ms. */
const TOTAL = 1160;
/** The fade for a person who asked for reduced motion. */
const REDUCED_MS = 160;

type Span = readonly [from: number, to: number];
type Ease = (x: number) => number;

const CLEAR: Span = [0, 150]; // the heading and what is under the box go
const WRAP: Span = [0, 170]; // the words find their lines
const RISE: Span = [30, 470]; // the message climbs
const FALL: Span = [90, 410]; // the empty box drops
const PRESS: Span = [410, 480]; // its weight goes into its place
const EASE_BACK: Span = [480, 680]; // and comes back
const RESIZE: Span = [90, 400]; // it takes the composer's width
const STRIP: Span = [690, 900]; // the keep-open strip opens
const CROUCH: Span = [450, 590];
const HOP: Span = [590, 960];
const LAND: Span = [960, 1110];

/** A cubic-bezier easing as a function, for frames that add several moves together. */
function bezier(x1: number, y1: number, x2: number, y2: number): Ease {
	const at = (a: number, b: number, u: number): number => 3 * a * u * (1 - u) ** 2 + 3 * b * u * u * (1 - u) + u ** 3;
	return (x) => {
		if (x <= 0) return 0;
		if (x >= 1) return 1;
		let lo = 0;
		let hi = 1;
		for (let i = 0; i < 20; i++) {
			const u = (lo + hi) / 2;
			if (at(x1, x2, u) < x) lo = u;
			else hi = u;
		}
		return at(y1, y2, (lo + hi) / 2);
	};
}

/** The shell's EASE (packages/shell/src/themes/styles.ts). */
const OUT = bezier(0.2, 0.8, 0.2, 1);
const IN_OUT = bezier(0.45, 0, 0.2, 1);
const GRAVITY = bezier(0.5, 0, 0.8, 0.72);
const CLIMB = bezier(0.35, 0, 0.1, 1);
const PUSH = bezier(0.1, 0.7, 0.4, 1);
const LEAP = bezier(0.3, 0.1, 0.45, 1);
const SHRINK = bezier(0.4, 0, 0.4, 1);

/** How far through `span` the time `t` is, 0 to 1, eased. */
const during = (t: number, [from, to]: Span, ease: Ease = (x) => x): number => ease(Math.min(1, Math.max(0, (t - from) / (to - from))));
const mix = (a: number, b: number, k: number): number => a + (b - a) * k;
/** Up and back down over `span`. */
const bump = (t: number, span: Span, ease?: Ease): number => Math.sin(Math.PI * during(t, span, ease));

// =============================================================================
// PARTS
// =============================================================================

/** The corner of the travelling frame: the composer's own radius. */
const CORNER = 12;
/** Past this many words the message climbs as one piece. */
const MAX_WORDS = 60;

/**
 * The travelling frame is eight border pieces over a cross of two slabs, so it changes size by transforms alone and
 * its corners and lines keep their shape.
 */
const DROP_CSS = `
.rr-drop { position: absolute; top: 0; right: 0; bottom: 0; left: 0; overflow: hidden; pointer-events: none; color: var(--rr-text-primary); }
.rr-drop .rr-stage-in { animation: none; }
.rr-drop-box, .rr-drop-line { position: absolute; pointer-events: none; }
.rr-drop-box { z-index: -1; }
.rr-drop-line { top: 0; right: 0; bottom: 0; left: 0; }
.rr-drop-box i { position: absolute; box-sizing: border-box; transform-origin: 0 0; }
.rr-drop-slab { background: var(--rr-bg-card); }
`;

type Point = readonly [x: number, y: number];
const rectOf = (el: Element): DOMRect => el.getBoundingClientRect();
const middle = (r: DOMRect): Point => [r.left + r.width / 2, r.top + r.height / 2];

/** Where each word of a drawn text is on screen. */
function wordRects(host: Element): DOMRect[] {
	const text = host.firstChild;
	if (!(text instanceof Text)) return [];
	const range = document.createRange();
	return Array.from(text.data.matchAll(/\S+/g), (word) => {
		range.setStart(text, word.index!);
		range.setEnd(text, word.index! + word[0].length);
		return range.getBoundingClientRect();
	});
}

/** Where each word of a text box is on screen (only the first one of a long text), read from a copy laid out as the box is. */
function wordPlaces(field: HTMLTextAreaElement): Point[] {
	const look = getComputedStyle(field);
	const copy = document.createElement('div');
	Object.assign(copy.style, { position: 'fixed', top: '0', left: '0', visibility: 'hidden', boxSizing: 'border-box', width: `${field.clientWidth}px`, padding: look.padding, fontFamily: look.fontFamily, fontSize: look.fontSize, fontWeight: look.fontWeight, letterSpacing: look.letterSpacing, lineHeight: look.lineHeight, whiteSpace: 'pre-wrap', overflowWrap: 'break-word' });
	const parts = field.value.split(/\s+/).filter(Boolean);
	copy.textContent = parts.length > MAX_WORDS ? parts[0] : field.value;
	field.parentElement!.appendChild(copy);
	const box = rectOf(field);
	const from = rectOf(copy);
	const places = wordRects(copy).map((word): Point => {
		const [x, y] = middle(word);
		return [x - from.left + box.left, y - from.top + box.top - field.scrollTop];
	});
	copy.remove();
	return places;
}

/** The start screen as it was when the message was sent. */
function readStart(root: HTMLElement) {
	const box = root.querySelector<HTMLElement>('.rr-start-box');
	const field = box?.querySelector('textarea');
	const screen = box?.parentElement?.parentElement;
	const mascot = root.querySelector<HTMLElement>('.rr-start-mascot');
	const buttons = box?.querySelectorAll('button');
	const send = buttons?.[buttons.length - 1];
	if (!box || !field || !screen || !mascot || !send) return undefined;
	const words = wordPlaces(field);
	const place = rectOf(box);
	if (words.length === 0 || place.width === 0) return undefined;
	const chip = send.parentElement?.previousElementSibling;

	// step: a copy of the screen to fade, without its box (whose text field must not be mistaken for the composer's) and mascot
	const copy = screen.cloneNode(true) as HTMLElement;
	const emptyBox = copy.querySelector<HTMLElement>('.rr-start-box')!;
	emptyBox.textContent = '';
	Object.assign(emptyBox.style, { height: `${place.height}px`, boxSizing: 'border-box', visibility: 'hidden' });
	const flyer = copy.querySelector<HTMLElement>('.rr-start-mascot')!;
	flyer.remove();
	flyer.style.transform = 'none';
	copy.style.overflow = 'hidden';
	return {
		words,
		box: place,
		line: getComputedStyle(box).borderTopColor,
		send: { at: rectOf(send), copy: send.cloneNode(true) as HTMLElement },
		chip: chip ? { at: rectOf(chip), copy: chip.cloneNode(true) as HTMLElement } : undefined,
		mascot: { at: rectOf(mascot), copy: flyer },
		screen: { at: rectOf(screen), copy, scrolled: screen.scrollTop, shelf: screen.querySelector(`.${SHELF}`)?.scrollLeft ?? 0 },
	};
}

/** The chat's parts that the transition ends on, found by how the shell's ChatView draws a first message and its running turn. */
function readChat(root: HTMLElement) {
	const field = root.querySelector<HTMLTextAreaElement>('textarea[rows="1"]');
	const box = field?.parentElement;
	const dock = box?.parentElement;
	const [row, segment] = Array.from(dock?.previousElementSibling?.firstElementChild?.children ?? []);
	const bubble = row?.firstElementChild as HTMLElement | null | undefined;
	const [avatarCell, reply] = Array.from(segment?.children ?? []);
	const avatar = avatarCell?.firstElementChild;
	const bar = box?.lastElementChild;
	const stop = bar?.querySelector(`[${STOP_MARK}]`);
	if (!field || !box || !dock || !bubble?.querySelector('p') || !avatar || !reply || !bar || !stop) return undefined;
	const chip = bar.lastElementChild?.firstElementChild;
	// the notice on the box's top edge, when there is one, is the one thing between the text and the bar
	const strip = field.nextElementSibling === bar ? undefined : (field.nextElementSibling as HTMLElement);
	return { field, box, dock, bubble, avatar, reply, stop, chip: chip?.contains(stop) ? undefined : chip, modes: bar.firstElementChild, strip };
}

// =============================================================================
// THE TRANSITION
// =============================================================================

type Start = NonNullable<ReturnType<typeof readStart>>;
type Chat = NonNullable<ReturnType<typeof readChat>>;

function drop(root: HTMLElement, start: Start, chat: Chat): void {
	const running: Animation[] = [];
	/** Samples `frame` at 60 a second into one animation of the whole length. */
	const play = (el: Element, frame: (t: number) => Keyframe): void => {
		const steps = Math.ceil((TOTAL * 60) / 1000);
		const frames = Array.from({ length: steps + 1 }, (_, i) => frame((i / steps) * TOTAL));
		running.push(el.animate(frames, { duration: TOTAL, fill: 'both' }));
	};

	// step: every place is read before anything is added or moved
	const page = rectOf(root);
	const S = start.box;
	const D = rectOf(chat.box);
	const stripHeight = chat.strip ? rectOf(chat.strip).height : 0;
	const bubbleAt = rectOf(chat.bubble);
	const words = wordRects(chat.bubble.querySelector('p')!);
	if (words.length === 0) throw new Error('the message has no words on screen');
	const stopAt = rectOf(chat.stop);
	const avatarAt = middle(rectOf(chat.avatar));
	const chipAt = chat.chip && middle(rectOf(chat.chip));
	const bubbleLook = getComputedStyle(chat.bubble);
	const bubbleFont = bubbleLook.fontFamily;
	const bubbleGround = bubbleLook.backgroundColor;

	const layer = document.createElement('div');
	layer.className = 'rr-drop';
	layer.setAttribute('aria-hidden', 'true');
	layer.setAttribute('inert', '');
	const css = document.createElement('style');
	css.textContent = DROP_CSS;
	layer.appendChild(css);
	/** Puts a copy in the layer at a place on screen. */
	const put = (el: HTMLElement, at: DOMRect): HTMLElement => {
		Object.assign(el.style, { position: 'absolute', boxSizing: 'border-box', margin: '0', maxWidth: 'none', left: `${at.left - page.left}px`, top: `${at.top - page.top}px`, width: `${at.width}px`, height: `${at.height}px` });
		layer.appendChild(el);
		return el;
	};
	const frame = document.createElement('div');
	frame.className = 'rr-drop-box';

	let watcher: ResizeObserver | undefined;
	let ended = false;
	/** Leaves the chat as it is drawn: at the end, and at once when something changes size under the flight. */
	const end = (): void => {
		if (ended) return;
		ended = true;
		watcher?.disconnect();
		for (const animation of running) animation.cancel();
		layer.remove();
		frame.remove();
		chat.dock.style.position = chat.dock.style.isolation = chat.box.style.overflow = '';
		if (chat.strip) chat.strip.style.borderRadius = '';
	};

	try {
		root.appendChild(layer);

		// ---- what the start screen leaves behind fades
		const screen = put(start.screen.copy, start.screen.at);
		screen.scrollTop = start.screen.scrolled;
		const shelf = screen.querySelector(`.${SHELF}`);
		if (shelf) shelf.scrollLeft = start.screen.shelf;
		play(screen, (t) => ({ opacity: 1 - during(t, CLEAR, OUT), transform: `translateY(${-6 * during(t, CLEAR, OUT)}px)` }));

		// ---- the message: one climb for all its words, and each word's own way to its line
		const message = put(chat.bubble.cloneNode(true) as HTMLElement, bubbleAt);
		message.style.fontFamily = bubbleFont;
		message.style.backgroundColor = 'transparent';
		const ground = document.createElement('div');
		Object.assign(ground.style, { position: 'absolute', top: '0', right: '0', bottom: '0', left: '0', zIndex: '-1', borderRadius: 'inherit', backgroundColor: bubbleGround });
		message.appendChild(ground);
		// it passes in front of the mascot
		message.style.zIndex = '1';
		const places = words.map(middle);
		const climb: Point = [start.words[0][0] - places[0][0], start.words[0][1] - places[0][1]];
		play(chat.bubble, () => ({ opacity: 0 }));
		play(message, (t) => {
			const left = 1 - during(t, RISE, CLIMB);
			return { transform: `translate(${climb[0] * left}px,${climb[1] * left}px)` };
		});
		// its ground, and a long message's Show more, arrive under way
		for (const el of [ground, ...message.querySelectorAll('button')]) play(el, (t) => ({ opacity: during(t, [50, 170], OUT) }));
		// a key taken out of the message leaves other words than were typed, and a word cut over two lines has no one place:
		// those climb as one piece
		if (words.length === start.words.length && words.every((word) => word.height < words[0].height * 1.5)) {
			const text = message.querySelector('p')!;
			const said = text.textContent!.match(/\S+/g)!;
			text.textContent = '';
			// words typed over several lines would cross each other on the way: those fade over to their new place
			const several = start.words.some(([, y]) => Math.abs(y - start.words[0][1]) > 1);
			words.forEach((at, i) => {
				const word = text.appendChild(document.createElement('span'));
				word.textContent = said[i];
				Object.assign(word.style, { position: 'absolute', left: `${at.left - bubbleAt.left}px`, top: `${at.top - bubbleAt.top}px`, lineHeight: `${at.height}px`, whiteSpace: 'pre' });
				const x = start.words[i][0] - places[i][0] - climb[0];
				const y = start.words[i][1] - places[i][1] - climb[1];
				if (Math.abs(x) + Math.abs(y) < 0.5) return;
				// a line's own height differs a little between the two: that much is moved, never faded
				if (several && Math.abs(x) + Math.abs(y) > at.height / 2) play(word, (t) => (t < 90 ? { opacity: 1 - during(t, [0, 75]), transform: `translate(${x}px,${y}px)` } : { opacity: during(t, [110, 230]), transform: 'none' }));
				else play(word, (t) => ({ transform: `translate(${x * (1 - during(t, [60, 260], IN_OUT))}px,${y * (1 - during(t, WRAP, OUT))}px)` }));
			});
		}

		// ---- the box: its four edges over time
		const edges = (t: number) => {
			const x = during(t, RESIZE, IN_OUT);
			const y = during(t, FALL, GRAVITY);
			const push = during(t, PRESS, PUSH) * (1 - during(t, EASE_BACK, IN_OUT));
			return {
				l: mix(S.left, D.left, x) - D.left,
				r: mix(S.right, D.right, x) - D.right,
				b: mix(S.bottom, D.bottom, y) + 3 * push - D.bottom,
				t: mix(S.top, D.top + stripHeight, y) + 8 * push - stripHeight * during(t, STRIP, OUT) - D.top,
			};
		};
		type Edges = ReturnType<typeof edges>;
		const innerWidth = D.width - 2 * CORNER;
		const innerHeight = D.height - 2 * CORNER;
		const wide = (e: Edges): number => (innerWidth + e.r - e.l) / innerWidth;
		const tall = (e: Edges): number => (innerHeight + e.b - e.t) / innerHeight;
		const piece = (host: HTMLElement, style: Partial<CSSStyleDeclaration>, move: (e: Edges) => string): HTMLElement => {
			const el = host.appendChild(document.createElement('i'));
			Object.assign(el.style, style);
			play(el, (t) => ({ transform: move(edges(t)) }));
			return el;
		};
		// it lies behind the composer's own text and buttons, whose box is drawn without its frame meanwhile
		const dockAt = rectOf(chat.dock);
		Object.assign(chat.dock.style, { position: 'relative', isolation: 'isolate' });
		Object.assign(frame.style, { left: `${D.left - dockAt.left}px`, top: `${D.top - dockAt.top}px`, width: `${D.width}px`, height: `${D.height}px` });
		chat.dock.insertBefore(frame, chat.dock.firstChild);
		chat.box.style.overflow = 'visible';
		if (chat.strip) chat.strip.style.borderRadius = `${CORNER - 1}px ${CORNER - 1}px 0 0`;
		play(chat.box, () => ({ borderColor: 'transparent', backgroundColor: 'transparent' }));
		const inset = `${CORNER}px`;
		const slabs = [piece(frame, { left: inset, right: inset, top: '0', bottom: '0' }, (e) => `translate(${e.l}px,${e.t}px) scale(${wide(e)},${(D.height + e.b - e.t) / D.height})`), piece(frame, { left: '0', right: '0', top: inset, bottom: inset }, (e) => `translate(${e.l}px,${e.t}px) scale(${(D.width + e.r - e.l) / D.width},${tall(e)})`)];
		for (const slab of slabs) slab.className = 'rr-drop-slab';
		for (const [color, shown] of [
			[start.line, (t: number) => 1 - during(t, [300, 560])],
			['var(--rr-border-focus)', (t: number) => during(t, [300, 560])],
		] as const) {
			const lines = frame.appendChild(document.createElement('div'));
			lines.className = 'rr-drop-line';
			lines.style.color = color;
			play(lines, (t) => ({ opacity: shown(t) }));
			for (const y of ['Top', 'Bottom'] as const) {
				const dy = (e: Edges): number => (y === 'Top' ? e.t : e.b);
				const side = y === 'Top' ? { top: '0' } : { bottom: '0' };
				piece(lines, { ...side, left: inset, right: inset, height: '1px', background: 'currentColor' }, (e) => `translate(${e.l}px,${dy(e)}px) scaleX(${wide(e)})`);
				for (const x of ['Left', 'Right'] as const) {
					piece(lines, { ...side, ...(x === 'Left' ? { left: '0' } : { right: '0' }), width: inset, height: inset, [`border${y}`]: '1px solid', [`border${x}`]: '1px solid', [`border${y}${x}Radius`]: inset }, (e) => `translate(${x === 'Left' ? e.l : e.r}px,${dy(e)}px)`);
				}
			}
			piece(lines, { left: '0', top: inset, bottom: inset, width: '1px', background: 'currentColor' }, (e) => `translate(${e.l}px,${e.t}px) scaleY(${tall(e)})`);
			piece(lines, { right: '0', top: inset, bottom: inset, width: '1px', background: 'currentColor' }, (e) => `translate(${e.r}px,${e.t}px) scaleY(${tall(e)})`);
		}

		// ---- what the box carries keeps to its corners
		/** From `from` on the start screen's box to `to` on the composer, held to the box's lower right corner. */
		const corner = (t: number, from: Point, to: Point): string => {
			const e = edges(t);
			const left = 1 - during(t, RESIZE, IN_OUT);
			return `translate(${e.r + (from[0] - S.right - to[0] + D.right) * left}px,${e.b + (from[1] - S.bottom - to[1] + D.bottom) * left}px)`;
		};
		const sendFrom = middle(start.send.at);
		const stopTo = middle(stopAt);
		const grow = start.send.at.width / stopAt.width;
		const pressed = (t: number): number => mix(grow, 1, during(t, RESIZE, IN_OUT)) * (1 - 0.08 * bump(t, [0, 130]));
		play(chat.stop, (t) => ({ transform: `${corner(t, sendFrom, stopTo)} scale(${pressed(t)})` }));
		// Start's arrow, over the Stop it turns into
		const arrow = put(start.send.copy, new DOMRect(stopTo[0] - start.send.at.width / 2, stopTo[1] - start.send.at.height / 2, start.send.at.width, start.send.at.height));
		play(arrow, (t) => ({ opacity: 1 - during(t, [150, 330]), transform: `${corner(t, sendFrom, stopTo)} scale(${pressed(t) / grow})` }));
		if (chat.chip && chipAt) {
			const [chip, from] = [chat.chip, start.chip];
			if (from) {
				// the start screen's chip gives way to the composer's as they travel
				const chipFrom = middle(from.at);
				const copy = put(from.copy, new DOMRect(chipAt[0] - from.at.width / 2, chipAt[1] - from.at.height / 2, from.at.width, from.at.height));
				play(copy, (t) => ({ opacity: 1 - during(t, [0, 150]), transform: corner(t, chipFrom, chipAt) }));
				play(chip, (t) => ({ opacity: during(t, [0, 150]), transform: corner(t, chipFrom, chipAt) }));
			} else play(chip, (t) => ({ opacity: during(t, [420, 600], OUT) }));
		}
		if (chat.modes) play(chat.modes, (t) => ({ opacity: during(t, [420, 600], OUT), transform: `translate(${edges(t).l}px,${edges(t).b}px)` }));
		play(chat.field, (t) => ({ opacity: during(t, [60, 240], OUT), transform: `translate(${edges(t).l}px,${edges(t).t - stripHeight * (1 - during(t, STRIP, OUT))}px)` }));
		if (chat.strip) play(chat.strip, (t) => ({ opacity: during(t, [770, 900], OUT) }));

		// ---- the mascot: watches the box down, crouches, hops into the thinking row
		const [mx, my] = middle(start.mascot.at);
		const [nx, ny] = avatarAt;
		const smallPerBig = rectOf(chat.avatar).width / start.mascot.at.width;
		const pose = (t: number) => {
			const thud = bump(t, [410, 530]); // it feels the box land
			const crouch = during(t, CROUCH, IN_OUT) * (1 - during(t, [590, 660], OUT));
			const hop = during(t, HOP, LEAP);
			const land = bump(t, LAND, OUT);
			const size = mix(1, smallPerBig, during(t, [620, 940], SHRINK));
			const lean = -4 * during(t, [70, 300], OUT) * (1 - hop) - 9 * Math.sin(Math.PI * hop);
			// up fast, over the top, then down into the row
			const arc = -34 * Math.sin(Math.PI * Math.min(1, hop * 1.02)) * (1 - hop * 0.35);
			return { x: mix(mx, nx, hop), y: mix(my, ny, hop) + arc - 3 * thud + 9 * crouch + 1.6 * land, turn: `rotate(${lean}deg)`, wide: size * (1 + 0.07 * crouch + 0.1 * land), tall: size * (1 - 0.13 * crouch - 0.14 * land + 0.07 * bump(t, [600, 800])) };
		};
		const flyer = put(start.mascot.copy, start.mascot.at);
		flyer.style.transformOrigin = '50% 50%';
		play(flyer, (t) => {
			const p = pose(t);
			return { transform: `translate(${p.x - mx}px,${p.y - my}px) ${p.turn} scale(${p.wide},${p.tall})`, opacity: 1 - during(t, [860, 950]) };
		});
		// the row's own mascot takes over in the air; unseen until then, it waits near its place, so the thread gets no scroll bar
		play(chat.avatar, (t) => {
			const p = pose(Math.max(t, 820));
			return { transform: `translate(${p.x - nx}px,${p.y - ny}px) ${p.turn} scale(${p.wide / smallPerBig},${p.tall / smallPerBig})`, opacity: during(t, [830, 920]) };
		});
		// eyes and mouth follow the box down, then turn to where it will jump (in the drawing's own units)
		for (const el of flyer.querySelectorAll('.rr-mascot-lids, .rr-mascot-p-m-o')) {
			play(el, (t) => {
				const side = during(t, [540, 640], IN_OUT);
				const down = during(t, [40, 260], OUT) * (1 - side);
				return { transform: `translate(${-0.8 * down - 1.1 * side}px,${1.1 * down - 0.3 * side}px)` };
			});
		}
		play(chat.reply, (t) => ({ opacity: during(t, [950, 1110], OUT) }));

		// step: every animation has the one length, so the first one's end is the end of all
		running[0].onfinish = end;
		// step: a resized pane, or a second line typed into the box, moves the places flown to: the chat then shows at once
		if (typeof ResizeObserver === 'function') {
			watcher = new ResizeObserver(() => {
				const now = rectOf(root);
				if (Math.abs(now.width - page.width) + Math.abs(now.height - page.height) + Math.abs(rectOf(chat.box).height - D.height) > 1) end();
			});
			watcher.observe(root);
			watcher.observe(chat.box);
		}
	} catch (err) {
		end();
		throw err;
	}
}

/** AgentStartScreen.leave for Builder's start screen. */
export function dropAndDock(root: HTMLElement): (() => boolean) | undefined {
	if (typeof root.animate !== 'function') return undefined;
	const reduced = reducedMotion();
	const start = reduced ? undefined : readStart(root);
	if (!reduced && !start) return undefined;
	return () => {
		const chat = readChat(root);
		if (!chat) return false;
		if (start) drop(root, start, chat);
		else chat.dock.parentElement?.animate([{ opacity: 0 }, { opacity: 1 }], { duration: REDUCED_MS, easing: 'ease-out' });
		return true;
	};
}
