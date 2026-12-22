// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import test from 'node:test';
import { addDays, burnStats, dayBars, dayLabel, daySummary, earningsGridRows, earningsStateLabel, formatCents, formatCount, hasViaApp, historyRows, isBeforeDetail, isDayOnly, isFreeLot, lotOrderLabel, lotRows, monthOfDay, msUntilNextUtcDay, oldestDetailDay, owedNotice, owedTokens, payoutRows, periodLabel, periodOfDay, shiftPeriod, usageGridRows, usageName, yesterdayUtc } from './billingReads';
import type { EarningsRow, TokenLot, UsageRow } from './billingReads';

const NOW = new Date('2026-11-19T10:00:00Z');

const lot = (over: Partial<TokenLot>): TokenLot => ({
	id: 1,
	grantedAt: '2026-10-25T08:15:55',
	source: 'topup',
	resource: 'tokens',
	units: 10000,
	remaining: 5600,
	paidCents: 980,
	expiresAt: null,
	order: 1,
	...over,
});

const usage = (over: Partial<UsageRow>): UsageRow => ({ key: 'u1', label: 'ana@beta.example', requests: 10, tokens: 100, ...over });

const earning = (over: Partial<EarningsRow>): EarningsRow => ({
	period: 202610,
	subject: 'acme.invoiceReader',
	kind: 'usage',
	isApp: false,
	requests: 52,
	units: 5200,
	valueCents: 465,
	sharePct: 30,
	earnedCents: 140,
	reversedCents: 0,
	state: 'accruing',
	payDate: '2026-11-30',
	...over,
});

// ── Formatting ───────────────────────────────────────────────────────────

test('formatCents writes dollars, and a negative amount with a leading minus', () => {
	assert.equal(formatCents(1240), '$12.40');
	assert.equal(formatCents(0), '$0.00');
	assert.equal(formatCents(-1912), '-$19.12');
	assert.equal(formatCents(123456), '$1,234.56');
});

test('formatCount groups thousands and drops fractions', () => {
	assert.equal(formatCount(612400), '612,400');
	assert.equal(formatCount(5600.4), '5,600');
});

// ── Days and periods ─────────────────────────────────────────────────────

test('yesterdayUtc is the last complete UTC day, across a month boundary too', () => {
	assert.equal(yesterdayUtc(NOW), '2026-11-18');
	assert.equal(yesterdayUtc(new Date('2026-12-01T00:30:00Z')), '2026-11-30');
});

test('msUntilNextUtcDay waits until just past the next UTC midnight', () => {
	assert.equal(msUntilNextUtcDay(new Date('2026-11-30T23:59:00Z')), 61_000);
	assert.equal(msUntilNextUtcDay(new Date('2026-11-19T00:00:00Z')), 24 * 60 * 60 * 1000 + 1000);
});

test('isDayOnly tells a bare day from an instant', () => {
	assert.equal(isDayOnly('2026-11-30'), true);
	assert.equal(isDayOnly('2026-11-30T00:00:00'), false);
	assert.equal(isDayOnly('2026-10-25T08:15:55Z'), false);
	assert.equal(isDayOnly('March 2026'), false);
});

test('addDays crosses months and years', () => {
	assert.equal(addDays('2026-12-31', 1), '2027-01-01');
	assert.equal(addDays('2026-03-01', -1), '2026-02-28');
});

test('the detail window is 180 days, and the server value wins when sent', () => {
	assert.equal(oldestDetailDay(NOW), '2026-05-23');
	assert.equal(isBeforeDetail('2026-05-22', NOW), true);
	assert.equal(isBeforeDetail('2026-05-23', NOW), false);
	assert.equal(isBeforeDetail('2026-06-01', NOW, '2026-06-10'), true);
});

