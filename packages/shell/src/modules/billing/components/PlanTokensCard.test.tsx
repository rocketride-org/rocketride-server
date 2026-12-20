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
 * node:test suite for the desktop's plan and tokens card: it draws nothing
 * where the server sells no plans; an admin of an org on the Free plan is
 * told what a paid plan is for; only an org admin is given actions (one big
 * button and quiet links), and a member gets nothing to press; a held plan shows its name, with a word when it is a trial or
 * past due; the tokens left show as a ring; the box can be minimised to that
 * ring; and the buttons emit the shell's own events. Run via
 * `./builder shell:test`.
 *
 * The runner has no DOM. The card is drawn by the shallow render, which
 * reads a context's current value, so the signed-in user is set on the
 * identity context; the view the card returns is then drawn as a function
 * and its tree walked.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import React from 'react';
import { Button } from '../../../components/button/Button';
import { StatusBadge } from '../../../components/status-badge/StatusBadge';
import { ConnectionManager } from '../../../connection/connection';
import { ShellIdentityContext } from '../../../hooks/useAuthUser';
import { findAll, shallow } from '../../../util/testShallow';
import { PLATFORM_APP_ID, PLATFORM_APP_NAME } from '../platform';
import type { PlatformPlan } from '../platform';
import { BILLING_SECTION_ID, NO_PLAN, NO_PLAN_SENTENCE, PlanTokensCard, PlanTokensCardView } from './PlanTokensCard';
import { PlanRing } from './PlanRing';
import type { PlanTokensCardViewProps } from './PlanTokensCard';

/** The identity context's value slot, which the shallow render's useContext reads. */
const identity = ShellIdentityContext as unknown as { _currentValue: unknown };

afterEach(() => {
	identity._currentValue = null;
	mock.restoreAll();
});

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

const NONE: PlatformPlan = { appId: PLATFORM_APP_ID, status: '', plan: null };
const PRO: PlatformPlan = { appId: PLATFORM_APP_ID, status: 'active', plan: 'Pro' };

/**
 * A sign-in reply as the card reads it.
 *
 * @param plan - Its platformPlan, or undefined for a server that sells no plans.
 * @param admin - Whether the user is an admin of the org.
 * @param tokens - The org's token balance.
 * @returns The reply.
 */
function user(plan: PlatformPlan | undefined, admin: boolean, tokens = 12500): unknown {
	return {
		userId: 'u1',
		organization: { id: 'o1', name: 'Acme', permissions: admin ? ['org.admin'] : ['task.control'] },
		credits: { balances: { tokens }, granted: {}, consumed: {}, labels: {} },
		...(plan ? { platformPlan: plan } : {}),
	};
}

/**
 * Draws the card for a signed-in user.
 *
 * @param value - The identity context's value.
 * @returns What the card returned: the view's element, or null.
 */
function card(value: unknown): React.ReactElement | null {
	identity._currentValue = value;
	return shallow(PlanTokensCard as unknown as (props: object) => React.ReactElement, {}).render() as React.ReactElement | null;
}

/**
 * Draws the view the card returned.
 *
 * @param element - The card's element.
 * @returns The view's tree.
 */
function view(element: React.ReactElement | null): React.ReactElement {
	assert.ok(element, 'the card draws');
	// The card returns the view and, while it is open, the token purchase dialog beside it
	const first = React.Children.toArray((element.props as { children?: React.ReactNode }).children)[0] as React.ReactElement;
	assert.equal(first.type, PlanTokensCardView);
	return PlanTokensCardView(first.props as PlanTokensCardViewProps);
}

/**
 * Every piece of text in a tree, in order.
 *
 * @param node - The tree.
 * @returns The strings.
 */
function texts(node: React.ReactNode): string[] {
	const found: string[] = [];
	React.Children.forEach(node, (child) => {
		if (typeof child === 'string' || typeof child === 'number') found.push(String(child));
		else if (React.isValidElement(child)) found.push(...texts((child.props as AnyProps).children));
	});
	return found;
}

/**
 * Whether an element is something to press: the shell's Button or a plain button.
 *
 * @param element - The element.
 * @returns True for a button of either kind.
 */
