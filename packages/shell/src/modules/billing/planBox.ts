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
 * The Desktop's plan box, as rules: which alert the box shows, which actions
 * it offers and to whom, and the sizes other Desktop parts lay out around.
 * Pure functions and constants only, so they are tested without a DOM.
 */

import { formatCount } from '../account/components/billingReads';
import { holdsPlatformPlan, PLATFORM_APP_NAME } from './platform';
import type { PlanAllowance, PlatformPlan } from './platform';

// =============================================================================
// ALERTS AND ACTIONS
// =============================================================================

/** An action the plan box offers an admin. */
export type PlanAction = 'choose' | 'manage' | 'tokens';

/** What is wrong with the plan, when something is: payment past due, out of tokens, or running low. */
export type PlanAlert = 'due' | 'out' | 'low' | null;

/** What the plan box calls the plan of an org that holds none. */
export const NO_PLAN = 'Free plan';

/** The words on each action's button or link. */
export const PLAN_ACTION_LABEL: Record<PlanAction, string> = { choose: 'Choose a plan', manage: 'Manage plan', tokens: 'Buy tokens' };

/** "Low" as a share of the allowance. null until the threshold is agreed: only "out" (0 or less) counts. */
export const LOW_SHARE: number | null = null;

/**
 * What is wrong with the plan, if anything.
 *
 * @param held - Whether the org holds a plan.
 * @param status - The plan's subscription status.
 * @param tokens - The org's token balance; below 0 when it owes tokens.
 * @param allowance - The tokens the plan gives each period, or null when unknown.
 * @returns The alert, or null.
 */
export function planAlert(held: boolean, status: string, tokens: number, allowance: number | null): PlanAlert {
	if (held && status === 'past_due') return 'due';
	if (tokens <= 0) return 'out';
	if (LOW_SHARE !== null && allowance && tokens < allowance * LOW_SHARE) return 'low';
	return null;
}

/**
 * The actions the plan box offers: at most one big button, and quiet links.
 * Only an admin of the org gets any; a member gets nothing to press.
 *
 * @param held - Whether the org holds a plan.
 * @param alert - The plan's alert.
 * @param isAdmin - Whether the signed-in user is an admin of the org.
 * @returns The big button's action (or null) and the links, in order.
 */
export function planActions(held: boolean, alert: PlanAlert, isAdmin: boolean): { big: PlanAction | null; links: PlanAction[] } {
	if (!isAdmin) return { big: null, links: [] };
	if (!held) return { big: 'choose', links: ['tokens'] };
	if (alert === 'due') return { big: 'manage', links: ['tokens'] };
	if (alert === 'out' || alert === 'low') return { big: 'tokens', links: ['manage'] };
	return { big: null, links: ['manage', 'tokens'] };
}

// =============================================================================
// SIZES
// =============================================================================

/** The open plan box's width, in px. */
export const PLAN_CARD_WIDTH = 288;

/** The ring's size in the open box, in px. */
export const PLAN_RING_OPEN = 80;

/** The ring's size when the box is minimised to it, in px. */
export const PLAN_RING_MINIMISED = 44;

/** The space between the apps and the open plan box, in px. */
export const PLAN_GAP = 24;

/** Below this window width (px) the plan box starts minimised when no choice is saved. */
export const MINIMISED_BELOW = 1280;

/** From this window width (px) the plan box hangs at the window's right edge, under the host's account button. */
export const RAIL_MIN_WIDTH = 761;

/** The least space the Desktop's content keeps from the window's left edge when it moves aside for the open card, in px. */
export const RAIL_LEFT_EDGE = 32;

/** The space the Desktop's header keeps from the minimised ring, in px. */
const RING_GAP = 12;

/** The space between the host's header and the plan box hung under it, in px. */
export const PLAN_RAIL_TOP_GAP = 12;

/**
 * Whether the plan box hangs at the window's right edge: the host says where, and the window is wide enough.
 *
 * @param anchor - Where the host's account button is, when the host passes it.
 * @param windowWidth - The window's width in px.
 * @returns True to hang the box at the right edge.
 */
export function railOn(anchor: { right: number; top: number } | undefined, windowWidth: number): boolean {
	return !!anchor && windowWidth >= RAIL_MIN_WIDTH;
}

/**
 * How the Desktop's content keeps clear of the hung, open card: it first
 * moves left, as far as the window's left edge allows, and only then gives
 * up width at its right. Minimised, the ring needs no room.
 *
 * @param view - The content's left and right edges, in px from the window's left, where they would be without this room.
 * @param windowWidth - The window's width without its scrollbar, in px.
 * @param rightInset - The card's distance from the window's right edge, in px.
 * @param open - Whether the box is open.
 * @returns How far the content moves left (`shift`) and the padding it takes on its right (`pad`), in px.
 */
