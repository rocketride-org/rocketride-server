// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// EDIT STYLES: groups, their slim lines, the New group well and the edit bar
// =============================================================================
//
// Inline styles cannot do :hover, media queries or keyframes, so these rules
// live in one stylesheet injected once per document. Colours come from the
// --k-* set with the light value as fallback. Spacing uses margins, never
// flexbox gap; focus rings show only while the keyboard is in use
// (`[data-rr-kbd]`).

/** Id of the injected stylesheet. */
const STYLE_ID = 'rr-dk-edit';

/** Class names for a group and the edit bar. */
export const GROUP = {
	root: 'rr-dk-g',
	/** The heading row: name, collapse, count, dots. */
	head: 'rr-dk-gh',
	name: 'rr-dk-gn',
	/** The name while editing: a dashed underline, a press renames. */
	nameEdit: 'rr-dk-gn-edit',
	collapse: 'rr-dk-gc',
	/** "N apps" while collapsed. */
	count: 'rr-dk-gby',
	dots: 'rr-dk-gmore',
	/** The rename field. */
	field: 'rr-dk-gfield',
	/** The line in an empty group: where to add from. */
	empty: 'rr-dk-gempty',
	/** "Drop here" in a slim line. */
	drop: 'rr-dk-gdrop',
	/** The New group well. */
	well: 'rr-dk-gnew',
	/** A dragged group's copy under the pointer. */
	ghost: 'rr-dk-gghost',
} as const;

/** State classes on a group (and on the well). */
export const GROUP_IS = {
	collapsed: 'is-collapsed',
	/** An empty group while editing or dragging: one slim dashed line. */
	slim: 'is-slim',
	/** A slim line that has just appeared: it opens from nothing. */
	opening: 'is-opening',
	/** A slim line on its way out: it folds to nothing. */
	closing: 'is-closing',
	/** A dragged tile is over it. */
	over: 'is-over',
	/** The dragged group's own place. */
	placeholder: 'is-ph',
	/** On the heading: drawn only while editing (a lone group). */
	editOnly: 'is-edit-only',
	shown: 'is-shown',
	/** On the heading: it has dots (on a phone they sit at the far right). */
	hasMore: 'has-more',
	/** On the well: a tile is being dragged. */
	dragging: 'is-dragging',
} as const;

/** Class names for the edit bar. */
export const BAR = {
	root: 'rr-dk-eb',
	/** On the bar's first appearance: it slides up. */
	in: 'is-in',
	/** While something is dragged it steps aside. */
	away: 'is-away',
	label: 'rr-dk-eb-lab',
	walls: 'rr-dk-eb-walls',
	sep: 'rr-dk-eb-sep',
	seg: 'rr-dk-seg',
	tiles: 'rr-dk-eb-tiles',
	done: 'rr-dk-eb-done',
} as const;

const SOFT = 'var(--k-soft,rgba(10,10,10,.05))';
const LINE = 'var(--k-line,rgba(10,10,10,.1))';
const LINE2 = 'var(--k-line-2,rgba(10,10,10,.2))';
const INK = 'var(--rr-text-primary)';
const SECOND = 'var(--rr-text-secondary)';
const RING = 'outline:2px solid var(--rr-border-focus,#0089b8);outline-offset:2px';
const EASE = 'cubic-bezier(.2,.8,.2,1)';
const LIFT = 'var(--k-lift-lg,0 2px 6px rgba(10,10,10,.08),0 24px 60px rgba(10,10,10,.18))';

const G = GROUP;
const I = GROUP_IS;
const B = BAR;