function pressable(element: React.ReactElement): boolean {
	return element.type === Button || element.type === 'button';
}

/**
 * The labels of a tree's buttons and links, in order; icon-only ones are left out.
 *
 * @param tree - The tree.
 * @returns Each button's text.
 */
function buttons(tree: React.ReactElement): string[] {
	return findAll(tree, pressable)
		.map((button) => texts((button.props as AnyProps).children).join(''))
		.filter((label) => label !== '');
}

/**
 * The button of a tree with a label.
 *
 * @param tree - The tree.
 * @param label - The button's text.
 * @returns The button's props.
 */
function button(tree: React.ReactElement, label: string): AnyProps {
	const found = findAll(tree, pressable).find((each) => texts((each.props as AnyProps).children).join('') === label);
	assert.ok(found, `a "${label}" button`);
	return found.props as AnyProps;
}

/**
 * Records what the connection manager is asked to emit.
 *
 * @returns The emitted events, as they arrive.
 */
function emitted(): Array<[string, unknown]> {
	const events: Array<[string, unknown]> = [];
	mock.method(ConnectionManager.getInstance(), 'emit', (event: string, payload: unknown) => {
		events.push([event, payload]);
	});
	return events;
}

/**
 * The rings of a tree, by their props.
 *
 * @param tree - The tree.
 * @returns Each ring's props.
 */
function rings(tree: React.ReactElement): AnyProps[] {
	return findAll(tree, (element) => element.type === PlanRing).map((each) => each.props as AnyProps);
}

test('nothing is drawn with nobody signed in, or on a server that sells no plans', () => {
	assert.equal(card(null), null);
	assert.equal(card(user(undefined, true)), null);
});

/**
 * The shell Buttons of a tree drawn at the big size.
 *
 * @param tree - The tree.
 * @returns Their props.
 */
function largeButtons(tree: React.ReactElement): AnyProps[] {
	return findAll(tree, (element) => element.type === Button && (element.props as AnyProps).large === true).map((each) => each.props as AnyProps);
}

test('an admin of an org on the Free plan sees "Free plan", what a paid plan is for, the balance, a big Choose a plan and a Buy tokens link', () => {
	const tree = view(card(user(NONE, true)));
	const said = texts(tree);

	assert.ok(said.includes(NO_PLAN) && said.includes(NO_PLAN_SENTENCE), said.join(' | '));
	assert.equal(NO_PLAN, 'Free plan');
	assert.equal(rings(tree)[0].tokens, 12500);
	assert.equal(rings(tree)[0].size, 80);
	assert.deepEqual(buttons(tree), ['Choose a plan', 'Buy tokens']);
	const choose = button(tree, 'Choose a plan');
	assert.equal(choose.variant, 'primary');
	assert.equal(choose.large, true);
	assert.equal(choose.fullWidth, true);
	assert.equal(largeButtons(tree).length, 1);
});

test('a member of an org on the Free plan sees "Free plan", no sentence and nothing to press', () => {
	const tree = view(card(user(NONE, false)));
	const said = texts(tree);

	assert.deepEqual(buttons(tree), []);
	assert.deepEqual(findAll(tree, pressable), []);
	assert.ok(said.includes(NO_PLAN) && !said.includes(NO_PLAN_SENTENCE), said.join(' | '));
});

test("an admin of an org with an active plan sees the plan's name, two quiet links and no status word", () => {
	const tree = view(card(user(PRO, true)));
	const said = texts(tree);

	assert.ok(said.includes('Pro') && !said.includes(NO_PLAN) && !said.includes(NO_PLAN_SENTENCE), said.join(' | '));
	assert.deepEqual(buttons(tree), ['Manage plan', 'Buy tokens']);
	assert.deepEqual(largeButtons(tree), []);
	assert.deepEqual(findAll(tree, (element) => element.type === StatusBadge), []);
});

test('an admin of an org with a plan and no tokens left gets a big Buy tokens and a Manage plan link', () => {
	const tree = view(card(user(PRO, true, 0)));

	assert.deepEqual(buttons(tree), ['Buy tokens', 'Manage plan']);
	assert.equal(button(tree, 'Buy tokens').large, true);
});

