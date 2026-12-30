// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * DeckMotion: how the announcement deck behind the plan card moves, and when.
 *
 * React draws the cards and never changes them while they move. This class
 * owns what changes: which card is in front, whether the deck is open, and
 * each card's place, layer and veil. At rest the cards sit behind the plan
 * card with only their top edges out. Open, the front card stands above the
 * plan card with the others' edges behind it. A turn drops the front card
 * behind the plan card and brings it back at the rear.
 *
 * A card changes layer only while it is hidden behind the plan card, so no
 * card is ever seen to jump over another.
 *
 * A pointer over the deck, a tap, or the keyboard's focus opens it. It turns
 * by itself only for a pointer or a tap, never for the keyboard or for people
 * who ask for less motion.
 */

import { KBD_ATTR } from '../../util/keyboardMode';
import { CARD_HEIGHT, DK, RAIL_ATTR } from './deckStyles';

// =============================================================================
// TIMINGS
// =============================================================================

/** The gap between the raised card and the plan card, in px. */
const GAP = 8;
/** How long a card stays in front while the deck is open, in ms. */
const DWELL_MS = 4500;
/** How long the pointer rests on the deck before it opens, in ms. */
const OPEN_DELAY_MS = 70;
/** How long after the pointer leaves the deck closes, in ms. */
const CLOSE_DELAY_MS = 240;
/** The fade that stands in for movement when less motion is asked for, in ms. */
const FADE_MS = 140;

/** Fast start, long settle: the reveal, and a card stepping forward. */
const RISE = 'cubic-bezier(.2,.85,.25,1)';
/** Gathers speed: a card dropping behind the plan card. */
const DROP = 'cubic-bezier(.45,0,.85,.55)';
/** Lands softly: a card arriving at the rear. */
const SETTLE = 'cubic-bezier(.15,.7,.3,1)';
/** Even: closing, and a dismissed card going. */
const EVEN = 'cubic-bezier(.4,0,.2,1)';

/** The front card's layer; each card behind it is one lower. */
const FRONT_LAYER = 20;
/** The layer of a card dropping away in front of the one that replaces it. */
const LEAVING_LAYER = FRONT_LAYER + 1;

// =============================================================================
// POSES
// =============================================================================

/** Where a card stands: its offset from the plan card's top, its scale, and how much the veil dims it. */
interface Pose {
	y: number;
	scale: number;
	veil: number;
}

/** Fully hidden behind the plan card: where a leaving card changes layer. */
const HIDDEN: Pose = { y: 16, scale: 0.96, veil: 0 };

/**
 * Where the card at a depth stands.
 *
 * @param depth - 0 for the front card.
 * @param open - Whether the deck is open.
 * @returns The pose; cards deeper than the last visible edge share its pose.
 */
function poseAt(depth: number, open: boolean): Pose {
	if (!open) return depth === 0 ? { y: -6, scale: 0.95, veil: 0.2 } : { y: -11, scale: 0.9, veil: 0.45 };
	const k = Math.min(depth, 2);
	return { y: -(CARD_HEIGHT + GAP) - [0, 6, 11][k], scale: [1, 0.95, 0.9][k], veil: [0, 0.25, 0.5][k] };
}

/**
 * A pose as a CSS transform.
 *
 * @param pose - The pose.
 * @returns The transform.
 */
function transformOf(pose: Pose): string {
	return `translate(0px,${pose.y}px) scale(${pose.scale})`;
}

/** One card's movement. */
interface Move {
	duration: number;
	delay?: number;
	easing?: string;
	/** True to go behind the plan card first and change layer there. */
	under?: boolean;
}

// =============================================================================
// THE DECK
// =============================================================================

/** The deck's elements, and what it tells its owner. */
interface DeckParts {
	/** Holds the deck and the plan card: a pointer anywhere on it keeps the deck open. */
	root: HTMLElement;
	/** Holds the cards. */
	stack: HTMLElement;
	/** Where a dismissed card fades: React has already taken the card itself away. */
	ghosts: HTMLElement;
	/** The edge above the plan card, a button that opens the deck. */
	edge: HTMLButtonElement;
	/** Records that the person dismissed an announcement; the cards are then drawn again without it. */
	onDismiss: (id: string) => void;
	/** Focuses what comes after the deck, when its last card went while it had the focus. */
	focusAfter: () => void;
}

