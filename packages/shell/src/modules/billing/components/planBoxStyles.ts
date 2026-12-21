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

/**
 * The plan box's look, as one stylesheet injected once per document. One
 * element (the box) toggles `is-folded`: open it is a soft card with the
 * ring, the plan and the buttons; folded it closes round the ring, a 44px
 * chip. Width, padding and the ring's scale move on one curve. Plain values
 * for older browsers: no color-mix, no :has, no inset, no flex gap; the
 * keyboard ring reads `data-rr-kbd` on the document element.
 */

import { PLAN_CARD_WIDTH } from '../planBox';

/** Id of the injected stylesheet. */
const STYLE_ID = 'rr-dk-plan-box';

/** Class names for the box's parts. */
export const PB = {
	box: 'rr-dk-pb',
	folded: 'is-folded',
	alerted: 'has-alert',
	top: 'rr-dk-pb-top',
	slot: 'rr-dk-pb-slot',
	ring: 'rr-dk-pb-ring',
	track: 'rr-dk-pb-track',
	arc: 'rr-dk-pb-arc',
	empty: 'is-empty',
	n: 'rr-dk-pb-n',
	alert: 'rr-dk-pb-alert',
	pop: 'is-pop',
	id: 'rr-dk-pb-id',
	fx: 'rr-dk-pb-fx',
	clip: 'rr-dk-pb-clip',
	in: 'rr-dk-pb-in',
	full: 'is-full',
	more: 'is-more',
	name: 'rr-dk-pb-name',
	cap: 'rr-dk-pb-cap',
	badge: 'rr-dk-pb-badge',
	info: 'is-info',
	warning: 'is-warning',
	fold: 'rr-dk-pb-fold',
	tip: 'rr-dk-pb-tip',
	tipAlert: 'rr-dk-pb-tip-alert',
	low: 'rr-dk-pb-low',
	sentence: 'rr-dk-pb-sentence',
	actions: 'rr-dk-pb-actions',
	quiet: 'is-quiet',
	cta: 'rr-dk-pb-cta',
	link: 'rr-dk-pb-link',
	instant: 'is-instant',
	rail: 'rr-dk-pb-rail',
	line: 'rr-dk-pb-line',
	centre: 'is-centre',
	phone: 'is-phone',
} as const;

/** The open card's padding, in px. */
const PAD = 20;
/** The ring's slot beside the plan's name in the open card (the ring and its margin), in px. */
const SLOT = 80 + 14;
/** The room the top row keeps at its right for the minimise button, in px. */
const TOP_RIGHT = 8;
/** The room each row's clip keeps at its sides, so a focus ring at a button's edge is not cut, in px. */
const RING_ROOM = 12;

const T = '.46s cubic-bezier(0.22,1,0.36,1)';
const B = `.${PB.box}`;
const F = `${B}.${PB.folded}`;
const DARK = ":root[data-rr-mode='dark']";
/** In the rail the open card is the rail's width: its words keep their open width while the box folds and opens, so they never rewrap. */
const RAIL_IN = PLAN_CARD_WIDTH - 2 * PAD;