test('a member of an org with a plan sees the plan and the tokens, nothing to press and no sentence', () => {
	const tree = view(card(user(PRO, false, 40)));
	const said = texts(tree);

	assert.deepEqual(findAll(tree, pressable), []);
	assert.ok(said.includes('Pro') && !said.includes(NO_PLAN_SENTENCE), said.join(' | '));
	assert.equal(rings(tree)[0].tokens, 40);
});

test('a member whose org is out of tokens or past due still gets nothing to press', () => {
	for (const plan of [PRO, { ...PRO, status: 'past_due' }, NONE]) {
		const tree = view(card(user(plan, false, 0)));
		assert.deepEqual(findAll(tree, pressable), [], plan.status);
	}
});

test('a balance below 0 reaches the ring as it is (the ring shows 0) and reads as out of tokens', () => {
	const tree = view(card(user(PRO, false, -5)));
	assert.equal(rings(tree)[0].tokens, -5);
	assert.equal(rings(tree)[0].alert, 'out');
	assert.ok(texts(tree).includes('Out of tokens'));
});

test('a trial and a plan past due are held plans that carry their status word', () => {
	for (const [status, word] of [
		['trialing', 'Trial'],
		['past_due', 'Payment past due'],
	]) {
		const tree = view(card(user({ ...PRO, status }, true)));
		const badges = findAll(tree, (element) => element.type === StatusBadge);

		assert.deepEqual(badges.map((badge) => texts((badge.props as AnyProps).children).join('')), [word], status);
		assert.deepEqual(buttons(tree), ['Manage plan', 'Buy tokens'], status);
		// Past due makes Manage plan the big button; a trial has only the two links
		assert.equal(button(tree, 'Manage plan').large, status === 'past_due' ? true : undefined, status);
		assert.ok(texts(tree).includes('Pro'), status);
	}
});

test('a plan that ended is the Free plan', () => {
	const tree = view(card(user({ ...PRO, status: 'canceled' }, true)));

	assert.ok(texts(tree).includes(NO_PLAN));
	assert.deepEqual(buttons(tree), ['Choose a plan', 'Buy tokens']);
});

test('Choose a plan starts the checkout of the platform app', () => {
	const events = emitted();

	button(view(card(user(NONE, true))), 'Choose a plan').onClick();

	assert.deepEqual(events, [['shell:subscribe', { app: { id: PLATFORM_APP_ID, name: PLATFORM_APP_NAME } }]]);
});

test('Manage plan opens Settings on Billing; Buy tokens does not', () => {
	const events = emitted();
	const tree = view(card(user(PRO, true)));

	button(tree, 'Manage plan').onClick();
	// Buy tokens opens the token purchase dialog; with no connection here it does nothing
	button(tree, 'Buy tokens').onClick();

	assert.deepEqual(events, [['shell:openOverlay', { id: 'settings', section: BILLING_SECTION_ID }]]);
});

test("Buy tokens is the view's own action, not the Billing page", () => {
	const calls: string[] = [];
	const tree = PlanTokensCardView({ plan: PRO, tokens: 1, isAdmin: true, onChoosePlan: () => calls.push('plan'), onOpenBilling: () => calls.push('billing'), onBuyTokens: () => calls.push('tokens') });

	button(tree, 'Buy tokens').onClick();
	button(tree, 'Manage plan').onClick();

	assert.deepEqual(calls, ['tokens', 'billing']);
});

/** The view's props for a case, with no-op actions. */
function props(over: Partial<PlanTokensCardViewProps>): PlanTokensCardViewProps {
	return { plan: NONE, tokens: 880, isAdmin: true, onChoosePlan: () => {}, onOpenBilling: () => {}, onBuyTokens: () => {}, ...over };
}

const FREE_ALLOWANCE = { tokens: 1000, periodStart: null, periodDays: 30 };