test('dayLabel and periodLabel write the pane wording', () => {
	assert.equal(dayLabel('2026-11-18'), 'Nov 18, 2026');
	assert.equal(dayLabel('2026-11-30T00:00:00'), 'Nov 30, 2026');
	assert.equal(dayLabel('soon'), 'soon');
	assert.equal(periodLabel(202610), 'October 2026');
	assert.equal(periodLabel(0), 'Before these records began');
});

test('periodOfDay and shiftPeriod move by whole months across years', () => {
	assert.equal(periodOfDay('2026-11-18'), 202611);
	assert.equal(shiftPeriod(202611, -11), 202512);
	assert.equal(shiftPeriod(202612, 1), 202701);
	assert.equal(shiftPeriod(202601, -1), 202512);
});

test('monthOfDay bounds the month: first day, first day after, day count', () => {
	assert.deepEqual(monthOfDay('2026-11-18'), { since: '2026-11-01', until: '2026-12-01', days: 30 });
	assert.deepEqual(monthOfDay('2028-02-10'), { since: '2028-02-01', until: '2028-03-01', days: 29 });
});

// ── Token lots ───────────────────────────────────────────────────────────

test('a lot with no payment is free, priced "free" and paid $0', () => {
	const promo = lot({ id: 2, source: 'promo', units: 500, remaining: 0, paidCents: null, order: 3 });
	assert.equal(isFreeLot(promo), true);
	const [row] = lotRows([promo]);
	assert.equal(row.free, true);
	assert.equal(row.pricePerToken, 'free');
	assert.equal(row.paidCents, 0);
	assert.equal(row.source, 'Promo');
});

test('a paid lot shows what was paid and the price per token', () => {
	const [row] = lotRows([lot({})]);
	assert.equal(row.free, false);
	assert.equal(row.paidCents, 980);
	assert.equal(row.pricePerToken, '$0.00098');
	assert.equal(row.source, 'Top-up');
});

test('lotOrderLabel says used up, used next, or the place in line', () => {
	assert.equal(lotOrderLabel(lot({ remaining: 0, order: 4 })), 'Used up');
	assert.equal(lotOrderLabel(lot({ order: 1 })), 'Used next');
	assert.equal(lotOrderLabel(lot({ order: 2 })), '2');
});

test('lotRows lists open lots in draw order, spent lots last', () => {
	const rows = lotRows([lot({ id: 'spent', remaining: 0, order: 1 }), lot({ id: 'second', order: 2 }), lot({ id: 'next', order: 1 })]);
	assert.deepEqual(rows.map((row) => row.id), ['next', 'second', 'spent']);
});

// ── Usage ────────────────────────────────────────────────────────────────

test('usageName uses the server label, then the key, then the words for no group', () => {
	assert.equal(usageName(usage({}), 'user'), 'ana@beta.example');
	assert.equal(usageName(usage({ label: '' }), 'user'), 'u1');
	assert.equal(usageName(usage({ label: '', key: '' }), 'user'), 'Scheduled and unattended runs');
	assert.equal(usageName(usage({ label: '', key: '' }), 'team'), 'No team (organization)');
});

test('usageGridRows sorts by tokens, and names the app only when not grouped by app', () => {
	const rows = usageGridRows([usage({ key: 'a', tokens: 5 }), usage({ key: 'b', tokens: 50, appId: 'acme.invoiceDesk' })], 'user');
	assert.deepEqual(rows.map((row) => row.id), ['0:b', '0:a']);
	assert.equal(rows[0].viaApp, 'acme.invoiceDesk');
	assert.equal(hasViaApp(rows), true);
	assert.equal(hasViaApp(usageGridRows([usage({ appId: 'acme.invoiceDesk' })], 'app')), false);
});

