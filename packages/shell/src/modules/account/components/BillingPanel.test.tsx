// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the Billing page's token purchase entry points: only
 * an org admin is offered "Add more capacity" (on the balance card and the
 * owed-token banner), as the checkout it may open is an admin's; a price read that failed is said so with a retry, instead of
 * hiding the entry points as if no packs were sold; and a read that answered
 * with no pack on sale still hides them. A plan the server could not read is
 * not drawn as the Free plan, and the empty subscriptions card offers its
 * plan choice to an admin only. Run via `./builder shell:test`.
 *
 * The runner has no DOM: the panel is drawn by the shallow render (its
 * children are not drawn; their props are what the panel gave them) and
 * the tree walked. The stylesheets the panel's imports pull in (DataGrid's
 * Tabulator theme) load as nothing here, as a bundler would load them as
 * CSS, so the panel and its cards are imported once that is set.
 */

import assert from 'node:assert/strict';
import Module from 'node:module';
import test, { before } from 'node:test';
import React from 'react';
import { Banner } from '../../../components/banner/Banner';
import { Button } from '../../../components/button/Button';
import { EmptyState } from '../../../components/empty-state/EmptyState';
import { findAll, shallow } from '../../../util/testShallow';
import type { CheckoutPlan } from '../../checkout/types';
import type { CreditBalance } from '../../billing/types';
import { PLAN_UNREAD, PLATFORM_APP_ID } from '../../billing/platform';
import type { BillingPanelProps } from './BillingPanel';

// A stylesheet a component imports is the bundler's to load: under node it is nothing
(Module as unknown as { _extensions: Record<string, (module: unknown) => void> })._extensions['.css'] = () => undefined;

/** The panel's module, the balance card it offers the purchase through, and the plan card. */
let panel: typeof import('./BillingPanel');
let CreditsPanel: unknown;
let PlanCard: unknown;

before(async () => {
	panel = await import('./BillingPanel');
	CreditsPanel = (await import('../../billing/components/CreditsPanel')).CreditsPanel;
	PlanCard = (await import('./BillingCards')).PlanCard;
});

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

/** A token pack on sale. */
const PACK: CheckoutPlan = { id: 'p1', appId: 'rocketride.platform', stripePriceId: 'price_pack', nickname: '3,700 tokens', amountCents: 500, currency: 'usd', interval: 'one_time', metadata: { kind: 'topup' }, isActive: true, createdAt: null };

/** A plan (not a pack). */
const PLAN: CheckoutPlan = { ...PACK, id: 'p2', stripePriceId: 'price_plan', nickname: 'Pro', interval: 'month', metadata: { kind: 'plan' } };

/** A balance 1,200 tokens past zero: the owed-token banner shows. */
const OWING: CreditBalance = { balances: { tokens: -1200 }, granted: {}, consumed: {}, labels: {} } as unknown as CreditBalance;

/**
 * Draws the panel.
 *
 * @param props - Props over a connected org with a pack on sale and a purchase handler.
 * @returns The panel's tree.
 */