/** The deck's behaviour, attached to elements React drew. */
export class DeckMotion {
	/** Every card, front first. */
	private cards: HTMLElement[] = [];
	private open = false;
	/** The pointer is over the deck. */
	private over = false;
	/** The keyboard's focus is on the edge or in a card. */
	private keyed = false;
	/** A tap opened the deck. */
	private tapped = false;
	/** The pointer is on a control, so the card stays. */
	private held = false;
	/** A dot was chosen: the deck stops turning by itself until it closes. */
	private picked = false;
	/** The focus was in the card that was dismissed. */
	private refocus = false;
	/** The kind of the last pointer that pressed. */
	private pointer = '';
	/** Where the pointer pressed the collapsed card: the deck stays shut while it rests there as the sidebar opens. */
	private pressedAt: { x: number; y: number } | null = null;
	private turnTimer = 0;
	private gateTimer = 0;
	private readonly running = new Map<HTMLElement, Animation[]>();
	private readonly calm = window.matchMedia('(prefers-reduced-motion: reduce)');
	private readonly cleanup: Array<() => void> = [];

	/** @param parts - {@link DeckParts}. */
	constructor(private readonly parts: DeckParts) {
		this.listen();
	}

	/** Stop the timers and drop every listener. */
	destroy(): void {
		window.clearTimeout(this.turnTimer);
		window.clearTimeout(this.gateTimer);
		for (const off of this.cleanup) off();
		for (const card of this.cards) this.halt(card);
		this.parts.ghosts.textContent = '';
	}

	/**
	 * Take the cards React drew: at first, when the feed changes, and after a
	 * dismissal. Called before the browser paints, so a card that is new is
	 * placed before it is seen.
	 */
	sync(): void {
		const drawn = Array.from(this.parts.stack.children) as HTMLElement[];
		const known = this.cards;
		const added = drawn.filter((card) => !known.includes(card));
		for (const card of known) if (!drawn.includes(card)) this.running.delete(card);
		// Open, the cards keep their turn and a new one joins at the rear; closed, the newest leads
		this.cards = this.open ? [...known.filter((card) => drawn.includes(card)), ...added] : drawn;
		this.mark();
		this.cards.forEach((card, depth) => {
			if (added.includes(card)) {
				this.place(card, depth);
				this.fadeIn(card, this.calm.matches ? FADE_MS : 260);
			} else if (this.open && !this.calm.matches) this.move(card, depth, { duration: 380, delay: 70 + depth * 40 });
			else this.place(card, depth);
		});

		const refocus = this.refocus;
		this.refocus = false;
		if (this.cards.length === 0) {
			this.setOpen(false);
			if (refocus) this.parts.focusAfter();
		} else if (refocus) this.focusFront(`.${DK.close}`, `.${DK.more}`);
		this.arm();
	}

	/** Close the deck at once, whatever held it open: Escape, and a sidebar that collapses. */
	shut(): void {
		window.clearTimeout(this.gateTimer);
		this.over = this.keyed = this.tapped = false;
		this.setOpen(false);
	}

	/** The sidebar is collapsed: too narrow for a card, so the deck stays shut. */
	private get narrow(): boolean {
		return this.parts.root.hasAttribute(RAIL_ATTR);
	}

	// ── Placing and moving ───────────────────────────────────────────────────

	/** Stop a card's movement where it is. */
	private halt(card: HTMLElement): void {
		for (const animation of this.running.get(card) ?? []) animation.cancel();
		this.running.delete(card);
	}

	/** Put a card in its place at once. */
	private place(card: HTMLElement, depth: number): void {
		const pose = poseAt(depth, this.open);
		this.halt(card);
		card.style.transform = transformOf(pose);
		card.style.zIndex = String(FRONT_LAYER - depth);
		(card.lastElementChild as HTMLElement).style.opacity = String(pose.veil);
	}