test('a detail row names the user, team, publication and app, with the words for none', () => {
	const [row] = usageGridRows([usage({ key: 'u1|t1|acme.invoiceReader|acme.invoiceDesk', label: '', userLabel: 'ana@beta.example', teamLabel: 'Finance', subject: 'acme.invoiceReader', appId: 'acme.invoiceDesk' })], 'detail');
	assert.equal(row.name, 'ana@beta.example');
	assert.equal(row.team, 'Finance');
	assert.equal(row.publication, 'acme.invoiceReader');
	assert.equal(row.viaApp, 'acme.invoiceDesk');
	const [bare] = usageGridRows([usage({ key: '|||', label: '' })], 'detail');
	assert.deepEqual([bare.name, bare.team, bare.publication, bare.viaApp], ['Scheduled and unattended runs', 'No team (organization)', 'Your own agents', '']);
});

test('daySummary names the app a detail row ran through', () => {
	const reply = { day: '2026-11-18', total: { tokens: 612400, requests: 1930 }, rows: [usage({ userLabel: 'ana@beta.example', appId: 'acme.invoiceDesk', tokens: 550000 }), usage({ key: 'r', userLabel: 'raj@beta.example', tokens: 38000 })] };
	assert.equal(daySummary(reply, 'detail'), 'On Nov 18, 2026 your organization used 612,400 tokens in 1,930 requests. The largest: ana@beta.example, through acme.invoiceDesk, 550,000 tokens.');
});

test('a history rollup says what it totals', () => {
	const [row] = historyRows([{ kind: 'rollup', rollupKind: 'payment', period: 202603, description: '12 top-ups, 60,000 tokens', count: 12, tokens: 60000, amountCents: 6000 }]);
	assert.equal(row.type, 'Payment, monthly total');
});

test('usageGridRows keeps months apart, newest first', () => {
	const rows = usageGridRows([{ ...usage({ tokens: 900 }), period: 202609 }, { ...usage({ tokens: 100 }), period: 202610 }], 'user');
	assert.deepEqual(rows.map((row) => row.month), ['October 2026', 'September 2026']);
});

test('daySummary answers who used the tokens on the day', () => {
	const reply = { day: '2026-11-18', total: { tokens: 612400, requests: 1930 }, rows: [usage({ key: 'r', label: 'raj@beta.example', tokens: 38000 }), usage({ tokens: 550000 })] };
	assert.equal(daySummary(reply, 'user'), 'On Nov 18, 2026 your organization used 612,400 tokens in 1,930 requests. The largest: ana@beta.example, 550,000 tokens.');
	assert.equal(daySummary({ day: '2026-11-18', total: { tokens: 0, requests: 0 }, rows: [] }, 'user'), 'No usage on Nov 18, 2026.');
});

test('dayBars draws every day of the month, scaled to the largest, ignoring other months', () => {
	const bars = dayBars([{ day: '2026-11-18', tokens: 400, requests: 4 }, { day: '2026-11-02', tokens: 100, requests: 1 }, { day: '2026-12-01', tokens: 999, requests: 9 }], '2026-11-18');
	assert.equal(bars.length, 30);
	assert.equal(bars[17].percent, 100);
	assert.equal(bars[1].percent, 25);
	assert.equal(bars[0].tokens, 0);
});

test('dayBars keeps a day with usage visible beside a far larger day, and a day with none empty', () => {
	const bars = dayBars([{ day: '2026-11-18', tokens: 1000, requests: 4 }, { day: '2026-11-02', tokens: 1, requests: 1 }], '2026-11-18');
	assert.equal(bars[1].percent, 1);
	assert.equal(bars[0].percent, 0);
});

// ── Balance ──────────────────────────────────────────────────────────────

test('burnStats averages the last seven complete days and flags a low balance', () => {
	const days = [{ day: '2026-11-18', tokens: 3500, requests: 1 }, { day: '2026-11-12', tokens: 3000, requests: 1 }, { day: '2026-11-19', tokens: 9999, requests: 1 }, { day: '2026-11-11', tokens: 9999, requests: 1 }];
	const stats = burnStats(days, 5600, NOW);
	assert.ok(stats);
	assert.equal(stats.burned, 6500);
	assert.equal(Math.round(stats.dailyRate), 929);
	assert.equal(Math.floor(stats.daysRemaining ?? -1), 6);
	assert.equal(stats.low, true);
});