test('on the Free plan the ring measures against the allowance the server sends, and says so', () => {
	const tree = PlanTokensCardView(props({ plan: { ...NONE, allowance: FREE_ALLOWANCE } }));

	assert.equal(rings(tree)[0].allowance, 1000);
	assert.equal(rings(tree)[0].alert, null);
	assert.ok(texts(tree).includes('left of 1,000 every 30 days'), texts(tree).join(' | '));
});

test('with no allowance the ring has nothing to measure against and the caption says tokens left', () => {
	const tree = PlanTokensCardView(props({ plan: PRO }));

	assert.equal(rings(tree)[0].allowance, null);
	assert.ok(texts(tree).includes('tokens left'));
});

test('a member of an org that is out of tokens sees the alert in words and nothing to press', () => {
	const tree = PlanTokensCardView(props({ plan: PRO, tokens: 0, isAdmin: false }));

	assert.ok(texts(tree).includes('Out of tokens'));
	assert.deepEqual(findAll(tree, pressable), []);
});

test('past due is said by the badge, not by a second alert line', () => {
	const tree = PlanTokensCardView(props({ plan: { ...PRO, status: 'past_due' } }));

	assert.equal(rings(tree)[0].alert, 'due');
	assert.equal(texts(tree).filter((each) => each === 'Payment past due').length, 1);
	assert.equal(button(tree, 'Manage plan').large, true);
});

test('minimised, the box is only its ring, which says the plan and opens the box', () => {
	const calls: boolean[] = [];
	const tree = PlanTokensCardView(props({ plan: { ...NONE, allowance: FREE_ALLOWANCE }, minimised: true, minimisable: true, onMinimise: (next) => calls.push(next) }));

	assert.equal(tree.type, 'button');
	const ring = tree.props as AnyProps;
	assert.equal(ring['data-rr-plan-ring'], '');
	assert.equal(ring['aria-expanded'], false);
	assert.equal(ring['aria-label'], 'Free plan, 880 tokens left of 1,000. Show plan');
	assert.equal(ring.title, 'Free plan, 880 tokens left of 1,000.');
	assert.equal(rings(tree)[0].size, 44);
	assert.deepEqual(findAll(tree, (element) => element.type === Button), []);
	ring.onClick();
	assert.deepEqual(calls, [false]);
});

test('the minus button minimises the box; a box that cannot be minimised has none', () => {
	const calls: boolean[] = [];
	const tree = PlanTokensCardView(props({ minimisable: true, onMinimise: (next) => calls.push(next) }));
	const minus = findAll(tree, (element) => element.type === 'button' && (element.props as AnyProps)['aria-label'] === 'Minimise plan');

	assert.equal(minus.length, 1);
	assert.equal((minus[0].props as AnyProps)['aria-expanded'], true);
	(minus[0].props as AnyProps).onClick();
	assert.deepEqual(calls, [true]);
	assert.equal((tree.props as AnyProps)['data-rr-plan-box'], '');

	const fixed = PlanTokensCardView(props({}));
	assert.deepEqual(findAll(fixed, (element) => (element.props as AnyProps)['aria-label'] === 'Minimise plan'), []);
});

test('the card stays open where it cannot be minimised, at any window width', () => {
	identity._currentValue = user(NONE, true);
	const element = shallow(PlanTokensCard as unknown as (props: object) => React.ReactElement, { windowWidth: 390 }).render() as React.ReactElement;
	const first = React.Children.toArray((element.props as { children?: React.ReactNode }).children)[0] as React.ReactElement;

	assert.equal((first.props as AnyProps).minimised, false);
	assert.equal((first.props as AnyProps).minimisable, false);
});

test('a minimisable card starts minimised on a narrow window and open on a wide one', () => {
	identity._currentValue = user(NONE, true);
	for (const [windowWidth, minimised] of [
		[390, true],
		[1440, false],
	] as const) {
		const element = shallow(PlanTokensCard as unknown as (props: object) => React.ReactElement, { minimisable: true, windowWidth }).render() as React.ReactElement;
		const first = React.Children.toArray((element.props as { children?: React.ReactNode }).children)[0] as React.ReactElement;
		assert.equal((first.props as AnyProps).minimised, minimised, String(windowWidth));
	}
});