	/** Move a card to its place from wherever it is, mid-movement included. */
	private move(card: HTMLElement, depth: number, { duration, delay = 0, easing = RISE, under = false }: Move): void {
		const veil = card.lastElementChild as HTMLElement;
		const now = getComputedStyle(card);
		const from = now.transform;
		const layer = Number(now.zIndex) || 0;
		const veiled = getComputedStyle(veil).opacity;
		const pose = poseAt(depth, this.open);
		const to = transformOf(pose);
		// A card caught while it drops away is still in front: it goes on behind the plan card before it changes layer
		const sinks = under || layer === LEAVING_LAYER;
		this.place(card, depth);

		const timing: KeyframeAnimationOptions = { duration, delay, fill: 'backwards' };
		if (!sinks) {
			this.running.set(card, [card.animate([{ transform: from, easing }, { transform: to }], timing), veil.animate([{ opacity: veiled, easing }, { opacity: pose.veil }], timing)]);
			return;
		}
		const above = under ? LEAVING_LAYER : layer;
		const below = FRONT_LAYER - depth;
		const entry = transformOf({ ...pose, y: pose.y + 22 });
		this.running.set(card, [
			card.animate(
				[
					{ transform: from, zIndex: above, easing: DROP },
					{ transform: transformOf(HIDDEN), zIndex: above, offset: 0.5, easing: 'steps(1)' },
					{ transform: entry, zIndex: below, offset: 0.5, easing: SETTLE },
					{ transform: to, zIndex: below },
				],
				timing
			),
			veil.animate([{ opacity: veiled }, { opacity: veiled, offset: 0.5 }, { opacity: pose.veil, offset: 0.5 }, { opacity: pose.veil }], timing),
		]);
	}

	/** Fade an element in where it stands. */
	private fadeIn(el: HTMLElement, duration = FADE_MS): void {
		el.animate([{ opacity: 0 }, { opacity: 1 }], { duration, easing: 'ease-out' });
	}

	/** Only the front card of an open deck can be read, focused or pressed. */
	private mark(): void {
		this.cards.forEach((card, depth) => {
			card.classList.toggle(DK.front, depth === 0);
			card.toggleAttribute('inert', !(this.open && depth === 0));
		});
	}

	/** Focus the first of these controls the front card has, else the deck's edge. */
	private focusFront(...selectors: string[]): void {
		for (const selector of selectors) {
			const control = this.cards[0]?.querySelector<HTMLElement>(selector);
			if (control) {
				control.focus({ preventScroll: true });
				return;
			}
		}
		this.parts.edge.focus({ preventScroll: true });
	}

	// ── What the deck does ───────────────────────────────────────────────────

	/** Open or close the deck. */
	private setOpen(on: boolean): void {
		if (on === this.open || (on && (this.cards.length === 0 || this.narrow))) return;
		this.open = on;
		if (!on) this.picked = false;
		this.parts.root.classList.toggle(DK.open, on);
		this.parts.edge.setAttribute('aria-expanded', String(on));
		this.mark();
		if (this.calm.matches) {
			this.cards.forEach((card, depth) => this.place(card, depth));
			this.fadeIn(this.parts.stack);
		} else {
			// Opening, the deeper cards follow the front one; closing, the front one is the last down
			this.cards.forEach((card, depth) => this.move(card, depth, on ? { duration: 420, delay: Math.min(depth, 3) * 45 } : { duration: 260, delay: depth ? 0 : 30, easing: EVEN }));
		}
		this.arm();
	}

	/** Send the front card to the rear and bring the next one forward. */
	private turn(): void {
		if (!this.open || this.cards.length < 2) return;
		const active = document.activeElement as HTMLElement | null;
		// The focus goes with the control: to the same one on the card that comes forward
		const focused = active && this.parts.stack.contains(active) ? (active.matches(`.${DK.dot}`) ? `.${DK.dot}[aria-current]` : active.matches(`.${DK.close}`) ? `.${DK.close}` : `.${DK.more}`) : null;
		const leaving = this.cards[0];
		this.cards = [...this.cards.slice(1), leaving];
		this.mark();
		if (this.calm.matches) {
			this.cards.forEach((card, depth) => this.place(card, depth));
			this.fadeIn(this.cards[0]);
		} else {
			this.cards.forEach((card, depth) => this.move(card, depth, card === leaving ? { duration: 620, under: true } : { duration: 440, delay: 90 + Math.min(depth, 2) * 40 }));
		}
		if (focused) this.focusFront(focused, `.${DK.dot}[aria-current]`);
		this.arm();
	}

	/** Bring the card a dot stands for to the front, by one ordinary turn. */
	private pick(id: string): void {
		this.picked = true;
		const at = this.cards.findIndex((card) => card.dataset.id === id);
		if (at > 0) {
			this.cards = [this.cards[0], ...this.cards.slice(at), ...this.cards.slice(1, at)];
			this.turn();
		} else this.arm();
	}