const CSS = [
	// A group: 32px under it, 16px when collapsed (its grid is not drawn)
	`.${G.root}{margin:0 0 32px}`,
	`.${G.root}.${I.collapsed}{margin-bottom:16px}`,
	// Its heading's own margin merges into those 16px, as a block's would (a flex item's never does)
	`.${G.root}.${I.collapsed}>.${G.head}.${G.head}{margin-bottom:0}`,
	// The heading: the name, the collapse chevron right after it, the count or nothing, the dots
	`.${G.head}{display:flex;align-items:center;min-height:28px;margin:0 8px 8px;font-family:var(--rr-font-family)}`,
	`.${G.head}>*+*{margin-left:12px}`,
	`.${G.name}{flex:none;max-width:100%;margin:0;font-size:16px;font-weight:700;line-height:1.35;color:${INK};overflow-wrap:anywhere;word-wrap:break-word}`,
	`.${G.name}.${G.nameEdit}{display:inline-block;padding-bottom:4px;margin-bottom:-6px;border-bottom:2px dashed ${LINE2};cursor:text}`,
	`.${G.name}.${G.nameEdit}:hover{border-bottom-color:${SECOND}}`,
	`.${G.head}>.${G.collapse}{margin-left:4px}`,
	`.${G.collapse}{position:relative;flex:none;display:flex;align-items:center;justify-content:center;width:24px;height:24px;margin:0;padding:0;border:0;border-radius:6px;background:transparent;color:${SECOND};cursor:pointer;outline:none;transition:background-color .12s,color .12s}`,
	`.${G.collapse} svg{transition:transform .18s ${EASE}}`,
	`.${G.collapse}:hover{background:${SOFT};color:${INK}}`,
	`.${I.collapsed} .${G.collapse} svg{-webkit-transform:rotate(-90deg);transform:rotate(-90deg)}`,
	`.${G.count}{flex:0 1 auto;min-width:0;max-width:100%;overflow:hidden;font-size:12px;line-height:1.45;color:${SECOND};white-space:nowrap;text-overflow:ellipsis}`,
	`.${G.dots}{position:relative;flex:none;display:flex;align-items:center;justify-content:center;width:24px;height:24px;padding:0;border:0;border-radius:6px;background:transparent;color:${SECOND};cursor:pointer;opacity:0;outline:none;transition:opacity .12s,background-color .12s}`,
	`.${G.head}:hover .${G.dots},.${G.head}.is-menu .${G.dots},.${G.dots}:focus{opacity:1}`,
	`.${G.dots}:hover{background:${SOFT};color:${INK}}`,
	`[data-rr-kbd] .${G.collapse}:focus,[data-rr-kbd] .${G.dots}:focus,[data-rr-kbd] .${G.well}:focus{${RING}}`,
	// The rename field, in place of the name
	`.${G.field}{width:220px;max-width:100%;height:32px;margin:0;padding:0 10px;box-sizing:border-box;border:1px solid ${LINE2};border-radius:8px;background:var(--k-tile,#fff);color:${INK};font-family:inherit;font-size:16px;font-weight:700;line-height:1.35;outline:none;cursor:text}`,
	`.${G.field}:focus{border-color:var(--rr-border-focus,#0089b8)}`,
	// An empty group drawn as a whole group: where to add from
	`.${G.empty}{grid-column:1/-1;-ms-grid-row-align:center;align-self:center;margin:0 8px;font-size:13px;line-height:1.5;color:${SECOND}}`,
	// A lone group has no heading, except while editing: it opens and folds with a short slide
	`.${G.head}.${I.editOnly}{max-height:40px;overflow:hidden;transition:max-height .22s ease,margin .22s ease,opacity .16s ease}`,
	`.${G.head}.${I.editOnly}:not(.${I.shown}){max-height:0;min-height:0;margin-bottom:0;opacity:0;visibility:hidden}`,
	// A tile dragged over a collapsed group: a soft fill and a solid ink edge round its heading
	`.${G.root}.${I.collapsed}.${I.over}>.${G.head}{border-radius:10px;background:${SOFT};outline:1.5px solid ${INK};outline-offset:4px}`,
	// The dragged group's own place, and its copy under the pointer
	`.${G.root}.${I.placeholder}{border-radius:12px;box-shadow:inset 0 0 0 1.5px ${LINE2};background:${SOFT}}`,
	`.${G.root}.${I.placeholder}>*{visibility:hidden}`,
	`.${G.ghost}{position:fixed;z-index:950;margin:0;max-height:220px;overflow:hidden;padding-top:8px;border-radius:12px;background:var(--k-panel,#f6f5f1);box-shadow:0 0 0 1px ${LINE},${LIFT};opacity:.96;pointer-events:none;font-family:var(--rr-font-family);color:${INK};box-sizing:border-box}`,
	`.${G.ghost} .${G.dots},.${G.ghost} .${G.collapse}{visibility:hidden}`,
	// Slim lines and the New group well: one kind of line, 48px, 1.5px dashed, 12px round, 8px apart (the well's class twice, over a host's button reset)
	`.${G.root}.${I.slim}{margin:0;padding-bottom:8px}`,
	`.${G.root}.${I.slim}>.${G.head},.${G.well}.${G.well}{display:flex;align-items:center;justify-content:flex-start;box-sizing:border-box;height:48px;min-height:48px;margin:0;padding:0 8px 0 16px;border:1.5px dashed ${LINE2};border-radius:12px}`,
	`.${G.root}.${I.slim}>.${G.head}>*+*{margin-left:8px}`,
	`.${G.root}.${I.slim} .${G.name}{min-width:0;font-size:13px;font-weight:600;line-height:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}`,
	`.${G.root}.${I.slim} .${G.name}.${G.nameEdit}{padding-bottom:3px;margin-bottom:-5px}`,
	`.${G.root}.${I.slim} .${G.field}{font-size:13px;font-weight:600}`,
	`.${G.drop}{min-width:0;font-size:12px;line-height:1.45;color:${SECOND};white-space:nowrap;overflow:hidden;text-overflow:ellipsis}`,
	`.${G.root}.${I.slim} .${G.dots}{margin-left:auto}`,
	`.${G.root}.${I.slim}>.${G.head}:hover{border-color:${SECOND}}`,
	`.${G.root}.${I.slim}.${I.over}>.${G.head}{border-style:solid;border-color:${INK};background:${SOFT}}`,
	// Lines that appear open from nothing, 30ms apart; lines that go fold to nothing
	`@-webkit-keyframes rr-dk-slim-in{from{opacity:0;max-height:0;padding-bottom:0}to{opacity:1;max-height:56px}}`,
	`@keyframes rr-dk-slim-in{from{opacity:0;max-height:0;padding-bottom:0}to{opacity:1;max-height:56px}}`,
	`.${G.root}.${I.slim}.${I.opening}{overflow:hidden;-webkit-animation:rr-dk-slim-in 180ms ${EASE} backwards;animation:rr-dk-slim-in 180ms ${EASE} backwards}`,
	`@-webkit-keyframes rr-dk-slim-out{from{max-height:56px}to{opacity:0;max-height:0;padding-bottom:0}}`,
	`@keyframes rr-dk-slim-out{from{max-height:56px}to{opacity:0;max-height:0;padding-bottom:0}}`,
	`.${G.root}.${I.closing}{pointer-events:none;overflow:hidden;-webkit-animation:rr-dk-slim-out 160ms ${EASE} both;animation:rr-dk-slim-out 160ms ${EASE} both}`,
	// The well: "+ New group" while editing, the drop target during a drag
	`.${G.well}{width:100%;margin-bottom:32px;background:transparent;color:${INK};font-family:var(--rr-font-family);font-size:13px;font-weight:600;line-height:1;cursor:pointer;outline:none;transition:background-color .12s,border-color .12s,color .12s}`,
	`.${G.well}>svg{flex:none;margin-right:8px}`,
	`.${G.well}.${G.well}:not(.${I.dragging}):hover{background:${SOFT};border-color:${SECOND}}`,
	`.${G.well}.${I.dragging}{cursor:default}`,
	`.${G.well}.${G.well}.${I.over}{border-style:solid;border-color:${INK};background:${SOFT}}`,
	`@-webkit-keyframes rr-dk-fade{from{opacity:0}}`,
	`@keyframes rr-dk-fade{from{opacity:0}}`,
	`.rr-dk-edit-in .${G.well}{-webkit-animation:rr-dk-fade .16s both;animation:rr-dk-fade .16s both}`,
	// While something is dragged the pointer is a closed hand everywhere
	`.rr-dk-dragging,.rr-dk-dragging *{cursor:-webkit-grabbing!important;cursor:grabbing!important}`,
	// The edit bar: a pill at the bottom centre while editing
	`.${B.root}{position:fixed;z-index:30;left:50%;bottom:24px;display:flex;align-items:center;box-sizing:border-box;padding:8px 10px 8px 16px;border-radius:999px;background:var(--k-panel,#f6f5f1);box-shadow:0 0 0 1px ${LINE},${LIFT};-webkit-transform:translateX(-50%);transform:translateX(-50%);font-family:var(--rr-font-family);color:${INK}}`,
	`.${B.root}>*+*{margin-left:12px}`,
	`.${B.root}.${B.away}{display:none}`,
	`@-webkit-keyframes rr-dk-eb-in{from{opacity:0;-webkit-transform:translate(-50%,12px);transform:translate(-50%,12px)}to{opacity:1;-webkit-transform:translate(-50%,0);transform:translate(-50%,0)}}`,
	`@keyframes rr-dk-eb-in{from{opacity:0;-webkit-transform:translate(-50%,12px);transform:translate(-50%,12px)}to{opacity:1;-webkit-transform:translate(-50%,0);transform:translate(-50%,0)}}`,
	`.${B.root}.${B.in}{-webkit-animation:rr-dk-eb-in .22s ${EASE} both;animation:rr-dk-eb-in .22s ${EASE} both}`,
	`.${B.root} button{font-family:inherit;outline:none}`,
	`[data-rr-kbd] .${B.root} button:focus{${RING}}`,
	`.${B.label}{flex:none;font-size:13px;line-height:1.5;color:${SECOND};white-space:nowrap}`,
	`.${B.walls}{display:flex;align-items:center;flex:none}`,
	`.${B.walls}>*+*{margin-left:6px}`,
	// More than 8 swatches: the strip shows 8 and scrolls sideways, snapping to each; no scrollbar
	`.${B.walls}.is-many{max-width:338px;overflow-x:auto;overflow-y:hidden;-webkit-overflow-scrolling:touch;overscroll-behavior-x:contain;-ms-scroll-snap-type:x mandatory;scroll-snap-type:x mandatory;scroll-padding-left:4px;scroll-padding-right:4px;padding:4px;margin-top:-4px;margin-bottom:-4px;scrollbar-width:none;-ms-overflow-style:none}`,
	`.${B.walls}.is-many::-webkit-scrollbar{display:none}`,
	`.${B.walls}.is-many>*{scroll-snap-align:start}`,
	`.${B.sep}{flex:none;width:1px;height:22px;background:${LINE2}}`,
	// A segment: a soft track, the chosen one a white chip (never cyan)
	`.${B.seg}{display:inline-flex;flex:none;padding:2px;border-radius:8px;background:${SOFT}}`,
	`.${B.seg} button{display:inline-flex;align-items:center;height:28px;margin:0;padding:0 12px;border:0;border-radius:6px;background:transparent;color:${SECOND};font-size:13px;font-weight:400;line-height:1.5;white-space:nowrap;cursor:pointer}`,
	`.${B.seg} button>svg{flex:none}`,
	`.${B.seg} button>svg+span{margin-left:6px}`,
	`.${B.seg} button.is-on{background:var(--k-tile,#fff);color:${INK};font-weight:600;box-shadow:0 1px 2px rgba(0,0,0,.12)}`,
	`.${B.done}{display:inline-flex;align-items:center;justify-content:center;flex:none;min-width:72px;height:34px;margin:0;padding:0 16px;box-sizing:border-box;border:1px solid var(--k-ink,#0a0a0a);border-radius:999px;background:var(--k-ink,#0a0a0a);color:var(--k-on-ink,#f0efe9);font-size:13px;font-weight:600;line-height:1;white-space:nowrap;cursor:pointer;transition:opacity .15s}`,
	`.${B.done}:hover{opacity:.88}`,
	// After the last line, the bar's own spacing (the button's margin reset above would take it away)
	`.${B.root}>.${B.done}{margin-left:12px}`,
	// A narrow window: the words go, the bar never runs past the window, the strip shows 5
	'@media (max-width:940px){' +
		[
			`.${B.root}{max-width:calc(100% - 32px)}`,
			`.${B.root}>*+*,.${B.root}>.${B.done}{margin-left:8px}`,
			`.${B.label},.${B.seg} button>span{display:none}`,
			// The hidden words take no space, so the swatches start at the bar's edge
			`.${B.root}>.${B.label}+*{margin-left:0}`,
			`.${B.walls}{min-width:0;flex:0 1 auto}`,
			`.${B.walls}.is-many{max-width:212px}`,
		].join('') +
		'}',
	// A phone: no first line or Details/Icons, a strip of 3, a lower and tighter bar; group dots always shown, at the right
	'@media (max-width:600px){' +
		[
			`.${B.root}{bottom:16px;bottom:max(16px, env(safe-area-inset-bottom));max-width:calc(100% - 24px);padding:6px 8px 6px 12px}`,
			`.${B.root}>.${B.sep}.is-first{display:none}`,
			`.${B.root}>.${B.sep}.is-first+*{margin-left:8px}`,
			`.${B.walls}.is-many{max-width:128px}`,
			`.${B.done}{min-width:0;height:40px;padding:0 14px}`,
			`.${G.head}{flex-wrap:wrap;margin:0 0 12px}`,
			`.${G.head}.${I.hasMore}{position:relative;padding-right:40px}`,
			`.${G.head}>.${G.dots}{position:absolute;top:-2px;right:0;width:32px;height:32px;margin:0;opacity:1}`,
			`.${G.root}.${I.slim}>.${G.head}{padding-right:4px;flex-wrap:nowrap}`,
			`.${G.root}.${I.slim}>.${G.head}>.${G.dots}{position:relative;top:0;margin:0 0 0 auto}`,
			`.${G.collapse}:after{content:'';position:absolute;top:-10px;right:-10px;bottom:-10px;left:-10px}`,
		].join('') +
		'}',
	`@media (hover:none){.${G.dots}{opacity:1}}`,
	'@media (prefers-reduced-motion:reduce){' +
		[
			`.${G.head}.${I.editOnly},.${G.collapse} svg{transition:none}`,
			`.${G.root}.${I.slim}.${I.opening},.${G.root}.${I.closing},.${B.root}.${B.in},.rr-dk-edit-in .${G.well}{-webkit-animation:none!important;animation:none!important}`,
			`.${G.root}.${I.closing}{display:none}`,
		].join('') +
		'}',
].join('');

/** Inject the stylesheet once per document (a no-op where there is no document). */
export function injectEditStyles(): void {
	if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
	if (document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}
