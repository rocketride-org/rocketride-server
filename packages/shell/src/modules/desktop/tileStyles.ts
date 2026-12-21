// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TILE STYLES: a Desktop tile's look, its dots button and its status line
// =============================================================================
//
// Inline styles cannot do :hover, :active, media queries or keyframes, so the
// tile's rules live in one stylesheet injected once per document. Colours come
// from the --k-* set (themes/deskTokens.ts) with the light value as fallback.
// Spacing uses margins, never flexbox gap (older browsers). Focus rings show
// only while the keyboard is in use (`[data-rr-kbd]`, util/keyboardMode.ts).

/** Id of the injected stylesheet. */
const STYLE_ID = 'rr-dk-tile';

/** Class names for a tile's parts and states. */
export const TILE = {
	root: 'rr-dk-tile',
	/** The transparent button over the whole tile: open the app (or, while editing, its menu). */
	hit: 'rr-dk-tile-hit',
	/** The icon's box (the dots sit in it in the Icons look). */
	box: 'rr-dk-tile-box',
	/** Details: the name, description and status line beside the icon. */
	words: 'rr-dk-tile-words',
	name: 'rr-dk-tile-name',
	desc: 'rr-dk-tile-desc',
	/** The status line under the name. */
	need: 'rr-dk-tile-need',
	needIn: 'rr-dk-tile-need-in',
	needText: 'rr-dk-tile-need-t',
	/** The round dots button that opens the tile menu. */
	dots: 'rr-dk-tile-dots',
} as const;

/** State classes on a tile's root (and on its status line). */
export const TILE_IS = {
	cards: 'is-cards',
	icons: 'is-icons',
	day1: 'is-d1',
	editing: 'is-editing',
	/** Find's first match. */
	first: 'is-first',
	/** Its menu is open. */
	menu: 'is-menu',
	/** The tour points at its dots. */
	tour: 'is-tour',
	/** On the status line: it acts (a dot, and the line is a button). */
	act: 'is-act',
	/** On the status line: nothing to say. */
	empty: 'is-empty',
} as const;

const SOFT = 'var(--k-soft,rgba(10,10,10,.05))';
const LINE2 = 'var(--k-line-2,rgba(10,10,10,.2))';
const RING = 'outline:2px solid var(--rr-border-focus,#0089b8);outline-offset:2px';
const EASE = 'cubic-bezier(.2,.8,.2,1)';

