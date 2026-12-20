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

// =============================================================================
// ALERTS AND ACTIONS
// =============================================================================

/** An action the plan box offers an admin. */
export type PlanAction = 'choose' | 'manage' | 'tokens';

/** What is wrong with the plan, when something is: payment past due, out of tokens, or running low. */
export type PlanAlert = 'due' | 'out' | 'low' | null;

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

/** The space between the apps and the open plan box, in px. */
export const PLAN_GAP = 24;

/** Below this window width (px) the plan box starts minimised when no choice is saved. */
export const MINIMISED_BELOW = 1280;

/**
 * Whether the plan box starts minimised when the person has made no choice.
 *
 * @param windowWidth - The window's width in px.
 * @returns True under {@link MINIMISED_BELOW}.
 */
export function startsMinimised(windowWidth: number): boolean {
	return windowWidth < MINIMISED_BELOW;
}

/**
 * Whether the plan box is minimised: the saved choice, else the window's default.
 *
 * @param pref - The saved choice, or undefined when none is saved.
 * @param windowWidth - The window's width in px.
 * @returns True when the box shows only its ring.
 */
export function isMinimised(pref: boolean | undefined, windowWidth: number): boolean {
	return pref ?? startsMinimised(windowWidth);
}