function draw(props: Partial<BillingPanelProps>): React.ReactElement {
	const base: BillingPanelProps = {
		isConnected: true,
		subscriptions: [],
		loading: false,
		error: null,
		creditBalance: OWING,
		onCancelSubscription: async () => {},
		onOpenPortal: () => {},
		isOrgAdmin: true,
		allPlans: [PLAN, PACK],
		onPurchaseTopup: async () => ({ status: 'succeeded' }),
	};
	return shallow(panel.BillingPanel as unknown as (p: BillingPanelProps) => React.ReactElement, { ...base, ...props }).render();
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
 * Where the tree offers "Add more capacity": the balance card, the owed-token
 * banner, each named when it does.
 *
 * @param tree - The panel's tree.
 * @returns The places that offer it.
 */
function capacityOffers(tree: React.ReactElement): string[] {
	const offers: string[] = [];
	const credits = findAll(tree, (element) => element.type === CreditsPanel)[0];
	if ((credits?.props as AnyProps | undefined)?.onAddCapacity) offers.push('balance');
	const owedButton = findAll(tree, (element) => element.type === Button && texts((element.props as AnyProps).children).join('') === 'Add more capacity...');
	if (owedButton.length > 0) offers.push('owed');
	return offers;
}

/**
 * The elements of a tree that offer a retry (the failed-read notice).
 *
 * @param tree - The panel's tree.
 * @returns Their props.
 */
function retries(tree: React.ReactElement): AnyProps[] {
	return findAll(tree, (element) => typeof (element.props as AnyProps).onRetry === 'function').map((element) => element.props as AnyProps);
}

test('an org admin is offered Add more capacity at every entry point', () => {
	assert.deepEqual(capacityOffers(draw({})), ['balance', 'owed']);
});

test('a member is offered no token purchase anywhere', () => {
	// Before the fix the balance card and the owed-token banner offered it to a member
	assert.deepEqual(capacityOffers(draw({ isOrgAdmin: false })), []);
});

test('a failed price read is said, with a retry, and offers no purchase', () => {
	let retried = 0;
	const tree = draw({ allPlans: [], pricesError: 'Stripe is unreachable', onRetryPrices: () => retried++ });

	// Before the fix the read's failure was []: the entry points went, and nothing said why
	const found = retries(tree);
	assert.equal(found.length, 1, 'no retry for the failed price read');
	assert.equal(found[0].error, 'Stripe is unreachable');
	found[0].onRetry();
	assert.equal(retried, 1);
	assert.deepEqual(capacityOffers(tree), []);
});

test('a price read that answered with no pack on sale hides the purchase and offers no retry', () => {
	const tree = draw({ allPlans: [PLAN], pricesError: null, onRetryPrices: () => {} });

	assert.deepEqual(capacityOffers(tree), []);
	assert.deepEqual(retries(tree), []);
});

test('a member is not told of a failed price read: there is nothing for them to retry', () => {
	const tree = draw({ isOrgAdmin: false, allPlans: [], pricesError: 'Stripe is unreachable', onRetryPrices: () => {} });

	assert.deepEqual(retries(tree), []);
});

test('the failed-read notice is the shell Banner, says why, and its Retry reads again', () => {
	let retried = 0;
	const tree = panel.TokenPacksFailedNotice({ error: 'Stripe is unreachable', onRetry: () => retried++ });
	const said = texts(tree).join('');

	assert.equal(tree.type, Banner);
	assert.ok(said.includes('could not be loaded') && said.includes('Stripe is unreachable'), said);
	const retry = findAll(tree, (element) => element.type === Button)[0];
	assert.ok(retry, 'no Retry button');
	(retry.props as AnyProps).onClick();
	assert.equal(retried, 1);
});

test('the purchase rule: admin, a handler, and a read that answered with an active pack', () => {
	const state = panel.tokenPurchaseState;
	assert.equal(state({ isOrgAdmin: true, canPurchase: true, allPlans: [PACK] }), 'available');
	assert.equal(state({ isOrgAdmin: false, canPurchase: true, allPlans: [PACK] }), 'none');
	assert.equal(state({ isOrgAdmin: true, canPurchase: false, allPlans: [PACK] }), 'none');
	assert.equal(state({ isOrgAdmin: true, canPurchase: true, allPlans: [{ ...PACK, isActive: false }] }), 'none');
	assert.equal(state({ isOrgAdmin: true, canPurchase: true, allPlans: [], pricesError: 'down' }), 'failed');
});

test('a plan the server could not read draws no plan card: the balance card shows, as the Desktop shows no plan box', () => {
	const tree = draw({ platformPlan: { appId: PLATFORM_APP_ID, status: PLAN_UNREAD, plan: null } });

	// Before the fix the unread plan reached the plan card, which called it the Free plan and offered the checkout
	assert.equal(findAll(tree, (element) => element.type === PlanCard).length, 0, 'an unread plan drew the plan card');
	assert.equal(findAll(tree, (element) => element.type === CreditsPanel).length, 1, 'no balance card for an unread plan');
});

test('the empty subscriptions card offers Choose a plan to an admin only', () => {
	const unread = { appId: PLATFORM_APP_ID, status: PLAN_UNREAD, plan: null };
	const action = (isOrgAdmin: boolean): unknown => (findAll(draw({ isOrgAdmin, platformPlan: unread, onSubscribe: () => {} }), (element) => element.type === EmptyState)[0]?.props as AnyProps | undefined)?.action;

	// Before the fix a member with an unread plan was offered the checkout the plan card withholds from them
	assert.equal(action(false), undefined, 'a member was offered Choose a plan');
	assert.ok(action(true), 'an admin lost Choose a plan');
});

test('a plan that was read draws the plan card', () => {
	const tree = draw({ platformPlan: { appId: PLATFORM_APP_ID, status: '', plan: null } });

	assert.equal(findAll(tree, (element) => element.type === PlanCard).length, 1);
	assert.equal(findAll(tree, (element) => element.type === CreditsPanel).length, 0);
});
