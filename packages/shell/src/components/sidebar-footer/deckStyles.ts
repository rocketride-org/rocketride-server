// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The look of the sidebar's plan card and the announcement deck behind it, as
 * one stylesheet injected once per document. The deck's movement is
 * deckMotion.ts's; the rules here only place things and fade the shade behind
 * the raised card. Every colour comes from the theme's --rr-* tokens.
 *
 * The cards hang in a window that ends just under the plan card's top edge
 * (`stack`). Nothing taller than the plan card can then show below it, and a
 * card is free to rise above the window's own place in the sidebar.
 */

/** Id of the injected stylesheet. */
const STYLE_ID = 'rr-sidebar-deck';

/** Set on the deck's root while the sidebar is collapsed. */
export const RAIL_ATTR = 'data-rail';

/** Class names for the parts of the deck and the plan card. */
export const DK = {
	root: 'rr-sd',
	open: 'is-open',
	edge: 'rr-sd-edge',
	shade: 'rr-sd-shade',
	bridge: 'rr-sd-bridge',
	stack: 'rr-sd-stack',
	ghosts: 'is-ghosts',
	card: 'rr-sd-card',
	front: 'is-front',
	kind: 'rr-sd-kind',
	title: 'rr-sd-title',
	body: 'rr-sd-body',
	foot: 'rr-sd-foot',
	more: 'rr-sd-more',
	dots: 'rr-sd-dots',
	dot: 'rr-sd-dot',
	close: 'rr-sd-close',
	veil: 'rr-sd-veil',
	plan: 'rr-sd-plan',
	planTop: 'rr-sd-plan-top',
	planName: 'rr-sd-plan-name',
	planNote: 'rr-sd-plan-note',
	quiet: 'is-quiet',
	added: 'is-added',
	meter: 'rr-sd-meter',
	left: 'rr-sd-left',
	action: 'rr-sd-action',
	count: 'rr-sd-count',
	due: 'rr-sd-due',
	hit: 'rr-sd-hit',
	tip: 'rr-sd-tip',
} as const;

/** An announcement card's height, in px: the same for every card, so a turn never changes the deck's size. */
export const CARD_HEIGHT = 146;
/** How far the cards' window reaches above the plan card, in px. */
const WINDOW = 300;
/** How far the window reaches under the plan card's top edge, in px. */
const TUCK = 12;

const EVEN = 'cubic-bezier(.4,0,.2,1)';
const OPEN = `.${DK.root}.${DK.open}`;
const RAIL = `.${DK.root}[${RAIL_ATTR}]`;
/** The narrowest an open sidebar leaves the plan card's lines: they keep it while the card narrows, so no line wraps on the way. */
const LINE = 152;
/** The bar's turn. The sidebar takes 150 ms (Sidebar.tsx); the turn gathers with it and lands just after, so it is seen. */
const TURN = 'cubic-bezier(.45,.05,.2,1)';