export function railRoom(view: { left: number; right: number }, windowWidth: number, rightInset: number, open: boolean): { shift: number; pad: number } {
	if (!open) return { shift: 0, pad: 0 };
	const need = Math.max(0, Math.round(view.right - (windowWidth - (PLAN_CARD_WIDTH + rightInset + PLAN_GAP))));
	const shift = Math.min(need, Math.max(0, Math.round(view.left - RAIL_LEFT_EDGE)));
	return { shift, pad: need - shift };
}

/**
 * How far the header keeps clear of the minimised ring under the host's
 * account button, where the window leaves less than the ring and a gap at
 * the content's right.
 *
 * @param viewRight - The content's right edge, in px from the window's left.
 * @param windowWidth - The window's width without its scrollbar, in px.
 * @param rightInset - The ring's distance from the window's right edge, in px.
 * @returns The padding the header takes on its right, in px.
 */
export function ringRoom(viewRight: number, windowWidth: number, rightInset: number): number {
	return Math.max(0, Math.round(viewRight - (windowWidth - (PLAN_RING_MINIMISED + rightInset + RING_GAP))));
}

/**
 * Whether the plan box is minimised: the saved choice, else the window's default.
 *
 * @param pref - The saved choice, or undefined when none is saved.
 * @param windowWidth - The window's width in px.
 * @returns True when the box shows only its ring; with no saved choice, true under {@link MINIMISED_BELOW}.
 */
export function isMinimised(pref: boolean | undefined, windowWidth: number): boolean {
	return pref ?? windowWidth < MINIMISED_BELOW;
}

// =============================================================================
// THE RING AND ITS WORDS
// =============================================================================

/**
 * How much of the ring's arc is drawn: the tokens left as a share of the allowance.
 *
 * @param tokens - The org's token balance; below 0 when it owes tokens.
 * @param allowance - The tokens the plan gives each period, or null when the server sends none.
 * @returns 0 to 100, to one decimal; a full arc when there is no allowance to measure against.
 */
export function ringPercent(tokens: number, allowance: number | null): number {
	if (tokens <= 0) return 0;
	if (!allowance) return 100;
	return Math.min(100, Math.round((tokens / allowance) * 1000) / 10);
}

/**
 * The plan's name as the box shows it.
 *
 * @param plan - The sign-in reply's platformPlan.
 * @returns The held plan's name with " plan" after it ("Team plan"), else "Free plan".
 */
export function planName(plan: PlatformPlan): string {
	if (!holdsPlatformPlan(plan)) return NO_PLAN;
	const name = (plan.plan ?? PLATFORM_APP_NAME).trim();
	return /\bplan$/i.test(name) ? name : `${name} plan`;
}

/**
 * The words under the plan's name: what the ring measures against. A held
 * plan's allowance comes each month or year; the Free plan's every so many days.
 *
 * @param allowance - The plan's allowance, when the server sends one.
 * @returns The caption.
 */
export function allowanceCaption(allowance: PlanAllowance | null | undefined): string {
	if (!allowance) return 'tokens left';
	const every = allowance.interval === 'month' ? 'a month' : allowance.interval === 'year' ? 'a year' : `every ${allowance.periodDays} days`;
	return `left of ${formatCount(allowance.tokens)} ${every}`;
}

/**
 * The words for an alert.
 *
 * @param alert - The plan's alert.
 * @returns The words, or '' with no alert.
 */
export function alertWords(alert: PlanAlert): string {
	switch (alert) {
		case 'due':
			return 'Payment past due';
		case 'out':
			return 'Out of tokens';
		case 'low':
			return 'Running low';
		default:
			return '';
	}
}

/**
 * What the ring says to a screen reader.
 *
 * @param tokens - The org's token balance.
 * @param allowance - The tokens the plan gives each period, or null.
 * @param alert - The plan's alert.
 * @returns E.g. "880 of 1,000 left, running low".
 */
export function ringValueText(tokens: number, allowance: number | null, alert: PlanAlert): string {
	const left = formatCount(Math.max(0, tokens));
	const base = allowance ? `${left} of ${formatCount(allowance)} left` : `${left} tokens left`;
	return alert ? `${base}, ${alertWords(alert).toLowerCase()}` : base;
}

/**
 * The minimised ring's summary: the plan, the tokens left and the alert.
 *
 * @param name - The plan's name.
 * @param tokens - The org's token balance.
 * @param allowance - The tokens the plan gives each period, or null.
 * @param alert - The plan's alert.
 * @returns E.g. "Free plan, 880 tokens left of 1,000. Running low."
 */
export function planSummary(name: string, tokens: number, allowance: number | null, alert: PlanAlert): string {
	const left = `${name}, ${formatCount(Math.max(0, tokens))} tokens left${allowance ? ` of ${formatCount(allowance)}` : ''}.`;
	return alert ? `${left} ${alertWords(alert)}.` : left;
}
