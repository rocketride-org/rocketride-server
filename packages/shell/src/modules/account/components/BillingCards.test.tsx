// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the Billing cards: the Invoices card reads the mixed
 * billing history page after page until it has its payments, and the wire's
 * zone-less datetimes are read as UTC (an invoice's month, the day the
 * tokens reset) whatever the viewer's zone. Run via `./builder shell:test`.
 *
 * The runner has no DOM: the cards are drawn by the shallow render and the
 * tree walked.
 */

import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import React from 'react';
import { shallow } from '../../../util/testShallow';
import { PLATFORM_APP_ID, type PlatformPlan } from '../../billing/platform';
import type { HistoryItem, HistoryReply, IBillingReads } from './billingReads';

/** The cards' module. */
let cards: typeof import('./BillingCards');

before(async () => {
	cards = await import('./BillingCards');
});

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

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
 * The text of every <b> in a tree, in order.
 *
 * @param node - The tree.
 * @returns The strings.
 */
function bold(node: React.ReactNode): string[] {
	const found: string[] = [];
	React.Children.forEach(node, (child) => {
		if (!React.isValidElement(child)) return;
		const props = child.props as AnyProps;
		if (child.type === 'b') found.push(texts(props.children).join(''));
		else found.push(...bold(props.children));
	});
	return found;
}

/**
 * Runs a check in a zone west of UTC, where a zone-less datetime read as local time lands hours later in UTC.
 *
 * @param check - The check.
 */
async function inLosAngeles(check: () => Promise<void> | void): Promise<void> {
	// Deleting TZ does not bring the system zone back on every platform: restore it by name
	const zone = process.env.TZ ?? Intl.DateTimeFormat().resolvedOptions().timeZone;
	process.env.TZ = 'America/Los_Angeles';
	try {
		await check();
	} finally {
		process.env.TZ = zone;
	}
}

/**
 * Billing reads whose history answers the given pages, one per call, and counts the calls.
 *
 * @param pages - The pages, in order.
 * @returns The reads and the cursors they were asked for.
 */
function historyReads(pages: HistoryReply[]): { reads: IBillingReads; asked: Array<string | undefined> } {
	const asked: Array<string | undefined> = [];
	const reads = {
		history: async (cursor?: string) => {
			asked.push(cursor);
			return pages[asked.length - 1] ?? { items: [] };
		},
	} as unknown as IBillingReads;
	return { reads, asked };
}

/** A day of usage: a history line that is not a payment. */
const USAGE: HistoryItem = { kind: 'usage', date: '2026-11-20', description: 'Usage', tokens: -10 };

/**
 * A payment line.
 *
 * @param date - Its wire datetime.
 * @returns The line.
 */
function payment(date: string): HistoryItem {
	return { kind: 'payment', date, description: 'Payment', amountCents: 14000, status: 'paid' };
}

/** Lets the card's history reads (resolved promises) run to their end. */
const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

test('the invoices card reads past a page with no payments, and stops once it has six', async () => {
	const { reads, asked } = historyReads([
		{ items: Array.from({ length: 50 }, () => USAGE), next: 'c2' },
		{ items: [USAGE, payment('2026-10-01T10:00:00'), payment('2026-09-01T10:00:00')], next: 'c3' },
		{ items: [1, 2, 3, 4, 5].map((m) => payment(`2026-0${9 - m}-01T10:00:00`)), next: 'c4' },
		{ items: [payment('2025-12-01T10:00:00')] },
	]);
	const card = shallow(cards.InvoicesCard as unknown as (p: AnyProps) => React.ReactElement, { reads, onOpenPortal: () => {} });
	card.render();
	await settle();
	const tree = card.render();

	// Before the fix only the first page was read: no payment on it, so no card
	assert.ok(tree, 'no invoices card: the payments past the first page were not read');
	assert.deepEqual(asked, [undefined, 'c2', 'c3'], 'the card did not page by the cursor, or read past six payments');
	assert.equal(bold(tree).length, 6);
});

test('the invoices card stops at the end of the history with fewer than six', async () => {
	const { reads, asked } = historyReads([
		{ items: [USAGE], next: 'c2' },
		{ items: [payment('2026-10-01T10:00:00')] },
	]);
	const card = shallow(cards.InvoicesCard as unknown as (p: AnyProps) => React.ReactElement, { reads, onOpenPortal: () => {} });
	card.render();
	await settle();
	const tree = card.render();

	assert.deepEqual(asked, [undefined, 'c2']);
	assert.equal(bold(tree).length, 1);
});