const CSS = [
	// --rr-sd-peek is how far the cards' edges show at rest; the room for them closes when the last card goes
	`.${DK.root}{position:relative;z-index:9;margin:calc(8px + var(--rr-sd-peek,0px)) 2px 6px;font-size:13px;line-height:1.4;color:var(--rr-text-primary);transition:margin-top .22s cubic-bezier(.3,0,.2,1)}`,
	`.${DK.edge}{position:absolute;z-index:1;left:0;right:0;bottom:100%;height:24px;margin:0;padding:0;border:0;background:none;cursor:pointer}`,
	// The sidebar's own colour fades the list out behind the raised card
	`.${DK.shade}{position:absolute;z-index:1;left:-10px;right:-10px;bottom:100%;height:206px;background:linear-gradient(to top,var(--rr-bg-paper) 0,var(--rr-bg-paper) 162px,transparent);opacity:0;pointer-events:none;transition:opacity .24s ${EVEN}}`,
	`${OPEN}>.${DK.shade}{opacity:1;transition-duration:.3s}`,
	// Keeps the pointer on the deck across the gap between the two cards, and off the list under them
	`.${DK.bridge}{display:none;position:absolute;z-index:1;left:-2px;right:-2px;bottom:100%;height:${CARD_HEIGHT + 8}px}`,
	`${OPEN}>.${DK.bridge}{display:block}`,
	`.${DK.stack}{position:absolute;z-index:2;left:0;right:0;top:-${WINDOW}px;height:${WINDOW + TUCK}px;clip-path:inset(0 -300px 0 -300px);pointer-events:none}`,
	`.${DK.card}{position:absolute;left:0;right:0;top:${WINDOW}px;display:flex;flex-direction:column;box-sizing:border-box;height:${CARD_HEIGHT}px;padding:11px 12px 9px;border:1px solid var(--rr-border-hover);border-radius:10px;background:var(--rr-bg-card);transform-origin:50% 0;transition:box-shadow .24s ${EVEN}}`,
	`${OPEN} .${DK.card}.${DK.front}{pointer-events:auto;box-shadow:0 1px 2px var(--rr-shadow-widget),0 10px 24px -12px var(--rr-shadow-widget)}`,
	`.${DK.ghosts} .${DK.card}.${DK.front}{pointer-events:none}`,
	`.${DK.card}>*{transition:visibility 0s .15s}`,
	`.${DK.veil}{position:absolute;top:0;right:0;bottom:0;left:0;border-radius:9px;background:var(--rr-bg-paper);pointer-events:none}`,
	`.${DK.kind}{display:flex;align-items:center;height:16px;padding-right:24px;font-size:11px;color:var(--rr-text-secondary);white-space:nowrap}`,
	`.${DK.kind}>*+*{margin-left:6px}`,
	`.${DK.title},.${DK.body}{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;overflow-wrap:anywhere}`,
	`.${DK.title}{margin-top:6px;padding-right:14px;font-size:13px;line-height:17px;font-weight:600}`,
	`.${DK.body}{margin-top:3px;font-size:12px;line-height:16px;color:var(--rr-text-secondary)}`,
	`.${DK.body} a{color:var(--rr-text-link)}`,
	`.${DK.foot}{display:flex;align-items:center;justify-content:space-between;height:24px;margin-top:auto}`,
	`.${DK.more}{font-size:12px;line-height:24px;font-weight:600;color:var(--rr-text-link);text-decoration:none}`,
	`.${DK.more}:hover{text-decoration:underline}`,
	`.${DK.dots}{display:flex;margin-left:auto;margin-right:-4px}`,
	`.${DK.dot}{display:flex;align-items:center;justify-content:center;width:14px;height:24px;margin:0;padding:0;border:0;border-radius:6px;background:none;cursor:pointer}`,
	`.${DK.dot}::before{content:'';width:5px;height:5px;border-radius:3px;background:var(--rr-text-secondary);opacity:.45;transition:opacity .16s}`,
	`.${DK.dot}:hover::before{opacity:.8}`,
	`.${DK.dot}[aria-current]{width:20px}`,
	`.${DK.dot}[aria-current]::before{width:14px;background:var(--rr-text-primary);opacity:1}`,
	`.${DK.close}{position:absolute;top:6px;right:6px;display:flex;align-items:center;justify-content:center;width:24px;height:24px;margin:0;padding:0;border:0;border-radius:6px;background:none;color:var(--rr-text-secondary);cursor:pointer;transition:background-color .16s,color .16s,visibility 0s .15s}`,
	`.${DK.close}:hover{background:var(--rr-bg-toolbar-hover);color:var(--rr-text-primary)}`,
	`@media (pointer:coarse){.${DK.dot},.${DK.dot}[aria-current]{width:24px}.${DK.close}{top:0;right:0;width:36px;height:36px}}`,
	// The plan card stands over the cards' window and never moves
	`.${DK.plan}{position:relative;z-index:3;box-sizing:border-box;padding:12px;border:1px solid var(--rr-border-hover);border-radius:10px;background:var(--rr-bg-card);overflow:hidden}`,
	`.${DK.planTop}{min-width:${LINE}px;transition:opacity .12s .08s;display:flex;align-items:baseline;justify-content:space-between}`,
	`.${DK.planName}{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600}`,
	`.${DK.planNote}{flex:none;margin-left:8px;font-size:12px;font-weight:600;white-space:nowrap}`,
	`.${DK.planNote}.${DK.quiet}{font-weight:400;color:var(--rr-text-secondary)}`,
	`.${DK.planNote}.${DK.added}{color:var(--rr-color-success);animation:rr-sd-added .3s both}`,
	`@keyframes rr-sd-added{from{opacity:0}to{opacity:1}}`,
	`.${DK.meter}{position:relative;top:0;left:0;width:100%;height:4px;margin:9px 0 7px;border-radius:3px;background:var(--rr-border);overflow:hidden;transform-origin:0 50%;transition:transform .19s cubic-bezier(.2,.6,.3,1),top .15s ease,left .15s ease,width .19s ease .03s,height .15s ease,margin .15s ease}`,
	`.${DK.meter}>span{display:block;height:100%;border-radius:3px;background:var(--rr-brand);transition:width .46s cubic-bezier(.22,1,.36,1),background-color .15s}`,
	`.${DK.left}{min-width:${LINE}px;transition:opacity .12s .1s,white-space 0s .15s;transition-behavior:allow-discrete;font-size:12px;color:var(--rr-text-secondary);font-variant-numeric:tabular-nums}`,
	`.${DK.action}{display:grid;grid-template-rows:1fr;margin-top:10px;transition:grid-template-rows .15s ease,margin .15s ease,opacity .12s .06s}`,
	`.${DK.action}>div{display:grid;min-width:${LINE}px;min-height:0}`,
	// The collapsed sidebar: the same card, narrower. Its words leave from the bottom up, the bar stands on its
	// left end and the count comes in under it. The lines keep their places, so only the button's room closes
	`.${DK.count}{position:absolute;left:0;right:0;top:56px;font-size:11px;line-height:13px;font-weight:600;text-align:center;white-space:nowrap;font-variant-numeric:tabular-nums;opacity:0;transform:translateY(-4px);pointer-events:none;transition:opacity .05s,transform .05s}`,
	`${RAIL}{margin-left:0;margin-right:0}`,
	// Only the announcements' edges show: the rail is too narrow for their words, which wait for the sidebar to open
	`${RAIL} .${DK.card}>:not(.${DK.veil}){visibility:hidden;transition:none}`,
	`${RAIL} .${DK.action}{grid-template-rows:0fr;margin-top:0;opacity:0;visibility:hidden;transition:grid-template-rows .15s ease,margin .15s ease,opacity .05s,visibility 0s .05s}`,
	`${RAIL} .${DK.action}>div{overflow:hidden}`,
	`${RAIL} .${DK.left}{white-space:nowrap;opacity:0;visibility:hidden;transition:opacity .05s .015s,visibility 0s .065s}`,
	`${RAIL} .${DK.planTop}{opacity:0;visibility:hidden;transition:opacity .05s .035s,visibility 0s .085s}`,
	`${RAIL} .${DK.meter}{top:11px;left:50%;width:40px;height:6px;margin:8px 0 6px;transform:rotate(-90deg);transition:transform .26s ${TURN},top .2s ease,left .26s ${TURN},width .15s ease,height .15s ease,margin .15s ease}`,
	`${RAIL} .${DK.count}{opacity:1;transform:none;transition:opacity .11s .1s,transform .16s .1s}`,
	`.${DK.due}{position:absolute;top:2px;right:2px;width:12px;height:12px;border-radius:999px;background:var(--rr-text-primary);color:var(--rr-bg-default);font-size:9px;line-height:12px;font-weight:800;text-align:center}`,
	`.${DK.hit}{position:absolute;z-index:4;left:0;right:0;bottom:0;top:calc(0px - var(--rr-sd-peek,0px));margin:0;padding:0;border:0;border-radius:10px;background:none;cursor:pointer}`,
	`.${DK.hit}:hover~.${DK.plan}{border-color:var(--rr-text-secondary)}`,
	`.${DK.tip}{display:flex;flex-direction:column;padding:8px 12px;border-radius:10px;background:var(--rr-text-primary);color:var(--rr-bg-default);font-size:12px;line-height:1.45;white-space:nowrap}`,
	`.${DK.tip}>*+*{margin-top:2px}`,
	`.${DK.tip} b{font-weight:600}`,
	`.${DK.tip}>span{opacity:.78}`,
	// Focus rings for people using the keyboard only (util/keyboardMode.ts). The edge has none of its own:
	// its focus raises the front card, which carries the ring
	`.${DK.root} button:focus,.${DK.root} a:focus{outline:none}`,
	`[data-rr-kbd] .${DK.root} button:not(.${DK.edge}):focus,[data-rr-kbd] .${DK.root} a:focus{outline:2px solid var(--rr-border-focus);outline-offset:1px}`,
	`[data-rr-kbd] .${DK.edge}:focus~.${DK.stack} .${DK.card}.${DK.front}{outline:2px solid var(--rr-border-focus);outline-offset:1px}`,
	`@media (prefers-reduced-motion:reduce){.${DK.root},.${DK.card},.${DK.meter}>span,${[DK.planTop, DK.left, DK.action, DK.meter, DK.count].map((part) => `.${DK.root} .${part},${RAIL} .${part}`).join(',')}{transition:none}.${DK.planNote}.${DK.added}{animation:none}.${DK.shade},${OPEN}>.${DK.shade}{transition-duration:.14s}}`,
].join('');

/** Inject the stylesheet once per document (a no-op where there is no document). */
export function injectDeckStyles(): void {
	if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}
