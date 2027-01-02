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
// FIRST-USE WINDOW: the name, then what comes next
// =============================================================================
//
// Shown once, the first time a person reaches the Desktop. One window and one
// dim, in steps:
//
//   name   "What should we call you?" with the mascot peeking over the top
//          of the card: it watches the field while the person types and is
//          glad once there is a name, and the line under the field answers
//          with the name. Prefilled with the name the sign-in has. The name
//          is required: Continue with the field empty shakes it and says so,
//          and Escape does nothing.
//   setup  For a person who joined by invite: what their workspace set up
//          for them, then "Show me around" (the tour) or "Go to my Desktop".
//   role   "Where do you want to start?": two cards in a radio group. The
//          answer is what the Desktop starts from, so it is required too.
//
// The window keeps its top row (Back, a dot per step) and its foot; between
// two window steps the words cross-fade with a short slide and the height
// glides. The role question has its own wider box: the window travels into
// it, and back on Back. On a phone every step is a sheet from the bottom.
// Reduced motion: nothing travels or slides; the words cross-fade.
//
// When the window closes for good it closes into its mascot and tells the
// Desktop where the mascot is (onLeave), so the Desktop's own mascot carries
// on from that spot: one character from the name to the tour's first stop.
// On a short window the card scrolls inside itself and the mascot steps aside.

import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ArrowLeft } from 'lucide-react';
import { acquireOverlayLayer, FOCUSABLE_SELECTOR, isTopOverlayLayer, releaseOverlayLayer, trapFocus, EASE } from 'shell';
import type { FirstUseMode } from 'shell';
import { GuideMascot, type GuideMood } from '../guide';
import { NAME_NEEDED, NAME_WHY, cleanName, nameReady, type NameRefusal } from './nameRule';

// =============================================================================
// TYPES
// =============================================================================

/** One step of the first-use window. */
export type FirstUseStep = 'name' | 'setup' | 'role';

/** What an invited person's workspace set up for them. */
export interface IFirstUseSetup {
	/** The workspace's name. */
	workspace: string;
	/** How many apps a team or the workspace put on their Desktop. */
	count: number;
	/** The team (or the workspace) they came from. */
	from: string;
}

/** Props for {@link FirstUseDialog}. */
export interface IFirstUseDialogProps {
	/** The steps, in order. */
	steps: readonly FirstUseStep[];
	/** The name the sign-in already has, to start the name field with. */
	givenName?: string;
	/** For the setup step. */
	setup?: IFirstUseSetup;
	/** Told which step is showing, each time it changes. */
	onStep?: (step: FirstUseStep) => void;
	/** Continue on the name step, with the name. */
	onName?: (name: string) => void;
	/** The role question's answer. */
	onAnswer?: (mode: FirstUseMode) => void;
	/** The setup step closes: true to start the tour, false to go to the Desktop. */
	onSetupDone?: (tour: boolean) => void;
	/**
	 * The window starts to close with more to come (the starter apps, the tour): where its mascot is on screen,
	 * or null when it shows none (a short window), so the Desktop's mascot can carry on from there.
	 */
	onLeave?: (from: DOMRect | null) => void;
	/** The window has closed after the name step, when that is its last step. */
	onClosed?: () => void;
}

/** One answer's card. */
interface Role {
	mode: FirstUseMode;
	title: string;
	who: string;
	also: string;
	/** The soft colour field's tone. */
	tone: 'warm' | 'cool';
}

/** The answers, ready-made apps first. The cards name no apps. */
const ROLES: Role[] = [
	{ mode: 'user', title: 'Use ready-made apps', who: 'For people who want results, not setup.', also: 'You can start building any time.', tone: 'warm' },
	{ mode: 'builder', title: 'Build your own', who: 'For people who make their own agents and apps.', also: 'You can add ready-made apps any time.', tone: 'cool' },
];

