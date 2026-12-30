// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server';
import { PlanPicker, PlanRows, startInterval } from './PlanPicker';
import type { CheckoutPlan } from './types';

test('loading the checkout module adds no payment script to the page', async () => {
	const page = globalThis as { window?: unknown; document?: unknown };
	const added: unknown[] = [];
	const element = () => ({ style: {}, addEventListener() {}, setAttribute() {} });
	page.window = page;
	page.document = { defaultView: page, createElement: element, querySelectorAll: () => [], head: { appendChild: (node: unknown) => added.push(node) }, addEventListener() {} };
	try {
		await import('./CheckoutModal');
		await new Promise((resolve) => setImmediate(resolve));
		assert.equal(added.length, 0);
	} finally {
		delete page.window;
		delete page.document;
	}
});

const plan = (interval: CheckoutPlan['interval'], description: string[]): CheckoutPlan => ({
	id: `pro-${interval}`,
	appId: 'app',
	stripePriceId: `price_pro_${interval}`,
	nickname: 'Pro',
	amountCents: 1000,
	currency: 'usd',
	interval,
	metadata: { description },
	isActive: true,
	createdAt: null,
});

const plans = [plan('month', ['Monthly line']), plan('year', ['Monthly line', 'Annual bonus line'])];

/** Inner markup of each div that is both aria-hidden and the hidden twin list (checkoutStyles: visibility:hidden), whatever its attribute order. */
function hiddenLists(html: string): string[] {
	const lists: string[] = [];
	for (const open of html.matchAll(/<div\b(?=[^>]*\baria-hidden="true")(?=[^>]*\bclass="[^"]*\bis-twin\b)[^>]*>/g)) {
		const start = open.index + open[0].length;
		// Walk div tags from the opening one to its matching close.
		const tags = /<(\/?)div\b/g;
		tags.lastIndex = start;
		let depth = 1;
		let tag: RegExpExecArray | null = null;
		while (depth > 0) {
			tag = tags.exec(html);
			if (!tag) {
				break;
			}
			if (tag[1]) {
				depth--;
			} else {
				depth++;
			}
		}
		lists.push(html.slice(start, tag?.index));
	}
	return lists;
}

test('uniform height lays out the other interval list in the card, hidden', () => {
	const html = renderToStaticMarkup(<PlanPicker plans={plans} uniformCardHeight />);
	const hidden = hiddenLists(html);
	assert.equal(hidden.length, 1);
	assert.match(hidden[0], /Annual bonus line/);
});

test('uniform height reserves the other recurring interval, not a one-time price of the same tier', () => {
	const withOneTime = [plan('one_time', ['One-time line']), ...plans];
	const html = renderToStaticMarkup(<PlanPicker plans={withOneTime} uniformCardHeight />);
	// Only the monthly card has a twin, the annual one; the one-time card reserves nothing extra.
	const hidden = hiddenLists(html);
	assert.equal(hidden.length, 1);
	assert.match(hidden[0], /Annual bonus line/);
});

test('without uniform height a card holds only its own list', () => {
	const html = renderToStaticMarkup(<PlanPicker plans={plans} />);
	assert.match(html, /Monthly line/);
	assert.doesNotMatch(html, /Annual bonus line/);
});

test('a custom feature font size keeps long feature words wrapping', () => {
	const html = renderToStaticMarkup(<PlanPicker plans={plans} featureFontSize={13} />);
	assert.match(html, /font-size:\s*13px/);
	assert.doesNotMatch(html, /white-space:\s*nowrap/);
	// The wrapping rule (overflow-wrap:anywhere) is on this class in checkoutStyles
	assert.match(html, /<span class="rr-co-feat-text">Monthly line<\/span>/);
});

test('a token pack shows its price per token, with no check marks and no repeat of its name', () => {
	const pack = { ...plan('one_time', []), nickname: '3,700 tokens', metadata: { kind: 'topup', description: ['3,700 tokens', '$0.027/token'] } };
	const html = renderToStaticMarkup(<PlanPicker plans={[pack]} />);
	assert.match(html, /\$0\.027\/token/);
	assert.doesNotMatch(html, /rr-co-feat-check/);
	assert.equal(html.match(/3,700 tokens/g)?.length, 1);
	assert.match(renderToStaticMarkup(<PlanPicker plans={plans} />), /rr-co-feat-check/);
});

test('a picker opens on the wanted period when it is sold, else on the one that is', () => {
	assert.equal(startInterval(plans, 'year'), 'year');
	assert.equal(startInterval([plans[0]], 'year'), 'month');
	assert.equal(startInterval([], 'year'), 'year');
});

test('yearly rows in flight show the monthly rate, the yearly charge and the offer, and cannot be changed', () => {
	const pro = (interval: 'month' | 'year', amountCents: number): CheckoutPlan => ({ ...plan(interval, []), amountCents, metadata: { credits: { recurring: { tokens: 15000 } } } });
	const rows = [pro('month', 25000), pro('year', 275000)];
	const html = renderToStaticMarkup(<PlanRows plans={rows} selectedPlan={rows[1]} onSelectPlan={() => {}} defaultInterval="year" busy />).replace(/<!-- -->/g, '');
	for (const said of ['$230 / month', '$2,750 billed yearly', '15,000 tokens a month', '12 months for the price of 11']) assert.ok(html.includes(said), said);
	assert.match(html, /<fieldset[^>]*disabled/);
});