test('burnStats is absent with no usage, and an overspent balance has zero days left', () => {
	assert.equal(burnStats([], 5600, NOW), null);
	assert.equal(burnStats([{ day: '2026-11-18', tokens: 700, requests: 1 }], -120, NOW)?.daysRemaining, 0);
});

test('owedTokens is what was used past the balance', () => {
	assert.equal(owedTokens({ tokens: -120 }), 120);
	assert.equal(owedTokens({ tokens: 5600 }), 0);
	assert.equal(owedTokens(null), 0);
});

test('owedNotice states the whole debt, what the pack covers, and what is left or still owed', () => {
	assert.equal(owedNotice(120, 1000), 'You have used 120 tokens more than you had. This pack pays for them first; 880 tokens will be left to use.');
	assert.equal(owedNotice(120, 100), 'You have used 120 tokens more than you had. All 100 tokens of this pack pay for them, and 20 will still be owed.');
	assert.equal(owedNotice(120, 120), 'You have used 120 tokens more than you had. This pack pays for them first; none will be left to use.');
	assert.equal(owedNotice(1200, null), 'You have used 1,200 tokens more than you had. The tokens you buy pay for them first.');
});

// ── History ──────────────────────────────────────────────────────────────

test('historyRows names a rollup by its month and counts its records', () => {
	const rows = historyRows([
		{ kind: 'payment', date: '2026-10-25T08:15:55', description: '10,000 tokens', tokens: 10000, amountCents: 980, status: 'paid' },
		{ kind: 'rollup', period: 202603, description: 'Usage, March', count: 1480, tokens: -57300 },
	]);
	assert.equal(rows[0].when, '2026-10-25T08:15:55');
	assert.equal(rows[0].type, 'Payment');
	assert.equal(rows[1].when, 'March 2026');
	assert.equal(rows[1].rollup, true);
	assert.equal(rows[1].description, 'Usage, March (1,480 records)');
	assert.equal(rows[1].amountCents, null);
});

// ── Earnings ─────────────────────────────────────────────────────────────

test('earningsStateLabel says until when a month is held and when it was paid', () => {
	assert.equal(earningsStateLabel('accruing', '2026-11-30'), 'Accruing');
	assert.equal(earningsStateLabel('held', '2026-10-30'), 'Held until Oct 30, 2026');
	assert.equal(earningsStateLabel('payable', null), 'Payable');
	assert.equal(earningsStateLabel('paid', '2026-08-30'), 'Paid Aug 30, 2026');
});

test('earningsGridRows nets refunds off earned and carries no customer field', () => {
	const [row] = earningsGridRows([earning({ kind: 'subscription', earnedCents: 1912, reversedCents: 1912 })]);
	assert.equal(row.earnedCents, 0);
	assert.equal(row.kind, 'Subscription');
	assert.equal(row.month, 'October 2026');
	assert.deepEqual(Object.keys(row).filter((key) => /customer|payer|org/i.test(key)), []);
});

test('payoutRows words the status and sorts newest month first', () => {
	const rows = payoutRows([
		{ id: 1, period: 202610, subscriptionCents: 1912, usageCents: 140, carriedCents: 0, amountCents: 2052, status: 'draft', payDate: '2026-11-30' },
		{ id: 2, period: 202611, subscriptionCents: 1912, usageCents: 210, carriedCents: -1912, amountCents: 210, status: 'sent', payDate: '2026-12-30', transferId: 'tr_1' },
	]);
	assert.deepEqual(rows.map((row) => row.covers), ['November 2026', 'October 2026']);
	assert.equal(rows[1].statusLabel, 'Scheduled');
	assert.equal(rows[0].transferId, 'tr_1');
});
