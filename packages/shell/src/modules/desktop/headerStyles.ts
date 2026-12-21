// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP HEADER STYLES — the greeting's fade, the pencil and its tip, and
// where the plan box sits in the header
// =============================================================================
//
// Inline styles cannot do :hover, media queries or keyframes, so the header's
// few rules live in one stylesheet injected once per document. Colours come
// from the --k-* set (themes/deskTokens.ts) with the light value as fallback.

import { PB } from '../billing/components/planBoxStyles';

/** Id of the injected stylesheet. */
const STYLE_ID = 'rr-dk-head';

/** The class that fades the header in when the Desktop enters. */
export const HEAD_ENTER = 'rr-dk-head-in';
/** The class that fades a name in once the person has given it. */
export const NAME_IN = 'rr-dk-name-in';
/** The pencil's wrapper (holds the button and its tip). */
export const EDIT_WRAP = 'rr-dk-edit-wrap';
/** The pencil button. */
export const EDIT_BUTTON = 'rr-dk-edit';
/** The pencil's tip. */
export const EDIT_TIP = 'rr-dk-edit-tip';
/** On the tip: placed beside the pencil instead of under it (the centred look). */
export const EDIT_TIP_SIDE = 'is-side';
/** On the pencil: kept in place but not shown (the name is not given yet). */
export const EDIT_WAITING = 'is-waiting';
/** The plan box's own line under the greeting, and the ring's place in the greeting row. */
export const PLAN_LINE = 'rr-dk-pb-line';
/** On the plan box's line: the centred Day 1 look. */
export const PLAN_LINE_CENTRE = 'is-centre';
/** On the plan box's line: a phone. */
export const PLAN_LINE_PHONE = 'is-phone';

const PLAN_BOX = `.${PLAN_LINE}>.${PB.box}`;

const CSS = [
	'@keyframes rr-dk-fade{from{opacity:0}}',
	`.${HEAD_ENTER}{-webkit-animation:rr-dk-fade .3s both;animation:rr-dk-fade .3s both}`,
	`.${NAME_IN}{-webkit-animation:rr-dk-fade .36s ease-out both;animation:rr-dk-fade .36s ease-out both}`,
	`.${EDIT_WRAP}{position:relative;display:inline-flex;flex:none;margin-left:8px}`,
	`.${EDIT_BUTTON}{position:relative;display:inline-flex;align-items:center;justify-content:center;flex:none;width:32px;height:32px;margin:0;padding:0;border:0;border-radius:50%;background:transparent;color:var(--rr-text-primary);opacity:.4;cursor:pointer;outline:none;transition:opacity .12s,background-color .12s}`,
	`.${EDIT_BUTTON}:hover,.${EDIT_BUTTON}[aria-pressed='true'],[data-rr-kbd] .${EDIT_BUTTON}:focus{opacity:1;background:var(--k-soft,rgba(10,10,10,.05))}`,
	`[data-rr-kbd] .${EDIT_BUTTON}:focus{outline:2px solid var(--rr-border-focus,#0089b8);outline-offset:2px}`,
	`.${EDIT_BUTTON}.${EDIT_WAITING}{visibility:hidden}`,
	`.${EDIT_TIP}{position:absolute;z-index:20;top:calc(100% + 6px);left:50%;transform:translateX(-50%);width:max-content;padding:6px 10px;border-radius:8px;background:var(--k-panel,#f6f5f1);box-shadow:0 0 0 1px var(--k-line,rgba(10,10,10,.1)),var(--k-lift-lg,0 2px 6px rgba(10,10,10,.08),0 24px 60px rgba(10,10,10,.18));font-size:12px;font-weight:400;line-height:1.45;letter-spacing:0;color:var(--rr-text-primary);white-space:nowrap;pointer-events:none;visibility:hidden;opacity:0;transition:opacity .12s,visibility 0s linear .12s}`,
	`.${EDIT_TIP}.${EDIT_TIP_SIDE}{top:50%;left:calc(100% + 8px);transform:translateY(-50%)}`,
	`.${EDIT_WRAP}:hover .${EDIT_BUTTON}:not(.${EDIT_WAITING})+.${EDIT_TIP}{visibility:visible;opacity:1;transition:opacity .12s .3s,visibility 0s .3s}`,
	`[data-rr-kbd] .${EDIT_BUTTON}:focus+.${EDIT_TIP}{visibility:visible;opacity:1;transition:opacity .12s,visibility 0s}`,
	// The plan box on its own line under the greeting (a narrow window, a phone): it opens and folds at once
	`${PLAN_BOX},${PLAN_BOX} *{transition:none!important}`,
	`${PLAN_BOX}{max-width:360px}`,
	`.${PLAN_LINE}.${PLAN_LINE_CENTRE}>.${PB.box}{margin-right:auto}`,
	`.${PLAN_LINE}.${PLAN_LINE_PHONE}>.${PB.box}{max-width:none}`,
	`.${PLAN_LINE}.${PLAN_LINE_PHONE}>.${PB.box}:not(.${PB.folded}){padding:16px}`,
	// A phone: no tip, and a 44px tap around the 32px circle
	`@media (max-width:600px){.${EDIT_TIP}{display:none}.${EDIT_BUTTON}::after{content:'';position:absolute;top:-6px;right:-6px;bottom:-6px;left:-6px}}`,
	`@media (prefers-reduced-motion:reduce){.${HEAD_ENTER}{-webkit-animation-duration:.15s;animation-duration:.15s}.${NAME_IN}{-webkit-animation:none;animation:none}}`,
].join('');

/** Inject the header's stylesheet once per document (a no-op where there is no document). */
export function injectHeaderStyles(): void {
	if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
	if (document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}