/** Counts as the setup step says them. */
const COUNT = ['No', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine'];

/** A pointer must have moved, and this long passed, before hover lights a card. */
const HOVER_GRACE_MS = 350;
/** The window's glides: the height, the box travelling into the question. */
const GLIDE_MS = 320;
/** How long the line under the field says why a key was refused. */
const WHY_MS = 2200;
/** The mascot's size over the card, in px. */
const MASCOT_PX = 104;
/** After the last key, how long before the mascot is glad and the line answers with the name. */
const MEET_MS = 520;
/** How long the mascot stays glad. */
const GLAD_MS = 1500;
/** How long the window takes to close into its mascot. */
const LEAVE_MS = 240;

// =============================================================================
// STYLES
// =============================================================================

const STYLE_ID = 'rr-dk-ask';
const C = {
	wrap: 'rr-dk-ask-wrap',
	dim: 'rr-dk-ask-dim',
	box: 'rr-dk-fu',
	win: 'is-win',
	ask: 'rr-dk-ask',
	top: 'rr-dk-fu-top',
	back: 'rr-dk-fu-back',
	dots: 'rr-dk-fu-dots',
	av: 'rr-dk-fu-av',
	face: 'rr-dk-fu-face',
	view: 'rr-dk-fu-view',
	body: 'rr-dk-fu-body',
	field: 'rr-dk-fu-field',
	note: 'rr-dk-fu-note',
	quote: 'rr-dk-fu-quote',
	foot: 'rr-dk-fu-foot',
	btn: 'rr-dk-fu-btn',
	main: 'is-main',
	quiet: 'is-quiet',
	alt: 'rr-dk-fu-alt',
	live: 'rr-dk-fu-live',
	h2: 'rr-dk-ask-h2',
	lead: 'rr-dk-ask-lead',
	roles: 'rr-dk-ask-roles',
	role: 'rr-dk-ask-role',
	lit: 'is-lit',
	soft: 'rr-dk-field',
	words: 'rr-dk-ask-words',
	title: 'rr-dk-ask-title',
	who: 'rr-dk-ask-who',
	also: 'rr-dk-ask-also',
} as const;

const GRAIN = "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.9' numOctaves='3' stitchTiles='stitch'/%3E%3CfeColorMatrix values='0 0 0 0 0.5 0 0 0 0 0.5 0 0 0 0 0.5 0 0 0 1.1 -0.2'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E\")";
const CSS = [
	`.${C.wrap}{position:fixed;top:0;right:0;bottom:0;left:0;z-index:2000;font-family:var(--rr-font-family);font-size:13px;line-height:1.5;color:var(--rr-text-primary);transition:opacity .2s cubic-bezier(.4,0,1,1)}`,
	`.${C.wrap}.is-leaving{opacity:0;pointer-events:none}`,
	`.${C.wrap} *{box-sizing:border-box}`,
	'@-webkit-keyframes rr-dk-ask-fade{from{opacity:0}}@keyframes rr-dk-ask-fade{from{opacity:0}}',
	// The dim: soft and blurred when the steps end at the question, darker and clear before an invited person's tour
	`.${C.dim}{position:absolute;top:0;right:0;bottom:0;left:0;background:rgba(14,13,24,.3);-webkit-backdrop-filter:blur(5px);backdrop-filter:blur(5px);-webkit-animation:rr-dk-ask-fade .25s ease;animation:rr-dk-ask-fade .25s ease}`,
	`.${C.dim}.is-deep{-webkit-backdrop-filter:none;backdrop-filter:none}`,
	`[data-rr-mode='dark'] .${C.dim}.is-deep{background:rgba(0,0,0,.44)}`,
	'@keyframes rr-dk-fu-pop{from{opacity:0;-webkit-transform:translate(-50%,-46%) scale(.94);transform:translate(-50%,-46%) scale(.94)}to{opacity:1;-webkit-transform:translate(-50%,-50%) scale(1);transform:translate(-50%,-50%) scale(1)}}',
	`@keyframes rr-dk-ask-pop{from{opacity:0;-webkit-transform:translate(-50%,-50%) translateY(12px) scale(.97);transform:translate(-50%,-50%) translateY(12px) scale(.97)}}`,
	// The box: the window, or the wider question
	`.${C.box}{position:absolute;left:50%;top:50%;display:-webkit-box;display:-webkit-flex;display:flex;-webkit-box-orient:vertical;-webkit-flex-direction:column;flex-direction:column;width:440px;max-width:calc(100% - 32px);max-height:calc(100% - 32px);padding:12px 32px 28px;border-radius:24px;overflow:hidden;background:var(--rr-bg-paper);box-shadow:0 30px 80px var(--rr-shadow-widget);text-align:center;outline:none;-webkit-transform:translate(-50%,-50%);transform:translate(-50%,-50%);-webkit-animation:rr-dk-fu-pop .32s cubic-bezier(.2,.9,.3,1.2);animation:rr-dk-fu-pop .32s cubic-bezier(.2,.9,.3,1.2)}`,
	`.${C.box}.${C.ask}{width:580px;padding:12px 28px 28px;overflow:auto;-webkit-animation:rr-dk-ask-pop .32s ${EASE};animation:rr-dk-ask-pop .32s ${EASE}}`,
	`.${C.box}.is-still{-webkit-animation:none;animation:none}`,
	// The window: the mascot stands over its top edge, so it does not crop; its words scroll inside it when the window is short
	`.${C.box}.${C.win}{width:400px;margin-top:22px;max-height:calc(100% - 132px);padding:0 28px 24px;border:1px solid var(--rr-border);border-radius:20px;overflow:visible}`,
	`.${C.box}.${C.win} h2{font-size:22px;letter-spacing:-.3px;overflow-wrap:anywhere}`,
	// Closing for good: into the mascot at its top
	`.${C.box}.is-closing{opacity:0;-webkit-transform:translate(-50%,-50%) scale(.6);transform:translate(-50%,-50%) scale(.6);-webkit-transform-origin:50% 0;transform-origin:50% 0;transition:opacity ${LEAVE_MS - 60}ms cubic-bezier(.4,0,1,1),-webkit-transform ${LEAVE_MS}ms ${EASE};transition:opacity ${LEAVE_MS - 60}ms cubic-bezier(.4,0,1,1),transform ${LEAVE_MS}ms ${EASE}}`,
	// While the box travels into its new size, it waits see-through and its words come in late
	`.${C.box}.is-morph-in{background:transparent;box-shadow:none;-webkit-animation:none;animation:none}`,
	`.${C.box}.is-ghost{z-index:0;-webkit-animation:none;animation:none;pointer-events:none;-webkit-transform:none;transform:none;max-width:none;max-height:none}`,
	`.${C.box}.is-ghost>*{-webkit-box-flex:0;-webkit-flex:none;flex:none}`,
	// The top row: Back keeps its place when hidden, so the dots never shift. It comes last in the Tab order.
	`.${C.top}{-webkit-box-ordinal-group:0;-webkit-order:-1;order:-1;-webkit-flex:none;flex:none;display:grid;grid-template-columns:1fr auto 1fr;-webkit-box-align:center;-webkit-align-items:center;align-items:center;min-height:28px;margin:0 -20px}`,
	`.${C.ask} .${C.top}{margin:0 -16px}`,
	// In the window the row lies over the card's top corners, clear of the mascot: Back at the left, the dots at the right
	`.${C.win} .${C.top}{position:absolute;top:4px;left:6px;right:18px;margin:0;grid-template-columns:1fr auto}`,
	`.${C.back}{position:relative;z-index:0;justify-self:start;display:grid;place-items:center;width:44px;height:44px;margin:0 0 0 2px;padding:0;border:0;border-radius:50%;background:none;color:var(--rr-text-primary);cursor:pointer}`,
	`.${C.back}::before{content:'';position:absolute;top:3px;right:3px;bottom:3px;left:3px;z-index:-1;border-radius:50%;background:var(--rr-bg-surface-alt);transition:box-shadow .12s}`,
	`.${C.back}:hover::before{box-shadow:0 0 0 2px var(--rr-bg-paper),0 0 0 4px var(--rr-border-hover)}`,
	`.${C.back}:focus{outline:none}`,
	`[data-rr-kbd] .${C.back}:focus{outline:2px solid var(--rr-border-focus);outline-offset:2px}`,
	`.${C.back}[disabled]{visibility:hidden}`,
	`.${C.dots}{display:-webkit-inline-box;display:-webkit-inline-flex;display:inline-flex}`,
	`.${C.dots}>i{display:block;width:6px;height:6px;border-radius:50%;background:var(--rr-border);transition:background-color .2s ease-out}`,
	`.${C.dots}>i+i{margin-left:6px}`,
	`.${C.dots}>i.is-on{background:var(--rr-text-primary)}`,
	// The face
	// The mascot: its place in the card is 32px tall; it stands on that, the rest of it over the card's top edge
	`.${C.av}{position:relative;-webkit-flex:none;flex:none;width:${MASCOT_PX}px;height:32px;margin:0 auto 4px;pointer-events:none}`,
	`.${C.face}{position:absolute;left:0;bottom:0;display:block;width:${MASCOT_PX}px;height:${MASCOT_PX}px;color:var(--rr-text-primary)}`,
	`.${C.av}.is-handed .${C.face}{visibility:hidden}`,
	`.${C.av}.is-no .${C.face}{-webkit-animation:rr-dk-fu-no-soft 420ms cubic-bezier(.36,.07,.19,.97) both;animation:rr-dk-fu-no-soft 420ms cubic-bezier(.36,.07,.19,.97) both}`,
	// The words
	`.${C.view}{position:relative;-webkit-flex:0 1 auto;flex:0 1 auto;min-height:0;margin:0 -8px;overflow-x:hidden;overflow-y:auto;overscroll-behavior:contain}`,
	`.${C.body}{display:flow-root;padding:0 10px 4px}`,
	`.${C.box} h2{margin:0;font-size:24px;font-weight:800;line-height:1.2;letter-spacing:-.4px;color:var(--rr-text-primary)}`,
	`.${C.body} p{max-width:340px;margin:8px auto 0;font-size:13px;font-weight:400;line-height:1.5;color:var(--rr-text-secondary)}`,
	`.${C.quote}{max-width:340px;margin:12px auto 0;padding:12px 16px;border-radius:4px 16px 16px 16px;background:var(--rr-bg-surface-alt);text-align:left;font-size:13px;line-height:1.5;color:var(--rr-text-primary)}`,
	// The name field
	`.${C.field}{display:grid;grid-row-gap:6px;row-gap:6px;max-width:340px;margin:20px auto 0;text-align:left}`,
	`.${C.field}>span{font-size:13px;font-weight:600;line-height:1;color:var(--rr-text-primary)}`,
	`.${C.field} input{width:100%;height:44px;margin:0;padding:0 12px;border:1px solid var(--rr-border-hover);border-radius:10px;background:transparent;color:var(--rr-text-primary);font-family:inherit;font-size:16px;font-weight:400;line-height:1.35;outline:none;transition:border-color 120ms ease-out,box-shadow 120ms ease-out}`,
	`.${C.field} input:focus{border-color:var(--rr-text-primary);box-shadow:0 0 0 3px var(--rr-border)}`,
	// No name: the ink, a line heavier (never red)
	`.${C.field} input[aria-invalid='true'],.${C.field} input[aria-invalid='true']:focus{border-color:var(--rr-text-primary);box-shadow:0 0 0 1px var(--rr-text-primary)}`,
	`.${C.field}.is-shaking input{-webkit-animation:rr-dk-fu-no 420ms cubic-bezier(.36,.07,.19,.97) both;animation:rr-dk-fu-no 420ms cubic-bezier(.36,.07,.19,.97) both}`,
	`.${C.field}.is-shaking-soft input{-webkit-animation:rr-dk-fu-no-soft 420ms cubic-bezier(.36,.07,.19,.97) both;animation:rr-dk-fu-no-soft 420ms cubic-bezier(.36,.07,.19,.97) both}`,
	'@keyframes rr-dk-fu-no{0%,100%{-webkit-transform:translateX(0);transform:translateX(0)}15%{-webkit-transform:translateX(-6px);transform:translateX(-6px)}30%{-webkit-transform:translateX(5px);transform:translateX(5px)}45%{-webkit-transform:translateX(-3px);transform:translateX(-3px)}60%{-webkit-transform:translateX(2px);transform:translateX(2px)}75%{-webkit-transform:translateX(-1px);transform:translateX(-1px)}}',
	'@keyframes rr-dk-fu-no-soft{0%,100%{-webkit-transform:translateX(0);transform:translateX(0)}15%{-webkit-transform:translateX(-3px);transform:translateX(-3px)}30%{-webkit-transform:translateX(2.5px);transform:translateX(2.5px)}45%{-webkit-transform:translateX(-1.5px);transform:translateX(-1.5px)}60%{-webkit-transform:translateX(1px);transform:translateX(1px)}75%{-webkit-transform:translateX(-.5px);transform:translateX(-.5px)}}',
	// The line under the field: the note, or what to do; both share one place so nothing jumps
	`.${C.body} p.${C.note}{display:grid;max-width:340px;margin:6px auto 0;font-size:12px;line-height:1.45;text-align:left;overflow-wrap:anywhere}`,
	`.${C.note}>.is-calm.is-swapping{opacity:0}`,
	`.${C.note}>span{grid-area:1/1;transition:opacity 160ms ease-out,-webkit-transform 160ms ease-out;transition:opacity 160ms ease-out,transform 160ms ease-out}`,
	`.${C.note}>.is-err{opacity:0;visibility:hidden;-webkit-transform:translateY(-2px);transform:translateY(-2px);color:var(--rr-text-primary);font-weight:600;transition:opacity 160ms ease-out,-webkit-transform 160ms ease-out,visibility 0s linear 160ms;transition:opacity 160ms ease-out,transform 160ms ease-out,visibility 0s linear 160ms}`,
	`.${C.note}.is-error>.is-calm{opacity:0;transition-duration:90ms}`,
	`.${C.note}.is-error>.is-err{opacity:1;visibility:visible;-webkit-transform:none;transform:none;transition:opacity 160ms ease-out 60ms,-webkit-transform 160ms ease-out 60ms,visibility 0s;transition:opacity 160ms ease-out 60ms,transform 160ms ease-out 60ms,visibility 0s}`,
	// The foot: the main button never moves; the quiet one's slot opens under it
	`.${C.foot}{-webkit-flex:none;flex:none;display:-webkit-box;display:-webkit-flex;display:flex;-webkit-box-orient:vertical;-webkit-flex-direction:column;flex-direction:column;-webkit-box-align:center;-webkit-align-items:center;align-items:center;margin-top:24px}`,
	`.${C.btn}{display:-webkit-inline-box;display:-webkit-inline-flex;display:inline-flex;-webkit-box-align:center;-webkit-align-items:center;align-items:center;-webkit-box-pack:center;-webkit-justify-content:center;justify-content:center;height:36px;margin:0;padding:0 16px;border:1px solid transparent;border-radius:8px;font-family:inherit;font-size:13px;font-weight:600;line-height:1;white-space:nowrap;cursor:pointer;outline:none;transition:background-color .15s ease,color .15s ease,opacity .2s ease-out,-webkit-transform .2s ease-out;transition:background-color .15s ease,color .15s ease,opacity .2s ease-out,transform .2s ease-out}`,
	`[data-rr-kbd] .${C.btn}:focus{outline:2px solid var(--rr-border-focus);outline-offset:2px}`,
	`.${C.btn}.${C.main}{height:40px;min-width:184px;padding:0 24px;background:var(--rr-text-primary);color:var(--rr-bg-paper)}`,
	`.${C.btn}.${C.main}:hover{opacity:.88}`,
	`.${C.btn}.${C.quiet}{background:transparent;color:var(--rr-text-secondary)}`,
	`.${C.btn}.${C.quiet}:hover{background:var(--rr-bg-surface-alt);color:var(--rr-text-primary)}`,
	// Until there is a name, Continue rests a little softer; the first letter brings it up with one small lift
	`.${C.box}.is-unnamed .${C.main}{opacity:.62}`,
	`.${C.box}.is-unnamed .${C.main}:hover{opacity:.74}`,
	`.${C.btn}.is-waking{-webkit-animation:rr-dk-fu-wake 260ms ${EASE};animation:rr-dk-fu-wake 260ms ${EASE}}`,
	'@keyframes rr-dk-fu-wake{0%{-webkit-transform:scale(1);transform:scale(1)}45%{-webkit-transform:scale(1.035);transform:scale(1.035)}100%{-webkit-transform:scale(1);transform:scale(1)}}',
	`.${C.alt}{display:-webkit-box;display:-webkit-flex;display:flex;-webkit-box-align:end;-webkit-align-items:flex-end;align-items:flex-end;height:44px}`,
	`.${C.live}{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}`,
	// The question's own words and cards
	`.${C.ask} .${C.h2}{margin-top:8px}`,
	`.${C.lead}{margin:0;font-size:12px;font-weight:400;line-height:1.45;color:var(--rr-text-secondary)}`,
	`.${C.roles}{display:grid;grid-template-columns:1fr 1fr;grid-gap:12px;gap:12px;margin-top:20px;text-align:left}`,
	`.${C.role}{position:relative;display:block;min-width:0;margin:0;padding:0;border:0;border-radius:16px;overflow:hidden;background:var(--rr-bg-panel);color:var(--rr-text-primary);font:inherit;text-align:left;cursor:pointer;outline:2px solid transparent;outline-offset:1px;transition:outline-color .16s ease,outline-offset .2s ease-out}`,
	`.${C.role}::after{content:'';position:absolute;top:0;right:0;bottom:0;left:0;z-index:2;border:1px solid var(--rr-border);border-radius:inherit;pointer-events:none}`,
	`.${C.role}.${C.lit}{outline-color:var(--rr-text-primary);outline-offset:-2px;transition:outline-color .18s ease,outline-offset .38s cubic-bezier(.34,1.45,.5,1)}`,
	// The soft colour field: only on the lit card, with a faint cyan touch at the top right
	`.${C.soft}{position:absolute;top:0;right:0;bottom:0;left:0;z-index:0;overflow:hidden;border-radius:inherit;pointer-events:none;opacity:0;transition:opacity .3s ease;background:radial-gradient(70% 90% at 74% 0%,var(--f-light) 0%,transparent 70%),radial-gradient(60% 80% at 8% 0%,var(--f-shade) 0%,transparent 72%),radial-gradient(90% 70% at 100% 100%,var(--f-deep) 0%,transparent 70%)}`,
	`.${C.soft}::before{content:'';position:absolute;top:-22%;right:-12%;width:42%;height:70%;background:radial-gradient(closest-side,var(--f-glow) 0%,transparent 100%);opacity:0;-webkit-transform:translate(6%,-6%) scale(.8);transform:translate(6%,-6%) scale(.8);-webkit-transform-origin:100% 0;transform-origin:100% 0;transition:opacity .5s ease,transform .9s ${EASE}}`,
	`.${C.soft}::after{content:'';position:absolute;top:0;right:0;bottom:0;left:0;background-image:${GRAIN};background-size:160px 160px;opacity:var(--f-grain);mix-blend-mode:var(--f-blend)}`,
	`.${C.lit}>.${C.soft}{opacity:1}`,
	`.${C.lit}>.${C.soft}::before{opacity:1;-webkit-transform:none;transform:none}`,
	`.${C.soft}.is-warm{--f-light:rgba(255,249,236,.95);--f-shade:rgba(196,168,128,.22);--f-deep:rgba(150,118,84,.16);--f-glow:rgba(0,163,217,.07);--f-grain:.32;--f-blend:multiply}`,
	`.${C.soft}.is-cool{--f-light:rgba(246,249,250,.95);--f-shade:rgba(128,146,158,.15);--f-deep:rgba(70,84,98,.1);--f-glow:rgba(0,163,217,.08);--f-grain:.32;--f-blend:multiply}`,
	`[data-rr-mode='dark'] .${C.soft}.is-warm{--f-light:rgba(255,228,190,.1);--f-shade:rgba(120,90,60,.16);--f-deep:rgba(0,0,0,.34);--f-glow:rgba(0,163,217,.09);--f-grain:.22;--f-blend:soft-light}`,
	`[data-rr-mode='dark'] .${C.soft}.is-cool{--f-light:rgba(200,222,236,.1);--f-shade:rgba(70,92,110,.18);--f-deep:rgba(0,0,0,.36);--f-glow:rgba(0,163,217,.1);--f-grain:.22;--f-blend:soft-light}`,
	`.${C.words}{position:relative;z-index:1;display:block;padding:20px}`,
	`.${C.title}{display:block;font-size:18px;font-weight:700;line-height:1.3;letter-spacing:-.3px}`,
	`.${C.who}{display:block;margin-top:6px;font-size:13px;font-weight:400;line-height:1.5}`,
	`.${C.also}{display:block;margin-top:2px;font-size:12px;font-weight:400;line-height:1.45;color:var(--rr-text-secondary)}`,
	// A phone: every step is a sheet from the bottom, the buttons full width, the cards stacked
	'@keyframes rr-dk-ask-sheet{from{-webkit-transform:translateY(100%);transform:translateY(100%)}}',
	'@media (max-width:600px){' + `.${C.box},.${C.box}.${C.ask},.${C.box}.${C.win}{left:0;right:0;top:auto;bottom:0;width:auto;max-width:none;max-height:calc(100% - 48px);margin-top:0;padding:10px 20px calc(20px + env(safe-area-inset-bottom,0px));border-radius:24px 24px 0 0;-webkit-transform:none;transform:none;-webkit-animation:rr-dk-ask-sheet .32s ${EASE};animation:rr-dk-ask-sheet .32s ${EASE}}` + `.${C.box}.${C.win}{max-height:calc(100% - 96px);padding-top:0;border-width:1px 0 0}` + `.${C.box}.is-closing{-webkit-transform:scale(.6);transform:scale(.6)}` + `.${C.top},.${C.ask} .${C.top}{margin:0 -10px}` + `.${C.win} .${C.top}{margin:0}` + `.${C.body} p,.${C.field},.${C.quote},.${C.body} p.${C.note}{max-width:none}` + `.${C.foot}{-webkit-box-align:stretch;-webkit-align-items:stretch;align-items:stretch;margin-top:20px}` + `.${C.btn}{height:44px}` + `.${C.btn}.${C.main}{width:100%;height:48px}` + `.${C.alt}{height:52px}` + `.${C.alt} .${C.btn}{width:100%}` + `.${C.roles}{grid-template-columns:1fr}` + `.${C.words}{padding:16px}` + '}',
	// A short window (a phone on its side, a laptop at 200%): the mascot steps aside and the card takes the height; its words scroll
	`@media (max-height:520px){.${C.box}.${C.win}{margin-top:0;max-height:calc(100% - 24px);padding-top:20px}.${C.box}.${C.win}.has-top{padding-top:44px}.${C.av}{display:none}.${C.foot}{margin-top:16px}}`,
	`@media (prefers-reduced-motion:reduce){.${C.box}.is-closing{-webkit-transform:translate(-50%,-50%);transform:translate(-50%,-50%);transition:opacity .15s linear}.${C.av}.is-no .${C.face},.${C.note}>.is-calm{-webkit-animation:none;animation:none}.${C.dim},.${C.box},.${C.box}.${C.ask}{-webkit-animation:rr-dk-ask-fade .15s linear;animation:rr-dk-ask-fade .15s linear}.${C.role},.${C.role}.${C.lit},.${C.soft},.${C.soft}::before,.${C.note}>span{transition:none}.${C.field}.is-shaking input,.${C.field}.is-shaking-soft input,.${C.btn}.is-waking{-webkit-animation:none;animation:none}}`,
	`@media (prefers-reduced-motion:reduce) and (max-width:600px){.${C.box}.is-closing{-webkit-transform:none;transform:none}}`,
].join('');

/** Inject the window's stylesheet once per document. */
function injectAskStyles(): void {
	if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

/** True when the person asked for less motion (read at each motion). */
function stillness(): boolean {
	return typeof window !== 'undefined' && !!window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/** Plays a keyframe list on an element when the browser can, and calls `done` when it ends. */
function play(el: Element, frames: Keyframe[], options: KeyframeAnimationOptions, done?: () => void): void {
	if (typeof (el as HTMLElement).animate !== 'function') {
		done?.();
		return;
	}
	const anim = (el as HTMLElement).animate(frames, options);
	if (done) anim.onfinish = done;
}

/** Restart a one-shot animation class. */
function replay(el: Element | null, cls: string): void {
	if (!el) return;
	el.classList.remove(cls);
	void (el as HTMLElement).offsetWidth;
	el.classList.add(cls);
}

/** What a step change needs from the step before it. */
interface Leaving {
	/** -1 back, 1 forward. */
	dir: number;
	/** The box as it was. */
	rect: DOMRect;
	/** True when the box's layout changes (the window into the question or back). */
	morph: boolean;
	/** The old box (a morph) or the old words (a swap), copied before they went. */
	copy: HTMLElement | null;
	/** The old face, when it changes. */
	face: HTMLElement | null;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The first-use window.
 *
 * @param props - {@link IFirstUseDialogProps}.
 * @returns The window, in a portal on the page's body.
 */
export function FirstUseDialog({ steps, givenName = '', setup, onStep, onName, onAnswer, onSetupDone, onLeave, onClosed }: IFirstUseDialogProps): React.ReactElement {
	injectAskStyles();
	const wrapRef = useRef<HTMLDivElement>(null);
	const boxRef = useRef<HTMLDivElement>(null);
	const viewRef = useRef<HTMLDivElement>(null);
	const avRef = useRef<HTMLDivElement>(null);
	const fieldRef = useRef<HTMLLabelElement>(null);
	const inputRef = useRef<HTMLInputElement>(null);
	const mainRef = useRef<HTMLButtonElement>(null);
	const altRef = useRef<HTMLDivElement>(null);
	const cardRefs = useRef<(HTMLButtonElement | null)[]>([]);
	const leaving = useRef<Leaving | null>(null);
	const timers = useRef<number[]>([]);
	const later = (fn: () => void, ms: number): void => {
		timers.current.push(window.setTimeout(fn, ms));
	};

	const [at, setAt] = useState(0);
	const step = steps[at] ?? steps[steps.length - 1];
	const given = givenName.trim();
	const [name, setName] = useState(given);
	/** Continue was pressed with no name: the field and the line under it say so until a name goes in. */
	const [invalid, setInvalid] = useState(false);
	/** Why a key was just refused, said for a moment under the field. */
	const [why, setWhy] = useState<NameRefusal | null>(null);
	/** Bumped for each "no", so the face shakes its head. */
	const [refused, setRefused] = useState(0);
	const [live, setLive] = useState('');
	const [closing, setClosing] = useState(false);
	/** The mascot has been handed to the Desktop: the window's own is hidden where it stood. */
	const [handed, setHanded] = useState(false);
	/** The mascot's mood, where its eyes go, and the name the line under the field answers with ('' for the calm line). */
	const [mood, setMood] = useState<GuideMood>('idle');
	const [lookAt, setLookAt] = useState<{ x: number; y: number } | null>(null);
	const [met, setMet] = useState('');
	const [swapping, setSwapping] = useState(false);
	const meetTimer = useRef<number | undefined>(undefined);
	const gladTimer = useRef<number | undefined>(undefined);
	const swapTimer = useRef<number | undefined>(undefined);
	/** True once the box has travelled into another layout: its opening pop must not play again. */
	const [glided, setGlided] = useState(false);
	const ready = nameReady(name, given);
	const wasReady = useRef(ready);

	// The role question: the card under a real pointer, and the card with focus; either lights it
	const [hover, setHover] = useState<number | null>(null);
	const [focused, setFocused] = useState<number | null>(null);
	/** The card that takes Tab: the one last focused, else the first. */
	const [tabbable, setTabbable] = useState(0);
	const askOpened = useRef(Date.now());
	const moved = useRef(false);
	const answered = useRef(false);

	const onStepRef = useRef(onStep);
	onStepRef.current = onStep;
	useEffect(() => {
		onStepRef.current?.(step);
	}, [step]);

	useEffect(
		() => () => {
			timers.current.forEach((t) => window.clearTimeout(t));
			window.clearTimeout(meetTimer.current);
			window.clearTimeout(gladTimer.current);
			window.clearTimeout(swapTimer.current);
		},
		[]
	);

	// --- Moving between steps -------------------------------------------------
	const go = (to: number): void => {
		if (to < 0 || to >= steps.length || to === at || closing) return;
		const box = boxRef.current;
		if (box) {
			const morph = (steps[to] === 'role') !== (step === 'role');
			let copy: HTMLElement | null = null;
			const face: HTMLElement | null = null;
			if (morph) {
				copy = box.cloneNode(true) as HTMLElement;
				// The old words keep their width, so the travelling box crops them instead of re-wrapping
				Array.prototype.forEach.call(box.children, (child: HTMLElement, i: number) => {
					const c = copy?.children[i] as HTMLElement | undefined;
					if (c && child.offsetWidth) c.style.width = `${child.offsetWidth}px`;
				});
			} else {
				const body = viewRef.current?.firstElementChild;
				copy = body ? (body.cloneNode(true) as HTMLElement) : null;
			}
			copy?.querySelectorAll('[id]').forEach((el) => el.removeAttribute('id'));
			leaving.current = { dir: to > at ? 1 : -1, rect: box.getBoundingClientRect(), morph, copy, face };
			if (morph) setGlided(true);
		}
		setAt(to);
	};

	// After a step change: the box glides from its old size, the old words fade and slide away, the new come in
	useLayoutEffect(() => {
		const was = leaving.current;
		leaving.current = null;
		const box = boxRef.current;
		const wrap = wrapRef.current;
		if (!was || !box || !wrap) return;
		const still = stillness();
		const now = box.getBoundingClientRect();
		const words = Array.prototype.slice.call(box.children) as HTMLElement[];
		if (was.morph && was.copy) {
			// The old box travels to the new one's place and size while its words fade; the new box waits
			// see-through on top, then its words come in
			const ghost = was.copy;
			ghost.removeAttribute('role');
			ghost.setAttribute('aria-hidden', 'true');
			ghost.className = `${ghost.className} is-ghost`;
			const s = ghost.style;
			s.right = 'auto';
			s.bottom = 'auto';
			s.left = `${was.rect.left}px`;
			s.top = `${was.rect.top}px`;
			s.width = `${was.rect.width}px`;
			s.height = `${was.rect.height}px`;
			wrap.insertBefore(ghost, box);
			box.classList.add('is-morph-in');
			Array.prototype.forEach.call(ghost.children, (c: HTMLElement) => play(c, [{ opacity: 1 }, { opacity: 0 }], { duration: 80, easing: 'linear', fill: 'forwards' }));
			if (still) play(ghost, [{ opacity: 1 }, { opacity: 0 }], { duration: 150, easing: 'linear', fill: 'forwards' });
			else
				play(
					ghost,
					[
						{ left: `${was.rect.left}px`, top: `${was.rect.top}px`, width: `${was.rect.width}px`, height: `${was.rect.height}px` },
						{ left: `${now.left}px`, top: `${now.top}px`, width: `${now.width}px`, height: `${now.height}px` },
					],
					{ duration: GLIDE_MS, easing: EASE, fill: 'forwards' }
				);
			words.forEach((c) => play(c, [{ opacity: 0 }, { opacity: 1 }], { duration: 200, delay: 120, easing: 'cubic-bezier(0,0,.2,1)', fill: 'backwards' }));
			later(
				() => {
					if (ghost.parentNode) ghost.parentNode.removeChild(ghost);
					box.classList.remove('is-morph-in');
				},
				still ? 160 : GLIDE_MS + 20
			);
			return;
		}
		// A swap inside the window: the height glides, the words cross-fade with an 8px slide the way the person is going
		if (!still && Math.abs(now.height - was.rect.height) > 0.5) {
			play(box, [{ height: `${was.rect.height}px` }, { height: `${now.height}px` }], { duration: GLIDE_MS, easing: EASE });
		}
		const view = viewRef.current;
		const body = view?.firstElementChild as HTMLElement | null;
		if (view && was.copy) {
			const old = was.copy;
			old.setAttribute('aria-hidden', 'true');
			const s = old.style;
			s.position = 'absolute';
			s.top = '0';
			s.left = '0';
			s.right = '0';
			s.pointerEvents = 'none';
			view.appendChild(old);
			play(
				old,
				[
					{ opacity: 1, transform: 'none' },
					{ opacity: 0, transform: still ? 'none' : `translateX(${-8 * was.dir}px)` },
				],
				{ duration: 120, easing: 'cubic-bezier(.4,0,1,1)', fill: 'forwards' },
				() => {
					if (old.parentNode) old.parentNode.removeChild(old);
				}
			);
		}
		if (body) {
			play(body, [{ opacity: 0 }, { opacity: 1 }], { duration: still ? 120 : 200, delay: still ? 0 : 120, easing: 'cubic-bezier(0,0,.2,1)', fill: 'backwards' });
			if (!still) play(body, [{ transform: `translateX(${8 * was.dir}px)` }, { transform: 'none' }], { duration: 240, delay: 80, easing: EASE, fill: 'backwards' });
		}
		// The face cross-fades where it is
		const av = avRef.current;
		if (av && was.face) {
			const old = was.face;
			old.setAttribute('aria-hidden', 'true');
			av.appendChild(old);
			play(old, [{ opacity: 1 }, { opacity: 0 }], { duration: 120, easing: 'cubic-bezier(.4,0,1,1)', fill: 'forwards' }, () => {
				if (old.parentNode) old.parentNode.removeChild(old);
			});
			const face = av.firstElementChild;
			if (face && face !== old) play(face, [{ opacity: 0 }, { opacity: 1 }], { duration: still ? 120 : 200, delay: still ? 0 : 120, easing: 'cubic-bezier(0,0,.2,1)', fill: 'backwards' });
		}
		if (altRef.current) play(altRef.current, [{ opacity: 0 }, { opacity: 1 }], { duration: 200, delay: 120, easing: 'cubic-bezier(0,0,.2,1)', fill: 'backwards' });
	}, [at]);

	// Focus, as each step comes up: the name field (selected, ready to type over), else the main button, else the box
	useEffect(() => {
		const f = step === 'name' ? inputRef.current : step === 'setup' ? mainRef.current : boxRef.current;
		if (!f) return;
		try {
			f.focus({ preventScroll: true });
		} catch {
			f.focus();
		}
		if (f === inputRef.current) inputRef.current.select();
		const title = step === 'name' ? 'What should we call you?' : step === 'setup' ? setupTitle() : 'Where do you want to start?';
		setLive(`${steps.length > 1 ? `Step ${at + 1} of ${steps.length}. ` : ''}${title}${/[.?!]$/.test(title) ? '' : '.'}`);
		// eslint-disable-next-line react-hooks/exhaustive-deps -- once per step
	}, [at]);

	// --- The name step -------------------------------------------------------------
	/** A key or paste the field would not take: the face's "no", a soft shake, and the reason for a moment. */
	const nudge = (reason: NameRefusal): void => {
		setRefused((n) => n + 1);
		replay(avRef.current, 'is-no');
		replay(fieldRef.current, 'is-shaking-soft');
		later(() => fieldRef.current?.classList.remove('is-shaking-soft'), 460);
		if (invalid) return;
		setWhy(reason);
		setLive(NAME_WHY[reason]);
		timers.current.push(window.setTimeout(() => setWhy(null), WHY_MS));
	};

	/** Continue with no name: nothing moves on; the field shakes and says what to do. */
	const refuse = (): void => {
		setWhy(null);
		setInvalid(true);
		setRefused((n) => n + 1);
		replay(avRef.current, 'is-no');
		replay(fieldRef.current, 'is-shaking');
		later(() => fieldRef.current?.classList.remove('is-shaking'), 460);
		inputRef.current?.focus();
		// Said again on every try, so a screen reader hears it even when the words have not changed
		setLive('');
		later(() => setLive(NAME_NEEDED), 30);
	};

	const typed = (e: React.ChangeEvent<HTMLInputElement>): void => {
		const f = e.target;
		const clean = cleanName(f.value, given);
		if (clean.value !== f.value) {
			// Keep the caret where it was, less what was taken out before it
			const caret = Math.max(0, (f.selectionStart ?? 0) - (f.value.length - clean.value.length));
			f.value = clean.value;
			try {
				f.setSelectionRange(caret, caret);
			} catch {
				/* not focused */
			}
			if (clean.why) nudge(clean.why);
		}
		setName(clean.value);
		if (nameReady(clean.value, given)) setInvalid(false);
		react(f, clean.value);
	};

	/**
	 * The mascot follows the typing: it watches the end of what is typed, and a moment after the last key it is
	 * glad and the line under the field answers with the name. An empty field brings the calm line back.
	 *
	 * @param f - The field.
	 * @param value - What it holds.
	 */
	const react = (f: HTMLInputElement, value: string): void => {
		window.clearTimeout(meetTimer.current);
		window.clearTimeout(gladTimer.current);
		const said = value.trim();
		if (!said) {
			setMood('idle');
			setLookAt(null);
			say('');
			return;
		}
		const r = f.getBoundingClientRect();
		setMood('watching');
		setLookAt({ x: r.left + 12 + Math.min(r.width - 24, value.length * 9), y: r.top + r.height / 2 });
		meetTimer.current = window.setTimeout(() => {
			setMood('glad');
			setLookAt(null);
			say(said);
			gladTimer.current = window.setTimeout(() => setMood('idle'), GLAD_MS);
		}, MEET_MS);
	};

	/**
	 * Changes the calm line under the field with a short fade (none under reduced motion).
	 *
	 * @param who - The name to answer with, or '' for the calm line.
	 */
	const say = (who: string): void => {
		// a swap still on its way would bring back the line this call replaces
		window.clearTimeout(swapTimer.current);
		setSwapping(false);
		if (who === met) return;
		if (who) setLive(`Good to meet you, ${who}.`);
		if (stillness()) {
			setMet(who);
			return;
		}
		setSwapping(true);
		swapTimer.current = window.setTimeout(() => {
			setMet(who);
			setSwapping(false);
		}, 150);
	};

	// Continue comes up to full with one small lift when the first letter goes in
	useEffect(() => {
		if (ready && !wasReady.current && !stillness()) replay(mainRef.current, 'is-waking');
		wasReady.current = ready;
	}, [ready]);

	/**
	 * Closes the window, then runs `then`.
	 *
	 * @param then - What follows once it has gone.
	 * @param handOff - More is coming (the starter apps, the tour): the Desktop is told where the mascot is, and takes it from there.
	 */
	const close = (then: () => void, handOff = false): void => {
		if (closing) return;
		if (handOff) {
			const face = avRef.current?.firstElementChild;
			const from = face && face.getClientRects().length > 0 ? face.getBoundingClientRect() : null;
			onLeave?.(from);
			if (from) setHanded(true);
		}
		window.clearTimeout(meetTimer.current);
		window.clearTimeout(gladTimer.current);
		setClosing(true);
		later(then, stillness() ? 170 : LEAVE_MS);
	};

	const next = (): void => {
		if (step === 'name') {
			if (!ready) {
				refuse();
				return;
			}
			onName?.(name.trim() || given);
			if (at + 1 < steps.length) go(at + 1);
			else close(() => onClosed?.(), true);
			return;
		}
		if (step === 'setup') {
			const tour = (setup?.count ?? 0) > 0;
			close(() => onSetupDone?.(tour), tour);
		}
	};

	const alt = (): void => {
		if (step !== 'setup') return;
		const tour = (setup?.count ?? 0) === 0;
		close(() => onSetupDone?.(tour), tour);
	};

	// While open: the top overlay layer, focus kept inside; Escape goes back a step, and does nothing on the first
	const escapeRef = useRef(() => {});
	// A setup step that opens the window closes it onto the Desktop; the name and the question are required
	escapeRef.current = () => {
		if (step === 'setup') close(() => onSetupDone?.(false));
	};
	const atRef = useRef(at);
	atRef.current = at;
	const goRef = useRef(go);
	goRef.current = go;
	// The control focused when the dialog opened, where focus goes back on close: read in a layout effect, which
	// runs before the first step's focus effect moves focus inside
	const returnTo = useRef<Element | null>(null);
	useLayoutEffect(() => {
		returnTo.current = document.activeElement;
	}, []);
	useEffect(() => {
		const layer = acquireOverlayLayer(true);
		const before = returnTo.current;
		const onKey = (e: KeyboardEvent): void => {
			if (!isTopOverlayLayer(layer)) return;
			if (e.key === 'Escape') {
				e.preventDefault();
				e.stopPropagation();
				if (atRef.current > 0) goRef.current(atRef.current - 1);
				else escapeRef.current();
			} else if (e.key === 'Tab' && boxRef.current) {
				const box = boxRef.current;
				// The box itself holds focus as the role step comes up; Shift+Tab from it goes to its last control that takes Tab
				if (e.shiftKey && document.activeElement === box) {
					e.preventDefault();
					const tabbables = Array.from(box.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter((el) => el.tabIndex >= 0);
					(tabbables[tabbables.length - 1] ?? box).focus();
				} else trapFocus(e, box);
			}
		};
		document.addEventListener('keydown', onKey);
		return () => {
			document.removeEventListener('keydown', onKey);
			releaseOverlayLayer(layer);
			if (before instanceof HTMLElement && document.body.contains(before)) before.focus();
		};
	}, []);

	// --- The role question -----------------------------------------------------------
	useEffect(() => {
		if (step !== 'role') return;
		askOpened.current = Date.now();
		moved.current = false;
		setHover(null);
	}, [step]);

	const pick = (i: number): void => {
		if (answered.current) return;
		answered.current = true;
		onAnswer?.(ROLES[i].mode);
	};

	const move = (from: number, by: number): void => {
		const to = (from + by + ROLES.length) % ROLES.length;
		setTabbable(to);
		cardRefs.current[to]?.focus();
	};

	/** Only a real mouse or pen that has moved lights a card, and not in the first moment. */
	const hoverFrom = (e: React.PointerEvent, i: number): void => {
		if (e.pointerType === 'touch' || !moved.current || Date.now() - askOpened.current < HOVER_GRACE_MS) return;
		setHover(i);
	};

	// --- Words -------------------------------------------------------------------------
	function setupTitle(): string {
		const first = given.split(' ')[0] ?? '';
		if (!setup || setup.count === 0) return first ? `Welcome, ${first}` : 'Welcome';
		return `${setup.workspace || 'Your workspace'} is ready for you`;
	}
	const setupLine = (): string => {
		if (!setup || setup.count === 0) return 'Nothing has been added for you yet. Apps your team adds will appear on your Desktop.';
		const n = setup.count;
		return `${setup.from || 'Your team'} added ${(COUNT[n] ?? String(n)).toLowerCase()} app${n === 1 ? '' : 's'} to your Desktop.`;
	};
	const hasApps = (setup?.count ?? 0) > 0;
	const mainLabel = step === 'name' ? 'Continue' : hasApps ? 'Show me around' : 'Go to my Desktop';
	const altLabel = step === 'setup' ? (hasApps ? 'Go to my Desktop' : 'Show me around') : null;

	// The window's own row: Back and the dots, only when there is more than one step (a lone name step has neither, and no row)
	const winTop = steps.length > 1 && (
		<div className={C.top}>
			<button type="button" className={C.back} aria-label="Back" title="Back" disabled={at === 0} onClick={() => go(at - 1)}>
				<ArrowLeft size={18} aria-hidden="true" />
			</button>
			<span className={C.dots} aria-hidden="true">
				{steps.map((s, i) => (
					<i key={s} className={i === at ? 'is-on' : undefined} />
				))}
			</span>
		</div>
	);
	const topRow = (
		<div className={C.top}>
			{at > 0 || step !== 'role' ? (
				<button type="button" className={C.back} aria-label="Back" title="Back" disabled={at === 0} onClick={() => go(at - 1)}>
					<ArrowLeft size={18} aria-hidden="true" />
				</button>
			) : (
				<span />
			)}
			<span className={C.dots} aria-hidden="true" style={steps.length > 1 ? undefined : { visibility: 'hidden' }}>
				{steps.map((s, i) => (
					<i key={s} className={i === at ? 'is-on' : undefined} />
				))}
			</span>
			<span aria-hidden="true" />
		</div>
	);

	const lit = focused ?? hover;
	let box: React.ReactElement;
	if (step === 'role') {
		box = (
			<div ref={boxRef} className={glided ? `${C.box} ${C.ask} is-still` : `${C.box} ${C.ask}`} role="dialog" aria-modal="true" aria-labelledby="rr-dk-ask-h2" aria-describedby="rr-dk-ask-lead" tabIndex={-1}>
				<h2 id="rr-dk-ask-h2" className={C.h2}>
					Where do you want to start?
				</h2>
				<p id="rr-dk-ask-lead" className={C.lead}>
					Pick one. You can switch any time.
				</p>
				<div
					className={C.roles}
					role="radiogroup"
					aria-labelledby="rr-dk-ask-h2"
					onPointerMove={(e) => {
						if (e.pointerType !== 'touch' && (e.movementX || e.movementY)) moved.current = true;
					}}
					onPointerLeave={() => setHover(null)}
				>
					{ROLES.map((r, i) => (
						<button
							key={r.mode}
							ref={(el) => {
								cardRefs.current[i] = el;
							}}
							type="button"
							role="radio"
							aria-checked={false}
							aria-labelledby={`rr-dk-ask-${r.mode}-t`}
							aria-describedby={`rr-dk-ask-${r.mode}-w`}
							tabIndex={i === tabbable ? 0 : -1}
							className={lit === i ? `${C.role} ${C.lit}` : C.role}
							onPointerMove={(e) => hoverFrom(e, i)}
							onFocus={() => {
								setFocused(i);
								setTabbable(i);
							}}
							onBlur={() => setFocused(null)}
							onClick={() => pick(i)}
							onKeyDown={(e) => {
								if (e.key === 'ArrowRight' || e.key === 'ArrowDown') {
									e.preventDefault();
									move(i, 1);
								} else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') {
									e.preventDefault();
									move(i, -1);
								}
							}}
						>
							<span className={`${C.soft} is-${r.tone}`} aria-hidden="true" />
							<span className={C.words}>
								<span className={C.title} id={`rr-dk-ask-${r.mode}-t`}>
									{r.title}
								</span>
								<span className={C.who} id={`rr-dk-ask-${r.mode}-w`}>
									{r.who}
									<span className={C.also}>{r.also}</span>
								</span>
							</span>
						</button>
					))}
				</div>
				{topRow}
			</div>
		);
	} else {
		const errorShown = invalid || why !== null;
		box = (
			<div
				ref={boxRef}
				className={`${C.box} ${C.win}${glided ? ' is-still' : ''}${closing ? ' is-closing' : ''}${winTop ? ' has-top' : ''}${step === 'name' && !ready ? ' is-unnamed' : ''}`}
				role="dialog"
				aria-modal="true"
				aria-labelledby="rr-dk-fu-title"
				tabIndex={-1}
				data-step={step}
			>
				<div ref={avRef} className={handed ? `${C.av} is-handed` : C.av} aria-hidden="true" data-refused={refused || undefined}>
					<span className={C.face}>
						<GuideMascot mood={step === 'name' ? mood : 'glad'} size={MASCOT_PX} colour lookAt={step === 'name' ? lookAt : null} />
					</span>
				</div>
				<div ref={viewRef} className={C.view}>
					{step === 'name' ? (
						<div key="name" className={C.body}>
							<h2 id="rr-dk-fu-title">What should we call you?</h2>
							<label ref={fieldRef} className={C.field}>
								<span>Name</span>
								<input
									ref={inputRef}
									type="text"
									defaultValue={name}
									autoComplete="name"
									spellCheck={false}
									aria-required="true"
									aria-invalid={invalid ? 'true' : undefined}
									aria-describedby={invalid ? 'rr-dk-fu-err' : 'rr-dk-fu-note'}
									onChange={typed}
									onKeyDown={(e) => {
										if (e.key === 'Enter') {
											// An Enter that ends an IME composition picks the characters (Safari sends it as keyCode 229 with isComposing false)
											if (e.nativeEvent.isComposing || e.keyCode === 229) return;
											e.preventDefault();
											next();
										}
									}}
								/>
							</label>
							<p className={errorShown ? `${C.note} is-error` : C.note}>
								<span className={swapping ? 'is-calm is-swapping' : 'is-calm'} id="rr-dk-fu-note">
									{met ? `Good to meet you, ${met}.` : 'You can change this any time.'}
								</span>
								<span className="is-err" id="rr-dk-fu-err">
									{why ? NAME_WHY[why] : NAME_NEEDED}
								</span>
							</p>
						</div>
					) : (
						<div key="setup" className={C.body}>
							<h2 id="rr-dk-fu-title">{setupTitle()}</h2>
							<p>{setupLine()}</p>
						</div>
					)}
				</div>
				<div className={C.foot}>
					<button ref={mainRef} type="button" className={`${C.btn} ${C.main}`} onClick={next}>
						{mainLabel}
					</button>
					{altLabel && (
						<div ref={altRef} className={C.alt}>
							<button type="button" className={`${C.btn} ${C.quiet}`} onClick={alt}>
								{altLabel}
							</button>
						</div>
					)}
				</div>
				{winTop}
			</div>
		);
	}

	return createPortal(
		<div ref={wrapRef} className={closing ? `${C.wrap} is-leaving` : C.wrap}>
			<div className={steps.includes('role') ? C.dim : `${C.dim} is-deep`} data-rr-first-use-dim="" />
			{box}
			<div className={C.live} aria-live="polite">
				{live}
			</div>
		</div>,
		document.body
	);
}
