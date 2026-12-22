// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server';
import { PlanPicker } from './PlanPicker';
import type { CheckoutPlan } from './types';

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

test('uniform height reserves the other recurring interval, not a one-time price of the same tier', () => {
	const withOneTime = [plan('one_time', ['One-time line']), ...plans];
	const html = renderToStaticMarkup(<PlanPicker plans={withOneTime} uniformCardHeight />);
	// Only the monthly card has a twin, the annual one; the one-time card reserves nothing extra.
	const hidden = hiddenLists(html);
	assert.equal(hidden.length, 1);
	assert.match(hidden[0], /Annual bonus line/);
});
