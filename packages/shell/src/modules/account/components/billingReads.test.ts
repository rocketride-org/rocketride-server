// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import test from 'node:test';
import { addDays, burnStats, chartResource, dayBarText, dayBars, dayLabel, dayResources, daySummary, earningsGridRows, earningsStateLabel, extraResources, formatCents, formatCount, formatResourceAmount, formatResourceList, formatUnits, hasViaApp, historyRows, isBeforeDetail, isDayOnly, isFreeLot, ledgerBurnStats, lotOrderLabel, lotRows, lotsTitle, lowBalanceNotice, monthOfDay, msUntilNextUtcDay, oldestDetailDay, orderResources, owedNotice, owedResources, owedText, owedTokens, payoutRows, periodLabel, periodOfDay, resourceAmounts, resourceBurnStats, resourceField, resourceTitle, resourceUnit, shiftPeriod, usageGridRows, usageName, yesterdayUtc } from './billingReads';
import type { EarningsRow, LedgerUse, TokenLot, UsageDayTotal, UsageRow, WithResources } from './billingReads';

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

const usage = (over: Partial<UsageRow & WithResources>): UsageRow & WithResources => ({ key: 'u1', label: 'ana@beta.example', requests: 10, tokens: 100, ...over });

/** Labels as the balance reply sends them: a template, a bare name, and none for tokens. */
const LABELS = { video: '{amount} minutes of Video', audio: 'minutes of Audio' };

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

test('formatUnits counts tokens whole and minutes to two decimals', () => {
	assert.equal(formatUnits('tokens', 5600.4), '5,600');
	assert.equal(formatUnits('audio', 1.5), '1.5');
	assert.equal(formatUnits('video', 1234.567), '1,234.57');
});

// ── Resources ────────────────────────────────────────────────────────────

test('resourceUnit reads the label (a template or a bare name), then the known unit, then the key', () => {
	assert.equal(resourceUnit('video', LABELS), 'minutes of Video');
	assert.equal(resourceUnit('audio', LABELS), 'minutes of Audio');
	assert.equal(resourceUnit('tokens', LABELS), 'tokens');
	assert.equal(resourceUnit('video', null), 'minutes of video');
	assert.equal(resourceUnit('gpu_seconds', null), 'gpu_seconds');
	assert.equal(resourceTitle('video', LABELS), 'Minutes of Video');
});

test('formatResourceAmount fills a template, else writes the amount before its unit', () => {
	assert.equal(formatResourceAmount('video', 45, LABELS), '45 minutes of Video');
	assert.equal(formatResourceAmount('audio', 1.5, LABELS), '1.5 minutes of Audio');
	assert.equal(formatResourceAmount('tokens', 1200, LABELS), '1,200 tokens');
});

test('orderResources lists tokens first, then the rest by key, once each', () => {
	assert.deepEqual(orderResources(['video', 'audio', 'tokens', 'video']), ['tokens', 'audio', 'video']);
});

test('resourceAmounts reads the per-resource map when sent, else the tokens alone', () => {
	assert.deepEqual(resourceAmounts({ tokens: 100, resources: { tokens: 100, video: 3 } }), { tokens: 100, video: 3 });
	assert.deepEqual(resourceAmounts({ tokens: 100 }), { tokens: 100 });
	assert.deepEqual(resourceAmounts({ tokens: null }), {});
	assert.deepEqual(extraResources([{ tokens: 5, video: 0 }, { audio: 2 }]), ['audio']);
});

test('formatResourceList joins the amounts, tokens first, leaving out zeros', () => {
	assert.equal(formatResourceList({ video: 3, tokens: 1200, audio: 0 }, LABELS), '1,200 tokens and 3 minutes of Video');
	assert.equal(formatResourceList({ video: 3, tokens: 1200, audio: 2 }, LABELS), '1,200 tokens, 2 minutes of Audio and 3 minutes of Video');
	assert.equal(formatResourceList({ tokens: 0 }), '');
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
	assert.equal(row.pricePerUnit, 'free');
	assert.equal(row.paidCents, 0);
	assert.equal(row.source, 'Promo');
});

test('a paid lot shows what was paid and the price per token', () => {
	const [row] = lotRows([lot({})]);
	assert.equal(row.free, false);
	assert.equal(row.paidCents, 980);
	assert.equal(row.pricePerUnit, '$0.00098');
	assert.equal(row.source, 'Top-up');
	assert.equal(row.unit, 'tokens');
});