test('an invoice late on the last day of a month is that month, in a zone west of UTC', async () => {
	await inLosAngeles(async () => {
		const { reads } = historyReads([{ items: [payment('2026-11-30T23:30:00')] }]);
		const card = shallow(cards.InvoicesCard as unknown as (p: AnyProps) => React.ReactElement, { reads, onOpenPortal: () => {} });
		card.render();
		await settle();

		// Before the fix the zone-less datetime was read as local time: 07:30 UTC on 1 December
		assert.deepEqual(bold(card.render()), ['November 2026']);
	});
});

test('the tokens reset day counts from the period start read as UTC, in a zone west of UTC', async () => {
	await inLosAngeles(() => {
		const plan: PlatformPlan = { appId: PLATFORM_APP_ID, status: 'active', plan: 'Pro', allowance: { tokens: 1000, periodStart: '2026-11-30T23:30:00', periodDays: 30, interval: 'month' } };
		const said = texts(cards.TokensCard({ plan, tokens: 400, spent: 600 }) as React.ReactElement).join('');

		// Before the fix the start was read as local time (1 December, UTC), so the reset fell on 31 December
		assert.ok(said.includes('Resets on 30 December.'), said);
	});
});

test('the used figure is the usage read since the period began, not the allowance less the balance', async () => {
	const plan: PlatformPlan = { appId: PLATFORM_APP_ID, status: 'active', plan: 'Team', allowance: { tokens: 30000, periodStart: '2026-11-20T10:00:00', periodDays: 30, interval: 'month' } };
	const asked: string[][] = [];
	const reads = {
		usageDays: async (since: string, until: string) => {
			asked.push([since, until]);
			return { days: [{ day: '2026-11-21', tokens: 100, requests: 1 }, { day: '2026-11-22', tokens: 6, requests: 1 }] };
		},
	} as unknown as IBillingReads;
	const Probe = ({ given }: { given?: IBillingReads }): React.ReactElement => <i>{String(cards.useTokensUsed(plan, given, 0))}</i>;
	const card = shallow(Probe as unknown as (p: AnyProps) => React.ReactElement, { given: reads });
	card.render();
	await settle();
	assert.deepEqual(texts(card.render()), ['106']);
	assert.equal(asked[0]?.[0], '2026-11-20');
	// The reads go (the reader is no admin any more): the last answer goes with them
	assert.deepEqual(texts(card.render({ given: undefined })), ['null']);

	// A refresh that fails after a good read: not known, rather than the old count
	let fails = false;
	const flaky = { usageDays: async () => { if (fails) throw new Error('down'); return { days: [{ day: '2026-11-21', tokens: 100, requests: 1 }] }; } } as unknown as IBillingReads;
	const Again = ({ balance }: { balance?: number }): React.ReactElement => <i>{String(cards.useTokensUsed(plan, flaky, balance))}</i>;
	const later = shallow(Again as unknown as (p: AnyProps) => React.ReactElement, { balance: 1 });
	later.render();
	await settle();
	assert.deepEqual(texts(later.render()), ['100']);
	fails = true;
	later.render({ balance: 2 });
	await settle();
	assert.deepEqual(texts(later.render()), ['null']);

	/** The card's sentence and whether it draws the meter. */
	const drawn = (tokens: number, spent: number | null): { said: string; meter: boolean } => {
		const tree = cards.TokensCard({ plan, tokens, spent }) as React.ReactElement<AnyProps>;
		return { said: texts(tree).join(''), meter: React.Children.toArray(tree.props.children).some((c) => React.isValidElement(c) && (c.props as AnyProps).role === 'meter') };
	};
	// Bought and carried-over tokens keep the balance over the allowance: usage still shows
	assert.ok(drawn(36979, 106).said.includes('106 of 30,000 used this month.'));
	assert.ok(drawn(5000, 35000).said.includes(' 35,000 used this month.'));
	// Not known (a member, a failed read): no figure and no meter rather than a guess
	const unknown = drawn(36979, null);
	assert.ok(!unknown.said.includes('used') && !unknown.meter, unknown.said);
});