const CSS = [
	`${B}{position:relative;pointer-events:auto;display:flex;flex-direction:column;box-sizing:border-box;width:100%;margin-left:auto;padding:${PAD}px;border-radius:22px;background:var(--k-tile,#fff);color:var(--rr-text-primary);font-family:var(--rr-font-family);text-align:left;box-shadow:0 1px 2px rgba(10,10,10,.03),0 10px 32px -12px rgba(10,10,10,.14);transition:width ${T},padding ${T},border-radius ${T},box-shadow .24s}`,
	`${B}:hover{box-shadow:0 1px 2px rgba(10,10,10,.04),0 14px 36px -12px rgba(10,10,10,.18)}`,
	`${DARK} ${B}{box-shadow:inset 0 0 0 1px rgba(255,255,255,.04),0 12px 32px -12px rgba(0,0,0,.7)}`,
	`${DARK} ${B}:hover{box-shadow:inset 0 0 0 1px rgba(255,255,255,.06),0 14px 36px -12px rgba(0,0,0,.8)}`,
	`.${PB.top}{display:flex;align-items:center;padding-right:${TOP_RIGHT}px;transition:padding ${T}}`,
	// The ring: drawn at 80px and scaled from its top left while its slot shrinks
	`.${PB.slot}{position:relative;flex:none;width:80px;height:80px;margin-right:14px;transition:width ${T},height ${T},margin ${T}}`,
	`.${PB.ring}{position:absolute;top:0;left:0;width:80px;height:80px;-webkit-transform-origin:0 0;transform-origin:0 0;transition:transform ${T}}`,
	`.${PB.ring} svg{display:block;width:100%;height:100%;overflow:visible;-webkit-transform:rotate(-90deg);transform:rotate(-90deg);transition:filter .24s}`,
	`.${PB.ring} circle{fill:none;stroke-width:5;transition:stroke-width ${T},stroke .24s}`,
	`.${PB.track}{stroke:rgba(10,10,10,.07)}`,
	`${DARK} .${PB.track}{stroke:rgba(255,255,255,.14)}`,
	`${F} .${PB.track}{stroke:rgba(10,10,10,.11)}`,
	`${DARK} ${F} .${PB.track}{stroke:rgba(255,255,255,.22)}`,
	`${DARK} ${F}{box-shadow:inset 0 0 0 1px rgba(255,255,255,.08),0 8px 24px -10px rgba(0,0,0,.8)}`,
	`.${PB.arc}{stroke:var(--rr-accent);stroke-linecap:round;stroke-dasharray:100 100;transition:stroke-dashoffset ${T},stroke-width ${T},stroke .24s}`,
	`.${PB.arc}.${PB.empty}{opacity:0}`,
	`${B}.${PB.alerted} .${PB.arc}{stroke:var(--rr-text-primary)}`,
	`${B}:not(.${PB.alerted}):hover .${PB.arc}{stroke:#2eb4e0}`,
	`${DARK} ${B}:not(.${PB.alerted}):hover .${PB.arc}{stroke:#2ec6ef}`,
	`${B}:not(.${PB.alerted}):hover .${PB.ring} svg{filter:drop-shadow(0 0 3px rgba(0,163,217,.3))}`,
	`${DARK} ${B}:not(.${PB.alerted}):hover .${PB.ring} svg{filter:drop-shadow(0 0 3px rgba(0,185,236,.3))}`,
	`.${PB.n}{position:absolute;top:0;right:0;bottom:0;left:0;display:flex;align-items:center;justify-content:center;font-size:16px;font-weight:700;line-height:1.35;letter-spacing:-.2px;font-variant-numeric:tabular-nums;color:var(--rr-text-primary);transition:opacity .2s}`,
	// The "!": rides the ring's top left as the slot shrinks; a thin ring of the card's colour keeps it off the arc
	`.${PB.alert}{position:absolute;top:calc(17.9% - 10px);left:calc(17.9% - 10px);display:flex;align-items:center;justify-content:center;width:20px;height:20px;border-radius:999px;background:var(--k-ink,#0a0a0a);color:var(--k-on-ink,#f0efe9);box-shadow:0 0 0 2px var(--k-tile,#fff);font-size:11px;font-weight:800;line-height:1;transition:width ${T},height ${T},top ${T},left ${T}}`,
	'@-webkit-keyframes rr-dk-pb-pop{from{-webkit-transform:scale(.3);opacity:0}to{-webkit-transform:scale(1);opacity:1}}',
	'@keyframes rr-dk-pb-pop{from{transform:scale(.3);opacity:0}to{transform:scale(1);opacity:1}}',
	`.${PB.alert}.${PB.pop}{-webkit-animation:rr-dk-pb-pop .5s cubic-bezier(.34,1.4,.64,1) .3s both;animation:rr-dk-pb-pop .5s cubic-bezier(.34,1.4,.64,1) .3s both}`,
	// The plan's name and caption beside the ring, and the rows under it: each folds as a grid row, 1fr to 0fr,
	// so a press mid-motion turns it round from where it is (a browser that cannot glide grid rows just jumps)
	`.${PB.id}{display:flex;flex:1;flex-direction:column;justify-content:center;min-width:0}`,
	`.${PB.fx}{display:grid;grid-template-rows:1fr;opacity:1;visibility:visible;transition:grid-template-rows ${T},opacity .3s ease .16s,visibility 0s}`,
	`.${PB.clip}{min-height:0;overflow:hidden;margin:0 -${RING_ROOM}px;padding:0 ${RING_ROOM}px}`,
	`.${PB.full} .${PB.in}{display:flex;flex-direction:column;align-items:flex-start}`,
	`.${PB.full} .${PB.in}>*+*{margin-top:2px}`,
	`.${PB.rail} .${PB.more} .${PB.in}{width:${RAIL_IN}px}`,
	`.${PB.rail} .${PB.full} .${PB.in}{width:${RAIL_IN - TOP_RIGHT - SLOT}px}`,
	`.${PB.name}{font-size:18px;font-weight:700;line-height:1.3;letter-spacing:-.3px;white-space:nowrap;color:var(--rr-text-primary)}`,
	`.${PB.cap}{font-size:12px;font-weight:400;line-height:1.45;color:var(--rr-text-secondary);text-wrap:balance}`,
	`.${PB.in}>.${PB.badge}{display:inline-flex;align-items:center;height:20px;margin:6px 0 2px;padding:0 8px;border-radius:999px;font-size:11px;font-weight:600;line-height:1.3;white-space:nowrap}`,
	`.${PB.badge}.${PB.info}{color:var(--rr-color-info);background:rgba(0,137,184,.1)}`,
	`${DARK} .${PB.badge}.${PB.info}{background:rgba(0,185,236,.1)}`,
	`.${PB.badge}.${PB.warning}{color:var(--rr-text-primary);background:rgba(232,185,49,.18)}`,
	`${DARK} .${PB.badge}.${PB.warning}{background:rgba(204,167,0,.18)}`,
	// Minimise (open) and the ring itself (folded): one button that grows over the chip
	`.${PB.fold}{position:absolute;top:14px;right:14px;display:flex;align-items:center;justify-content:center;width:28px;height:28px;margin:0;padding:0;border:0;border-radius:999px;background:transparent;color:var(--rr-text-secondary);opacity:.7;cursor:pointer;outline:none;transition:background-color .16s,color .16s,opacity .16s,top ${T},right ${T},width ${T},height ${T}}`,
	`${B}:hover .${PB.fold}{opacity:1}`,
	`.${PB.fold}:hover{background:var(--k-soft,rgba(10,10,10,.05));color:var(--rr-text-primary)}`,
	`[data-rr-kbd] .${PB.fold}:focus{opacity:1;outline:2px solid var(--rr-border-focus,#0089b8);outline-offset:2px}`,
	`.${PB.fold} svg{transition:opacity .1s}`,
	// Under the ring: the low line, the sentence, then one big ink button with a quiet link under it
	`.${PB.more} .${PB.in}{padding-top:20px}`,
	`.${PB.more} .${PB.in}>*+*{margin-top:16px}`,
	`.${PB.low}{display:block;margin:0;font-size:12px;line-height:1.45;color:var(--rr-text-primary)}`,
	`.${PB.low} b{font-weight:600}`,
	`.${PB.sentence}{margin:0;font-size:12px;line-height:1.45;color:var(--rr-text-secondary)}`,
	`.${PB.actions}{display:flex;flex-direction:column;align-items:stretch}`,
	`.${PB.actions}>*+*{margin-top:4px}`,
	// The link under the big button keeps its 4px (its own margin reset below would take it)
	`.${PB.actions}>*+.${PB.link}{margin-top:4px}`,
	`.${PB.cta}{display:flex;align-items:center;justify-content:center;width:100%;height:48px;margin:0;padding:0 12px;box-sizing:border-box;border:1px solid transparent;border-radius:14px;background:var(--k-ink,#0a0a0a);color:var(--k-on-ink,#f0efe9);font-family:inherit;font-size:13px;font-weight:600;line-height:1;white-space:nowrap;cursor:pointer;outline:none;transition:opacity .16s,transform .1s}`,
	`.${PB.cta}:hover{opacity:.88}`,
	`.${PB.cta}:active{-webkit-transform:scale(.99);transform:scale(.99)}`,
	`.${PB.link}{align-self:center;height:32px;margin:0;padding:0 8px;border:0;border-radius:8px;background:transparent;color:var(--rr-text-secondary);font-family:inherit;font-size:13px;font-weight:600;line-height:1;cursor:pointer;outline:none;transition:color .16s}`,
	`.${PB.link}:hover{color:var(--rr-text-primary)}`,
	`[data-rr-kbd] .${PB.cta}:focus,[data-rr-kbd] .${PB.link}:focus{outline:2px solid var(--rr-border-focus,#0089b8);outline-offset:2px}`,
	`.${PB.actions}.${PB.quiet}{flex-direction:row;justify-content:flex-start;margin-left:-8px}`,
	`.${PB.actions}.${PB.quiet}>*+*{margin-top:0;margin-left:8px}`,
	`.${PB.actions}.${PB.quiet}>.${PB.link}{align-self:auto}`,
	// The tooltip, folded only: under the ring, on hover or keyboard focus, after a short wait
	`.${PB.tip}{position:absolute;top:calc(100% + 8px);right:0;z-index:2;display:flex;flex-direction:column;padding:8px 12px;border-radius:10px;background:var(--k-ink,#0a0a0a);color:var(--k-on-ink,#f0efe9);font-size:12px;font-weight:400;line-height:1.45;white-space:nowrap;pointer-events:none;opacity:0;visibility:hidden;-webkit-transform:translateY(-4px);transform:translateY(-4px);transition:opacity .14s,transform .14s,visibility 0s .14s}`,
	`.${PB.tip}>*+*{margin-top:2px}`,
	`.${PB.tip} b{font-weight:600}`,
	`.${PB.tip}>span{opacity:.72}`,
	`.${PB.tip}>.${PB.tipAlert}{opacity:1;font-weight:600}`,
	`${F} .${PB.fold}:hover+.${PB.tip},[data-rr-kbd] ${F} .${PB.fold}:focus+.${PB.tip}{opacity:1;visibility:visible;-webkit-transform:none;transform:none;transition:opacity .16s .2s,transform .16s .2s,visibility 0s .2s}`,
	// Folded: the card closes round the ring; the words fade first, the shape follows on the one curve
	`${F}{width:44px;padding:4px;border-radius:22px}`,
	`${F} .${PB.fx}{grid-template-rows:0fr;opacity:0;visibility:hidden;transition:grid-template-rows ${T},opacity .1s,visibility 0s .46s}`,
	`${F} .${PB.top}{padding-right:0}`,
	`${F} .${PB.slot}{width:36px;height:36px;margin-right:0}`,
	`${F} .${PB.ring}{-webkit-transform:scale(.45);transform:scale(.45)}`,
	`${F} .${PB.ring} circle{stroke-width:10}`,
	`${F} .${PB.n}{opacity:0;transition:opacity .12s}`,
	`${F} .${PB.alert}{top:calc(17.9% - 8px);left:calc(17.9% - 8px);width:16px;height:16px}`,
	`${F} .${PB.fold}{top:0;right:0;width:44px;height:44px;opacity:1}`,
	`${F} .${PB.fold}:hover{background:transparent}`,
	`${F} .${PB.fold} svg{opacity:0}`,
	// The open card on its own line under the greeting (a narrow window, a phone): opens and folds at once
	`.${PB.line}>${B},.${PB.line}>${B} *{transition:none!important}`,
	// A fold or open the window's width made: at once
	`${B}.${PB.instant},${B}.${PB.instant} *{transition:none!important}`,
	`.${PB.line}>${B}{max-width:360px}`,
	`.${PB.line}.${PB.centre}>${B}{margin-right:auto}`,
	`.${PB.line}.${PB.phone}>${B}{max-width:none}`,
	`.${PB.line}.${PB.phone}>${B}:not(.${PB.folded}){padding:16px}`,
	`@media (max-width:600px){.${PB.fold}::after{content:'';position:absolute;top:-8px;right:-8px;bottom:-8px;left:-8px}}`,
	`@media (prefers-reduced-motion:reduce){${B},${B} *{transition:none!important}.${PB.alert}.${PB.pop}{-webkit-animation:none;animation:none}}`,
].join('');

/** Inject the plan box's stylesheet once per document (a no-op where there is no document). */
export function injectPlanBoxStyles(): void {
	if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
	if (document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}