const T = TILE;
const I = TILE_IS;
const CSS = [
	// The tile: no fill at rest, a soft fill under the pointer, no lift
	`.${T.root}{position:relative;display:flex;flex-direction:column;align-items:center;box-sizing:border-box;padding:12px 4px 6px;border-radius:12px;text-align:center;font-family:var(--rr-font-family);color:var(--rr-text-primary);cursor:pointer;-webkit-user-select:none;user-select:none;-webkit-touch-callout:none;transition:background-color .15s}`,
	`.${T.root}:hover,.${T.root}.${I.first}{background-color:${SOFT}}`,
	`.${T.root}.${I.first}{box-shadow:inset 0 0 0 1.5px ${LINE2}}`,
	`.${T.root}.${I.editing}{cursor:-webkit-grab;cursor:grab}`,
	`.${T.root}.${I.editing}:hover{background-color:transparent}`,
	// Everything sits above the hit button and lets the pointer through, but the dots and an acting status line
	`.${T.root}>*{position:relative;pointer-events:none}`,
	`.${T.root}>.${T.hit}{position:absolute;top:0;right:0;bottom:0;left:0;z-index:0;margin:0;padding:0;border:0;border-radius:inherit;background:transparent;cursor:inherit;pointer-events:auto;outline:none}`,
	`[data-rr-kbd] .${T.hit}:focus{${RING}}`,
	// The icon's box: a press shrinks it a little (not while editing)
	`.${T.box}{display:inline-block;flex:none;line-height:0;transition:transform .18s ${EASE}}`,
	`.${T.root}:not(.${I.editing}):active .${T.box}{-webkit-transform:scale(.94);transform:scale(.94)}`,
	// Icons: the name under the icon, up to two lines
	`.${T.name}{max-width:100%;margin-top:8px;font-size:13px;font-weight:600;line-height:1.25;overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;word-wrap:break-word;overflow-wrap:break-word}`,
	// The status line: one line, never wrapping; a dot and a quiet text button when there is something to do
	`.${T.need}{display:flex;align-items:center;justify-content:center;max-width:100%;min-height:15px;margin:4px 0 0;padding:0;border:0;background:transparent;font-family:inherit;font-size:11px;font-weight:600;line-height:1.3;color:var(--rr-text-secondary);white-space:nowrap;text-align:inherit}`,
	`.${T.needIn}{display:inline-flex;align-items:center;min-width:0;max-width:100%;border-radius:4px}`,
	`.${T.needText}{display:inline-block;min-width:0;overflow:hidden;text-overflow:ellipsis;border-bottom:1px solid transparent}`,
	`.${T.root} .${T.need}.${I.act}{pointer-events:auto;cursor:pointer;outline:none}`,
	`.${T.need}.${I.act} .${T.needIn}:before{content:'';flex:none;width:6px;height:6px;margin-right:5px;border-radius:50%;background:var(--rr-text-primary)}`,
	`.${T.need}.${I.act}:hover .${T.needText},[data-rr-kbd] .${T.need}.${I.act}:focus .${T.needText}{border-bottom-color:currentColor}`,
	`[data-rr-kbd] .${T.need}.${I.act}:focus .${T.needIn}{${RING}}`,
	// The dots: hidden until the tile is pointed at or holds focus; always while editing or while its menu is open
	`.${T.root} .${T.dots}{position:absolute;z-index:1;top:-6px;right:-18px;display:flex;align-items:center;justify-content:center;width:22px;height:22px;margin:0;padding:0;border:0;border-radius:50%;background:var(--k-tile,#fff);color:var(--rr-text-secondary);box-shadow:0 0 0 1px ${LINE2};cursor:pointer;opacity:0;pointer-events:auto;transition:opacity .12s;outline:none}`,
	`.${T.root}:hover .${T.dots},.${T.root}:focus-within .${T.dots},.${T.root}.${I.editing} .${T.dots},.${T.root}.${I.menu} .${T.dots},.${T.root}.${I.tour} .${T.dots}{opacity:1}`,
	`.${T.root} .${T.dots}:hover{color:var(--rr-text-primary)}`,
	`[data-rr-kbd] .${T.root} .${T.dots}:focus{${RING}}`,
	// Details: the icon, then the name, two lines of description and the status line
	`.${T.root}.${I.cards}{flex-direction:row;align-items:flex-start;padding:12px 40px 12px 12px;border-radius:16px;text-align:left}`,
	`.${T.words}{display:flex;flex-direction:column;align-items:stretch;flex:1;min-width:0;margin-left:16px;padding-top:2px}`,
	`.${T.root}.${I.cards} .${T.name}{display:block;margin-top:0;font-size:16px;font-weight:700;line-height:1.35;white-space:nowrap;text-overflow:ellipsis}`,
	`.${T.desc}{margin-top:2px;min-height:39px;font-size:13px;font-weight:400;line-height:1.5;color:var(--rr-text-secondary);overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;word-wrap:break-word;overflow-wrap:break-word}`,
	`.${T.root}.${I.cards} .${T.need}{justify-content:flex-start}`,
	`.${T.root}.${I.cards}>.${T.dots}{top:12px;right:10px}`,
	// Day 1: bigger cards (sizes inline), the dots centred on the card, no empty status line
	`.${T.root}.${I.day1}.${I.cards}{border-radius:20px}`,
	`.${T.root}.${I.day1} .${T.words}{padding-top:4px}`,
	`.${T.root}.${I.day1}.${I.cards} .${T.name}{white-space:normal;text-overflow:clip}`,
	`.${T.root}.${I.day1} .${T.desc}{margin-top:4px;min-height:0;-webkit-line-clamp:3}`,
	`.${T.root}.${I.day1}.${I.cards} .${T.need}.${I.empty}{display:none}`,
	`.${T.root}.${I.day1}.${I.cards}>.${T.dots}{top:50%;right:12px;margin-top:-11px}`,
	`.${T.root}.${I.day1}.${I.icons}{padding:14px 4px 10px;border-radius:16px}`,
	`.${T.root}.${I.day1}.${I.icons} .${T.name}{margin-top:10px}`,
	`.${T.root}.${I.day1}.${I.icons} .${T.dots}{right:-14px}`,
	// A phone: no hover fill; the dots only while editing, a little bigger; one Details column
	'@media (max-width:600px){' +
		[
			`.${T.root}:not(.${I.first}):hover{background-color:transparent}`,
			`.${T.root} .${T.dots}{display:none}`,
			`.${T.root}.${I.editing} .${T.dots}{display:flex;opacity:1;width:26px;height:26px;top:-8px;right:-8px}`,
			`.${T.root}.${I.cards}{padding:8px 36px 12px 0}`,
			`.${T.root}.${I.cards} .${T.words}{margin-left:14px}`,
			`.${T.root}.${I.editing}.${I.cards}>.${T.dots}{top:50%;right:0;margin-top:-13px}`,
			`.${T.root}.${I.icons}{width:100%;padding:4px 0}`,
			`.${T.root}.${I.icons} .${T.name}{margin-top:6px;font-size:12px}`,
		].join('') +
		'}',
	`@media (prefers-reduced-motion:reduce){.${T.box},.${T.root},.${T.root} .${T.dots}{transition:none}}`,
].join('');

/** Inject the tile's stylesheet once per document (a no-op where there is no document). */
export function injectTileStyles(): void {
	if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
	if (document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}