test('a lot of minutes is priced per minute and named by its unit', () => {
	const [row] = lotRows([lot({ resource: 'video', units: 120, remaining: 90, paidCents: 600 })], LABELS);
	assert.equal(row.unit, 'minutes of Video');
	assert.equal(row.pricePerUnit, '$0.05');
	assert.equal(lotRows([lot({ resource: 'audio', units: 40, paidCents: 100 })])[0].pricePerUnit, '$0.025');
});

test('lotRows lists every resource: tokens first, each in its own draw order, spent lots last', () => {
	const rows = lotRows([lot({ id: 'v1', resource: 'video', order: 1 }), lot({ id: 'spent', remaining: 0, order: 1 }), lot({ id: 't2', order: 2 }), lot({ id: 'a1', resource: 'audio', order: 1 }), lot({ id: 't1', order: 1 })]);
	assert.deepEqual(rows.map((row) => row.id), ['t1', 't2', 'a1', 'v1', 'spent']);
});

test('lotsTitle says tokens while only tokens are held', () => {
	assert.equal(lotsTitle(lotRows([lot({})])), 'Your tokens');
	assert.equal(lotsTitle(lotRows([lot({}), lot({ id: 2, resource: 'video' })])), 'Your balance by purchase and grant');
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

test('usageGridRows gives each resource its own column, never added to the tokens, zero where a row used none', () => {
	const rows = usageGridRows([usage({ key: 'a', tokens: 50, resources: { tokens: 50, video: 12.5 } }), usage({ key: 'b', tokens: 80, resources: { tokens: 80 } })], 'user');
	assert.deepEqual(rows.map((row) => [row.id, row.tokens, row[resourceField('video')]]), [
		['0:b', 80, 0],
		['0:a', 50, 12.5],
	]);
	assert.deepEqual(extraResources(rows.map((row) => row.amounts)), ['video']);
});

test('daySummary totals each resource in its own units, never adding minutes to tokens', () => {
	const reply = { day: '2026-11-18', total: { tokens: 600, requests: 30 }, rows: [usage({ tokens: 500, resources: { tokens: 500, video: 4 } }), usage({ key: 'r', label: 'raj@beta.example', tokens: 100, resources: { tokens: 100, video: 1, audio: 2.5 } })] };
	assert.equal(daySummary(reply, 'user', LABELS), 'On Nov 18, 2026 your organization used 600 tokens, 2.5 minutes of Audio and 5 minutes of Video in 30 requests. The largest: ana@beta.example, 500 tokens and 4 minutes of Video.');
	const minutesOnly = { day: '2026-11-18', total: { tokens: 0, requests: 2 }, rows: [usage({ tokens: 0, resources: { video: 7 } })] };
	assert.equal(daySummary(minutesOnly, 'user', LABELS), 'On Nov 18, 2026 your organization used 7 minutes of Video in 2 requests.');
});

test('dayBars draws one resource at a time, and the chart falls back to what the month used', () => {
	const days = [
		{ day: '2026-11-18', tokens: 400, requests: 4, resources: { tokens: 400, video: 2 } },
		{ day: '2026-11-02', tokens: 100, requests: 1, resources: { tokens: 100, video: 8 } },
	];
	const bars = dayBars(days, '2026-11-18', 'video');
	assert.equal(bars[1].percent, 100);
	assert.equal(bars[17].percent, 25);
	assert.equal(bars[17].tokens, 400);
	assert.equal(dayBarText(bars[17], LABELS), 'Nov 18, 2026: 400 tokens and 2 minutes of Video in 4 requests');
	assert.equal(dayBarText(bars[0], LABELS), 'Nov 1, 2026: no usage');
	assert.deepEqual(dayResources(days), ['tokens', 'video']);
	assert.equal(chartResource('video', ['tokens', 'video']), 'video');
	assert.equal(chartResource('audio', ['video']), 'video');
	assert.equal(chartResource(null, []), 'tokens');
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

test('resourceBurnStats measures each resource against its own balance', () => {
	const days: Array<UsageDayTotal & WithResources> = [
		{ day: '2026-11-18', tokens: 700, requests: 1, resources: { tokens: 700, video: 14 } },
		{ day: '2026-11-12', tokens: 0, requests: 1, resources: { audio: 7 } },
	];
	const burns = resourceBurnStats(days, { tokens: 5600, video: 2, audio: 100 }, NOW);
	assert.deepEqual(burns.map((burn) => [burn.resource, burn.burned, burn.daysRemaining, burn.low]), [
		['tokens', 700, 56, false],
		['audio', 7, 100, false],
		['video', 14, 1, true],
	]);
	assert.equal(burnStats(days, 2, NOW, 'video')?.dailyRate, 2);
});

test('ledgerBurnStats (Spending Velocity) rates each resource against its own balance, never a sum across resources', () => {
	const now = NOW.getTime();
	const day = 24 * 60 * 60 * 1000;
	const entries: LedgerUse[] = [
		{ type: 'usage', resource: 'tokens', amount: -700, at: now - 7 * day },
		{ type: 'usage', resource: 'video', amount: -14, at: now - 7 * day },
		{ type: 'purchase', resource: 'tokens', amount: 10000, at: now - day },
		{ type: 'usage', resource: 'tokens', amount: -9999, at: now - 8 * day },
	];
	const burns = ledgerBurnStats(entries, { tokens: 5600, video: 2 }, now);
	// Summed (the old card), 5,602 units at 102 a day would last about 55 days and hide the video running out tomorrow.
	assert.deepEqual(burns.map((burn) => [burn.resource, burn.dailyRate, burn.burned, burn.daysRemaining, burn.low]), [
		['tokens', 100, 700, 56, false],
		['video', 2, 14, 1, true],
	]);
	assert.deepEqual(ledgerBurnStats([], { tokens: 5 }, now), []);
});

test('lowBalanceNotice names each resource running out, and nothing when none is', () => {
	const burns = resourceBurnStats([{ day: '2026-11-18', tokens: 700, requests: 1, resources: { tokens: 700, video: 14 } }], { tokens: 0, video: 2 }, NOW);
	assert.equal(lowBalanceNotice(burns, LABELS), 'Based on your current usage velocity, you will be running out of tokens and minutes of Video soon. We suggest you upgrade your current plan or purchase more capacity to ensure uninterrupted service.');
	assert.equal(lowBalanceNotice(burns.filter((burn) => burn.resource === 'tokens').map((burn) => ({ ...burn, low: false }))), null);
});

test('owedTokens is what was used past the balance', () => {
	assert.equal(owedTokens({ tokens: -120 }), 120);
	assert.equal(owedTokens({ tokens: 5600 }), 0);
	assert.equal(owedTokens(null), 0);
});

test('owedResources and owedText name each resource used past its own balance', () => {
	assert.deepEqual(owedResources({ video: -1.5, tokens: -119.2, audio: 30 }), [
		{ resource: 'tokens', owed: 120 },
		{ resource: 'video', owed: 1.5 },
	]);
	assert.deepEqual(owedResources(null), []);
	assert.equal(owedText([{ resource: 'tokens', owed: 120 }]), 'You have used 120 tokens more than you had. They were used by agents that were already running when your balance reached zero. Your next purchase pays for them first, and the rest is yours to use.');
	assert.equal(owedText(owedResources({ tokens: -120, video: -1.5 }), LABELS), 'You have used 120 tokens and 1.5 minutes of Video more than you had. They were used by agents that were already running when your balance reached zero. Your next purchase of each pays for what was used of it first, and the rest is yours to use.');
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

test('historyRows reads the per-resource field when sent, and falls back to the tokens', () => {
	const rows = historyRows([
		{ kind: 'grant', date: '2026-11-02T09:00:00', description: 'Promotional grant: 60 video', tokens: 0, resources: { video: 60 } },
		{ kind: 'payment', date: '2026-10-25T08:15:55', description: 'Token top-up', tokens: 10000, amountCents: 980, status: 'paid' },
		{ kind: 'payment', date: '2026-10-20T08:00:00', description: 'Subscription', amountCents: 1900, status: 'paid' },
	]);
	assert.deepEqual(rows.map((row) => [row.tokens, row[resourceField('video')]]), [
		[0, 60],
		[10000, null],
		[null, null],
	]);
	assert.deepEqual(extraResources(rows.map((row) => row.amounts)), ['video']);
});

test('historyRows shows usage as used, whatever sign the server sends', () => {
	const rows = historyRows([
		{ kind: 'usage', date: '2026-11-18', description: 'Usage', count: 30, tokens: 612400, resources: { tokens: 612400, audio: 2.5 } },
		{ kind: 'rollup', rollupKind: 'usage', period: 202603, description: 'Usage, March 2026', count: 1480, tokens: 57300 },
		{ kind: 'rollup', rollupKind: 'grant', period: 202603, description: 'Tokens granted, March 2026', count: 1, tokens: 500 },
	]);
	assert.deepEqual(rows.map((row) => row.amounts), [{ tokens: -612400, audio: -2.5 }, { tokens: -57300 }, { tokens: 500 }]);
	assert.equal(rows[0].tokens, -612400);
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