	/** Fade the front card out where it stands and report it; {@link sync} then closes the gap. */
	private dismiss(): void {
		const card = this.cards[0];
		const id = card?.dataset.id;
		if (!id) return;
		this.refocus = card.contains(document.activeElement);
		if (!this.calm.matches) {
			const ghost = card.cloneNode(true) as HTMLElement;
			const at = getComputedStyle(card).transform;
			ghost.setAttribute('inert', '');
			this.parts.ghosts.appendChild(ghost);
			const gone = ghost.animate(
				[
					{ opacity: 1, transform: at },
					{ opacity: 0, transform: `${at} scale(.96)` },
				],
				{ duration: 170, easing: EVEN, fill: 'forwards' }
			);
			gone.onfinish = () => ghost.remove();
		}
		this.parts.onDismiss(id);
	}

	/** Start the wait for the next turn, or stop it: only an open deck nobody is acting on turns. */
	private arm(): void {
		window.clearTimeout(this.turnTimer);
		if (!this.open || this.picked || this.held || this.keyed || this.calm.matches || this.cards.length < 2) return;
		this.turnTimer = window.setTimeout(() => (document.hidden || this.calm.matches ? this.arm() : this.turn()), DWELL_MS);
	}

	/** Open or close after a wait, by what holds the deck open once it is over. */
	private settle(ms: number): void {
		window.clearTimeout(this.gateTimer);
		this.gateTimer = window.setTimeout(() => this.setOpen(this.over || this.keyed || this.tapped), ms);
	}

	// ── Pointer, touch and keyboard ──────────────────────────────────────────

	/** Listen on a target until {@link destroy}. */
	private on<K extends keyof HTMLElementEventMap>(target: HTMLElement | Document, type: K, handler: (event: HTMLElementEventMap[K]) => void): void {
		target.addEventListener(type, handler as EventListener);
		this.cleanup.push(() => target.removeEventListener(type, handler as EventListener));
	}

	/** Attach the deck's triggers. */
	private listen(): void {
		const { root, stack, edge } = this.parts;
		this.on(root, 'pointerenter', (event) => {
			if (event.pointerType !== 'mouse' || this.narrow) return;
			// The pointer has not moved: the sidebar opened under it (a click's place is in whole pixels, a pointer's is not)
			const at = this.pressedAt;
			if (at && Math.abs(event.screenX - at.x) < 2 && Math.abs(event.screenY - at.y) < 2) return;
			this.over = true;
			this.settle(OPEN_DELAY_MS);
		});
		this.on(root, 'pointerleave', (event) => {
			if (event.pointerType !== 'mouse') return;
			this.over = false;
			this.held = false;
			this.settle(CLOSE_DELAY_MS);
		});
		this.on(root, 'pointerover', (event) => {
			if (event.pointerType !== 'mouse') return;
			const held = !!(event.target as Element).closest('[data-hold]');
			if (held === this.held) return;
			this.held = held;
			this.arm();
		});
		this.on(root, 'focusin', (event) => {
			const target = event.target as Element;
			this.keyed = (target === edge || stack.contains(target)) && document.documentElement.hasAttribute(KBD_ATTR);
			if (this.keyed) this.settle(0);
			this.arm();
		});
		this.on(root, 'focusout', (event) => {
			const next = event.relatedTarget as Element | null;
			if (next && (next === edge || stack.contains(next))) return;
			this.keyed = false;
			this.settle(120);
			this.arm();
		});
		// On the document: a deck the pointer opened closes on Escape too, wherever the focus is
		this.on(document, 'keydown', (event) => {
			if (event.key !== 'Escape' || !this.open) return;
			if (stack.contains(document.activeElement)) edge.focus({ preventScroll: true });
			this.shut();
		});
		this.on(document, 'pointerdown', (event) => {
			this.pointer = event.pointerType;
			if (!this.tapped || root.contains(event.target as Node)) return;
			this.tapped = false;
			this.settle(0);
		});
		this.on(root, 'click', (event) => {
			this.pressedAt = this.narrow ? { x: event.screenX, y: event.screenY } : null;
			const target = event.target as Element;
			const touch = this.pointer === 'touch' && event.detail > 0;
			// The edge opens the deck, and so does a tap on the plan card beside its button
			if (target === edge || (touch && target.closest(`.${DK.plan}`) && !target.closest('button'))) {
				if (touch) this.tapped = true;
				else if (event.detail === 0) this.keyed = true;
				else this.over = true;
				this.setOpen(true);
				return;
			}
			const dot = target.closest<HTMLElement>(`.${DK.dot}`);
			if (dot?.dataset.to) this.pick(dot.dataset.to);
			else if (target.closest(`.${DK.close}`)) this.dismiss();
		});
	}
}
