// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Billing reads: the pure half of the Billing and Earnings panes.
 *
 * The server answers the `rrext_account_billing` subcommands `lots`,
 * `usage_day`, `usage_days`, `usage_month`, `history`, `earnings` and
 * `payouts`. This module declares those reply shapes, the reader the host
 * hands the panes ({@link IBillingReads}), and every calculation the panes
 * draw from: day and period arithmetic (all UTC), the 180-day detail window,
 * the lot table's wording, the daily chart's bars, the burn rate behind the
 * low-balance warning, and the earnings states. No React, no DOM, so a node
 * test covers it.
 */

// =============================================================================
// WIRE TYPES
// =============================================================================

/**
 * The dimension a usage reply is grouped by. `detail` is one row per user,
 * team, publication and app together: the "who used it" table.
 */
export type UsageGroupBy = 'detail' | 'user' | 'team' | 'subject' | 'app';

/** One grant of tokens to the org (`lots`). */
export interface TokenLot {
	/** Lot id. */
	id: string | number;
	/** When the lot was granted (wire datetime, UTC). */
	grantedAt: string | null;
	/** Where it came from: topup, allowance, promo, trial, bootstrap, opening. */
	source: string;
	/** Metered resource the lot holds. */
	resource: string;
	/** Units of the resource granted. */
	units: number;
	/** Units not yet used. */
	remaining: number;
	/** What the customer paid for the lot, in cents; null for a free lot. */
	paidCents: number | null;
	/** When an allowance lot expires (wire datetime, UTC), else null. */
	expiresAt: string | null;
	/** Draw order: 1 is used next; null on a lot with nothing left to draw. */
	order: number | null;
}

/** One group of a usage reply. */
export interface UsageRow {
	/** Group key (a user id, team id, registry name or app id; may be empty). */
	key: string;
	/** Display name of the group, resolved by the server. */
	label: string;
	/** User the row belongs to, when the grouping names one. */
	userId?: string | null;
	/** The user's display name (`detail` rows). */
	userLabel?: string | null;
	/** Team the row belongs to, when the grouping names one. */
	teamId?: string | null;
	/** The team's display name (`detail` rows). */
	teamLabel?: string | null;
	/** Publication (registry name) that served the usage, when known. */
	subject?: string | null;
	/** The publication's display name (`detail` rows). */
	subjectLabel?: string | null;
	/** App the run was started for, when one passed its app id. */
	appId?: string | null;
	/** Requests served. */
	requests: number;
	/** Tokens used. */
	tokens: number;
}

/** `usage_day`: one UTC day, grouped. */
export interface UsageDayReply {
	/** The day answered, `YYYY-MM-DD` (UTC). */
	day: string;
	/** The day's totals. */
	total: { tokens: number; requests: number };
	/** Groups, largest first. */
	rows: UsageRow[];
	/** Oldest day still kept in daily detail; sent when the day asked is older. */
	detailUntil?: string;
}

/** One day's totals in `usage_days`. */
export interface UsageDayTotal {
	/** The day, `YYYY-MM-DD` (UTC). */
	day: string;
	/** Tokens used that day. */
	tokens: number;
	/** Requests served that day. */
	requests: number;
}

/** `usage_days`: daily totals over a range. */
export interface UsageDaysReply {
	/** One entry per day that had usage. */
	days: UsageDayTotal[];
	/** Oldest day still kept in daily detail; sent when the range starts before it. */
	detailUntil?: string;
}

/** One group of one month in `usage_month`. */
export interface UsageMonthRow extends UsageRow {
	/** The month, `YYYYMM`. */
	period: number;
}

/** `usage_month`: monthly totals, grouped. */
export interface UsageMonthReply {
	/** One row per month and group. */
	rows: UsageMonthRow[];
}

/** One line of `history`. */
export interface HistoryItem {
	/** A payment, a grant of tokens, usage, or a monthly rollup of an old month. */
	kind: 'payment' | 'grant' | 'usage' | 'rollup';
	/** When it happened (wire datetime or day, UTC); absent on a rollup. */
	date?: string | null;
	/** The month a rollup covers, `YYYYMM`. */
	period?: number | null;
	/** What the line is, in the server's words. */
	description: string;
	/** What a rollup line totals: payments, grants or usage. */
	rollupKind?: 'payment' | 'grant' | 'usage' | null;
	/** How many records a rollup stands for. */
	count?: number | null;
	/** Tokens added (positive) or used (negative). */
	tokens?: number | null;
	/** Money charged, in cents. */
	amountCents?: number | null;
	/** Payment status (paid, refunded, ...). */
	status?: string | null;
}

/** `history`: one page of lines, newest first. */
export interface HistoryReply {
	/** The page's lines. */
	items: HistoryItem[];
	/** Cursor of the next page; absent on the last one. */
	next?: string | null;
}

/** Where a month's earnings stand on the way to a payout. */
export type EarningsState = 'accruing' | 'held' | 'payable' | 'paid';

/** One month of one publication in `earnings`. */
export interface EarningsRow {
	/** The month, `YYYYMM`. */
	period: number;
	/** The publication (registry name) that earned. */
	subject: string;
	/** Usage share, or a subscription's net. */
	kind: 'usage' | 'subscription';
	/** True when the publication is an app. */
	isApp: boolean;
	/** Requests served. */
	requests: number;
	/** Units used, every resource added up. */
	units: number;
	/** Net value earned on, in cents. */
	valueCents: number;
	/** Share of net in force, in percent. */
	sharePct: number;
	/** Earned, in cents. */
	earnedCents: number;
	/** Taken back by refunds and disputes, in cents. */
	reversedCents: number;
	/** Where the month stands. */
	state: EarningsState;
	/** The day the month is paid (`YYYY-MM-DD`), when known. */
	payDate: string | null;
}

/** `earnings`: rows and the publisher's totals. */
export interface EarningsReply {
	/** One row per month, publication and kind. */
	rows: EarningsRow[];
	/** Earned, paid and still owed, in cents. */
	totals: { earnedCents: number; paidCents: number; owedCents: number };
}

/** One monthly transfer in `payouts`. */
export interface Payout {
	/** Payout id. */
	id: string | number;
	/** The earnings month paid, `YYYYMM`. */
	period: number;
	/** Subscription earnings in the transfer, in cents. */
	subscriptionCents: number;
	/** Usage share in the transfer, in cents. */
	usageCents: number;
	/** Carried from earlier runs (refunds after a payout, failed transfers), in cents. */
	carriedCents: number;
	/** The transfer's amount, in cents. */
	amountCents: number;
	/** draft, approved, sent, failed or held. */
	status: string;
	/** The day the transfer is due or was sent (`YYYY-MM-DD`). */
	payDate: string | null;
	/** Stripe transfer id, once sent. */
	transferId?: string | null;
}

// =============================================================================
// READER
// =============================================================================

/**
 * The reads the Billing and Earnings panes make on demand. The host binds
 * them to its client and org; a rejected promise is shown in the card that
 * asked, never as an empty result.
 */
export interface IBillingReads {
	/** The org's token lots, in draw order. */
	lots(resource?: string): Promise<TokenLot[]>;
	/** One UTC day of usage, grouped. */
	usageDay(day: string, groupBy: UsageGroupBy): Promise<UsageDayReply>;
	/** Daily totals from `since` up to, not including, `until` (days, UTC). */
	usageDays(since: string, until: string): Promise<UsageDaysReply>;
	/** Monthly totals from `from` through `to` (periods), grouped. */
	usageMonth(from: number, to: number, groupBy: UsageGroupBy): Promise<UsageMonthReply>;
	/** One page of billing history, newest first. */
	history(cursor?: string, limit?: number): Promise<HistoryReply>;
	/** What the org's publications earned from `from` through `to` (periods). */
	earnings(from: number, to: number): Promise<EarningsReply>;
	/** The org's payouts, newest first. */
	payouts(): Promise<Payout[]>;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** Days of daily usage detail the server keeps (spec rule 10). */
export const DETAIL_DAYS = 180;

/** Days of usage the burn rate is measured over. */
export const BURN_DAYS = 7;

/** Days of balance left under which the pane warns. */
export const LOW_BALANCE_DAYS = 7;

/** The resource a token balance is kept under. */
export const TOKEN_RESOURCE = 'tokens';

/** Milliseconds in a day. */
const DAY_MS = 24 * 60 * 60 * 1000;

/** UTC month names (locale-independent, as the mockup writes them). */
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

/** What each lot source is called in the "Your tokens" table. */
const LOT_SOURCES: Record<string, string> = {
	topup: 'Top-up',
	allowance: 'Plan allowance',
	promo: 'Promo',
	trial: 'Trial',
	bootstrap: 'Sign-up credit',
	opening: 'Opening balance',
};

/** What usage that names no user, team, publication or app is listed as. */
const NO_GROUP: Record<Exclude<UsageGroupBy, 'detail'>, string> = {
	user: 'Scheduled and unattended runs',
	team: 'No team (organization)',
	subject: 'Your own agents',
	app: 'No app',
};

/** What each payout status is called. */
const PAYOUT_STATUSES: Record<string, string> = {
	draft: 'Scheduled',
	approved: 'Approved',
	sent: 'Sent',
	failed: 'Failed',
	held: 'Held',
};

// =============================================================================
// FORMATTING
// =============================================================================

/**
 * Formats cents as dollars ("$12.40"; a negative amount as "-$19.12").
 *
 * @param cents - Amount in USD cents.
 * @returns The dollar string.
 */
export function formatCents(cents: number): string {
	const dollars = (Math.abs(cents) / 100).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
	return `${cents < 0 ? '-' : ''}$${dollars}`;
}

/**
 * Formats a token or request count with thousands separators.
 *
 * @param count - The count.
 * @returns The grouped whole number.
 */
export function formatCount(count: number): string {
	return Math.round(count).toLocaleString('en-US');
}

// =============================================================================
// DAYS AND PERIODS (UTC)
// =============================================================================

/**
 * The UTC day of an instant.
 *
 * @param at - The instant.
 * @returns `YYYY-MM-DD`.
 */
export function utcDay(at: Date): string {
	return at.toISOString().slice(0, 10);
}

/**
 * A day moved by whole days.
 *
 * @param day - `YYYY-MM-DD`.
 * @param days - Days to add (negative to go back).
 * @returns The moved day.
 */
export function addDays(day: string, days: number): string {
	return utcDay(new Date(Date.parse(`${day}T00:00:00Z`) + days * DAY_MS));
}

/**
 * Milliseconds from an instant to just past the next UTC midnight: when a
 * card left open reads the clock again to see the new day.
 *
 * @param now - The current instant.
 * @returns The delay; one second past midnight, so a timer that wakes a hair early still sees the new day.
 */
export function msUntilNextUtcDay(now: Date): number {
	return Date.parse(`${addDays(utcDay(now), 1)}T00:00:00Z`) - now.getTime() + 1000;
}

/**
 * Whether a wire value is a bare day (`YYYY-MM-DD`) rather than an instant.
 * A day is a UTC accounting day: shown as that day, never moved into the
 * viewer's zone (midnight UTC is the evening before west of Greenwich).
 *
 * @param value - The wire value.
 * @returns True for a bare day.
 */
export function isDayOnly(value: string): boolean {
	return /^\d{4}-\d{2}-\d{2}$/.test(value.trim());
}

/**
 * The day before the UTC day of `now`: the day the usage card opens on,
 * because it is the newest day that is complete.
 *
 * @param now - The current instant.
 * @returns `YYYY-MM-DD`.
 */
export function yesterdayUtc(now: Date): string {
	return addDays(utcDay(now), -1);
}

/**
 * The oldest day the server still answers in daily detail.
 *
 * @param now - The current instant.
 * @returns `YYYY-MM-DD`.
 */
export function oldestDetailDay(now: Date): string {
	return addDays(utcDay(now), -DETAIL_DAYS);
}

/**
 * Whether a day is older than the daily detail window. The server's own
 * `detailUntil` wins when a reply carried one.
 *
 * @param day - The day asked for.
 * @param now - The current instant.
 * @param detailUntil - The oldest day kept, as the server reported it.
 * @returns True when only monthly totals exist for the day.
 */
export function isBeforeDetail(day: string, now: Date, detailUntil?: string | null): boolean {
	return day < (detailUntil || oldestDetailDay(now));
}

/**
 * A day in the pane's words ("Nov 18, 2026").
 *
 * @param day - `YYYY-MM-DD`.
 * @returns The label, or the input when it is not a day.
 */
export function dayLabel(day: string): string {
	const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(day);
	if (!match) return day;
	const month = MONTHS[Number(match[2]) - 1];
	return month ? `${month.slice(0, 3)} ${Number(match[3])}, ${match[1]}` : day;
}

/**
 * The period (`YYYYMM`) a day falls in.
 *
 * @param day - `YYYY-MM-DD`.
 * @returns The period.
 */
export function periodOfDay(day: string): number {
	return Number(day.slice(0, 4)) * 100 + Number(day.slice(5, 7));
}

/**
 * A period moved by whole months.
 *
 * @param period - `YYYYMM`.
 * @param months - Months to add (negative to go back).
 * @returns The moved period.
 */
export function shiftPeriod(period: number, months: number): number {
	const index = Math.floor(period / 100) * 12 + ((period % 100) - 1) + months;
	return Math.floor(index / 12) * 100 + (index % 12) + 1;
}

/**
 * A period in the pane's words ("October 2026"). Period 0 holds usage from
 * before the cutover to lots.
 *
 * @param period - `YYYYMM`.
 * @returns The label.
 */
export function periodLabel(period: number): string {
	if (!period) return 'Before these records began';
	const month = MONTHS[(period % 100) - 1];
	return month ? `${month} ${Math.floor(period / 100)}` : String(period);
}

/**
 * The days of the month a day falls in.
 *
 * @param day - `YYYY-MM-DD`.
 * @returns The month's first day, the first day after it, and its day count.
 */
export function monthOfDay(day: string): { since: string; until: string; days: number } {
	const year = Number(day.slice(0, 4));
	const month = Number(day.slice(5, 7)) - 1;
	const since = utcDay(new Date(Date.UTC(year, month, 1)));
	const until = utcDay(new Date(Date.UTC(year, month + 1, 1)));
	return { since, until, days: Math.round((Date.parse(until) - Date.parse(since)) / DAY_MS) };
}

// =============================================================================
// TOKEN LOTS
// =============================================================================

/** One row of the "Your tokens" grid. */
export interface LotRow extends Record<string, unknown> {
	/** Lot id (row identity). */
	id: string;
	/** When the lot was granted (wire datetime), or null. */
	grantedAt: string | null;
	/** Source in the pane's words. */
	source: string;
	/** True when the lot cost nothing. */
	free: boolean;
	/** Units granted. */
	units: number;
	/** Price per token, or "free". */
	pricePerToken: string;
	/** What was paid for the lot, in cents (0 for a free lot). */
	paidCents: number;
	/** Tokens left. */
	remaining: number;
	/** Draw order (1 is used next). */
	order: number;
	/** The draw order in words. */
	orderLabel: string;
	/** When an allowance lot expires (wire datetime), or null. */
	expiresAt: string | null;
}

/**
 * Whether a lot cost the customer nothing (promo, trial and sign-up lots).
 *
 * @param lot - The lot.
 * @returns True for a free lot.
 */
export function isFreeLot(lot: TokenLot): boolean {
	return lot.paidCents == null || lot.paidCents <= 0;
}

/**
 * A lot's source in the pane's words.
 *
 * @param source - The wire source.
 * @returns The label; an unknown source shows as sent.
 */
export function lotSourceLabel(source: string): string {
	return LOT_SOURCES[source] ?? source;
}

/**
 * Where a lot stands in the draw order, in words.
 *
 * @param lot - The lot.
 * @returns "Used up", "Used next", or its place in line.
 */
export function lotOrderLabel(lot: TokenLot): string {
	if (lot.remaining <= 0) return 'Used up';
	if (lot.order === 1) return 'Used next';
	return lot.order == null ? '--' : `${lot.order}`;
}

/**
 * Turns the server's lots into grid rows, in draw order with spent lots last.
 *
 * @param lots - Lots from `lots`.
 * @returns One display row per lot.
 */
export function lotRows(lots: TokenLot[]): LotRow[] {
	const rows = lots.map((lot) => {
		const free = isFreeLot(lot);
		const paidCents = free ? 0 : (lot.paidCents as number);
		return {
			id: String(lot.id),
			grantedAt: lot.grantedAt,
			source: lotSourceLabel(lot.source),
			free,
			units: lot.units,
			// Five decimals: a token costs a fraction of a cent.
			pricePerToken: free || lot.units <= 0 ? 'free' : `$${(paidCents / 100 / lot.units).toFixed(5)}`,
			paidCents,
			remaining: lot.remaining,
			// A lot with no place in line sorts after those that have one.
			order: lot.order ?? Number.MAX_SAFE_INTEGER,
			orderLabel: lotOrderLabel(lot),
			expiresAt: lot.expiresAt,
		};
	});
	rows.sort((a, b) => Number(a.remaining <= 0) - Number(b.remaining <= 0) || a.order - b.order);
	return rows;
}

// =============================================================================
// USAGE
// =============================================================================

/** One row of the usage grid (day or month). */
export interface UsageGridRow extends Record<string, unknown> {
	/** Row identity: the period (when monthly) and the group key. */
	id: string;
	/** The month in words; empty on a day row. */
	month: string;
	/** The month as `YYYYMM` (0 on a day row), for sorting. */
	period: number;
	/** The group's display name (the user on a `detail` row). */
	name: string;
	/** The team, on a `detail` row; else empty. */
	team: string;
	/** The publication, on a `detail` row; else empty. */
	publication: string;
	/** The app the usage ran for, or empty. */
	viaApp: string;
	/** Requests served. */
	requests: number;
	/** Tokens used. */
	tokens: number;
}

/**
 * The first column's title for a grouping.
 *
 * @param groupBy - The grouping.
 * @returns The column title.
 */
export function groupTitle(groupBy: UsageGroupBy): string {
	switch (groupBy) {
		case 'detail':
		case 'user':
			return 'User';
		case 'team':
			return 'Team';
		case 'subject':
			return 'Publication';
		default:
			return 'App';
	}
}

/**
 * The display name of a usage group. The server resolves `label`; a group
 * with no key is usage that names no user, team, publication or app.
 *
 * @param row - One usage row.
 * @param groupBy - The grouping the row came from.
 * @returns The name to show.
 */
export function usageName(row: UsageRow, groupBy: UsageGroupBy): string {
	// A detail row names all four; its first column is the user.
	if (groupBy === 'detail') return row.userLabel || row.userId || NO_GROUP.user;
	if (row.label) return row.label;
	if (row.key) return row.key;
	return NO_GROUP[groupBy];
}

/**
 * Turns usage rows into grid rows, largest first.
 *
 * @param rows - Rows from `usage_day` or `usage_month`.
 * @param groupBy - The grouping asked for.
 * @returns One display row per group (and month).
 */
export function usageGridRows(rows: Array<UsageRow & { period?: number }>, groupBy: UsageGroupBy): UsageGridRow[] {
	const out = rows.map((row) => ({
		id: `${row.period ?? 0}:${row.key}`,
		month: row.period == null ? '' : periodLabel(row.period),
		period: row.period ?? 0,
		name: usageName(row, groupBy),
		team: groupBy === 'detail' ? row.teamLabel || row.teamId || NO_GROUP.team : '',
		publication: groupBy === 'detail' ? row.subjectLabel || row.subject || NO_GROUP.subject : '',
		// Grouped by app, the first column already names it.
		viaApp: groupBy === 'app' ? '' : (row.appId ?? ''),
		requests: row.requests,
		tokens: row.tokens,
	}));
	out.sort((a, b) => b.period - a.period || b.tokens - a.tokens);
	return out;
}

/**
 * Whether any row names the app it ran for (the "Via app" column shows then).
 *
 * @param rows - Grid rows.
 * @returns True when at least one row carries an app.
 */
export function hasViaApp(rows: UsageGridRow[]): boolean {
	return rows.some((row) => row.viaApp !== '');
}

/**
 * The sentence above the day grid: who used how much on the day.
 *
 * @param reply - The day's reply.
 * @param groupBy - The grouping asked for.
 * @returns The sentence; a day with no usage says so.
 */
export function daySummary(reply: UsageDayReply, groupBy: UsageGroupBy): string {
	const day = dayLabel(reply.day);
	if (!reply.total.tokens && !reply.rows.length) return `No usage on ${day}.`;
	const head = `On ${day} your organization used ${formatCount(reply.total.tokens)} tokens in ${formatCount(reply.total.requests)} requests.`;
	const top = [...reply.rows].sort((a, b) => b.tokens - a.tokens)[0];
	if (!top || reply.rows.length < 2) return head;
	// A detail row is one person through one app: say both.
	const via = groupBy === 'detail' && top.appId ? `, through ${top.appId}` : '';
	return `${head} The largest: ${usageName(top, groupBy)}${via}, ${formatCount(top.tokens)} tokens.`;
}

/** One bar of the daily chart. */
export interface DayBar {
	/** The day, `YYYY-MM-DD`. */
	day: string;
	/** Day of the month (1 to 31). */
	dayOfMonth: number;
	/** Tokens used. */
	tokens: number;
	/** Requests served. */
	requests: number;
	/** Bar height, 0 to 100 percent of the month's largest day. */
	percent: number;
}

/**
 * The daily chart's bars: every day of the month, with or without usage.
 *
 * @param days - Totals from `usage_days` (days outside the month are ignored).
 * @param monthDay - Any day of the month to draw.
 * @returns One bar per day of the month, in order.
 */
export function dayBars(days: UsageDayTotal[], monthDay: string): DayBar[] {
	const month = monthOfDay(monthDay);
	const byDay = new Map(days.map((entry) => [entry.day.slice(0, 10), entry]));
	const bars: DayBar[] = [];
	for (let index = 0; index < month.days; index++) {
		const day = addDays(month.since, index);
		const entry = byDay.get(day);
		bars.push({ day, dayOfMonth: index + 1, tokens: entry?.tokens ?? 0, requests: entry?.requests ?? 0, percent: 0 });
	}
	const peak = bars.reduce((max, bar) => Math.max(max, bar.tokens), 0);
	// At least 1 for a day with usage: rounded to 0 beside a far larger peak,
	// it would draw like a day with none.
	if (peak > 0) for (const bar of bars) bar.percent = bar.tokens > 0 ? Math.max(1, Math.round((bar.tokens / peak) * 100)) : 0;
	return bars;
}

// =============================================================================
// BALANCE
// =============================================================================

/** The burn rate behind the Spending Velocity card. */
export interface BurnStats {
	/** Average tokens used per day over the measured days. */
	dailyRate: number;
	/** Tokens used over the measured days. */
	burned: number;
	/** Days the balance lasts at that rate; null when nothing is being used. */
	daysRemaining: number | null;
	/** True when the balance runs out within {@link LOW_BALANCE_DAYS}. */
	low: boolean;
}

/**
 * The burn rate over the last {@link BURN_DAYS} complete days, and how long
 * the balance lasts at it.
 *
 * @param days - Daily totals covering at least those days.
 * @param balanceTokens - Tokens the org has left (negative when overspent).
 * @param now - The current instant.
 * @returns The stats, or null when the days hold no usage.
 */
export function burnStats(days: UsageDayTotal[], balanceTokens: number, now: Date): BurnStats | null {
	const today = utcDay(now);
	const first = addDays(today, -BURN_DAYS);
	const burned = days.filter((entry) => entry.day >= first && entry.day < today).reduce((sum, entry) => sum + entry.tokens, 0);
	if (burned <= 0) return null;
	const dailyRate = burned / BURN_DAYS;
	const daysRemaining = Math.max(balanceTokens, 0) / dailyRate;
	return { dailyRate, burned, daysRemaining, low: daysRemaining < LOW_BALANCE_DAYS };
}

/**
 * Tokens used past the balance: what the next purchase pays for first.
 *
 * @param balances - Net balance per resource, or nothing while loading.
 * @returns The tokens owed (0 when the balance is not negative).
 */
export function owedTokens(balances: Record<string, number> | null | undefined): number {
	const tokens = balances?.[TOKEN_RESOURCE] ?? 0;
	return tokens < 0 ? Math.ceil(-tokens) : 0;
}

/**
 * What a top-up does about tokens already owed: the whole debt, how much of
 * it the pack covers, and what is left over or still owed. A pack smaller
 * than the debt goes wholly to it.
 *
 * @param owed - Tokens used past the balance (more than 0).
 * @param granted - Tokens the pack grants, or null when the pack does not say.
 * @returns The sentence for the top-up dialog.
 */
export function owedNotice(owed: number, granted: number | null): string {
	const head = `You have used ${formatCount(owed)} tokens more than you had.`;
	if (granted === null) return `${head} The tokens you buy pay for them first.`;
	if (granted < owed) return `${head} All ${formatCount(granted)} tokens of this pack pay for them, and ${formatCount(owed - granted)} will still be owed.`;
	const left = granted - owed;
	return `${head} This pack pays for them first; ${left > 0 ? `${formatCount(left)} tokens will be left to use` : 'none will be left to use'}.`;
}

// =============================================================================
// HISTORY
// =============================================================================

/** One row of the History grid. */
export interface HistoryRow extends Record<string, unknown> {
	/** Row identity (its place in the loaded list). */
	id: string;
	/** When, in words: a wire datetime for a record, the month for a rollup. */
	when: string;
	/** True when the line stands for a whole month. */
	rollup: boolean;
	/** Payment, Tokens added, Usage, or Monthly total. */
	type: string;
	/** The server's description. */
	description: string;
	/** Tokens added or used; null when the line moves none. */
	tokens: number | null;
	/** Money charged, in cents; null when the line charges none. */
	amountCents: number | null;
	/** Payment status, or empty. */
	status: string;
}

/**
 * A history line's kind in the pane's words.
 *
 * @param kind - The wire kind.
 * @returns The label.
 */
export function historyType(kind: HistoryItem['kind']): string {
	switch (kind) {
		case 'payment':
			return 'Payment';
		case 'grant':
			return 'Tokens added';
		case 'usage':
			return 'Usage';
		default:
			return 'Monthly total';
	}
}

/**
 * What a rollup line totals, in the pane's words.
 *
 * @param item - The history line.
 * @returns The label ("Payments, monthly total"), or the plain kind.
 */
export function historyTypeOf(item: HistoryItem): string {
	if (item.kind !== 'rollup' || !item.rollupKind) return historyType(item.kind);
	return `${historyType(item.rollupKind)}, monthly total`;
}

/**
 * Turns history lines into grid rows, keeping the server's order (newest
 * first, rollups of old months after the detail).
 *
 * @param items - Lines loaded so far.
 * @returns One display row per line.
 */
export function historyRows(items: HistoryItem[]): HistoryRow[] {
	return items.map((item, index) => {
		const rollup = item.kind === 'rollup';
		return {
			id: `${index}:${item.kind}:${item.date ?? item.period ?? ''}`,
			// A rollup has no date of its own: it is named by its month.
			when: rollup || !item.date ? (item.period ? periodLabel(item.period) : '--') : item.date,
			rollup,
			type: historyTypeOf(item),
			description: rollup && item.count ? `${item.description} (${formatCount(item.count)} records)` : item.description,
			tokens: item.tokens ?? null,
			amountCents: item.amountCents ?? null,
			status: item.status ?? '',
		};
	});
}

// =============================================================================
// EARNINGS
// =============================================================================

/** One row of the Earnings grid. */
export interface EarningsGridRow extends Record<string, unknown> {
	/** Row identity: month, publication and kind. */
	id: string;
	/** The month as `YYYYMM`, for sorting. */
	period: number;
	/** The month in words. */
	month: string;
	/** The publication's registry name. */
	publication: string;
	/** True when the publication is an app. */
	isApp: boolean;
	/** "Usage share" or "Subscription". */
	kind: string;
	/** Requests served. */
	requests: number;
	/** Units used. */
	units: number;
	/** Net value earned on, in cents. */
	valueCents: number;
	/** Share of net, in percent. */
	sharePct: number;
	/** Earned less what refunds took back, in cents. */
	earnedCents: number;
	/** The wire state. */
	state: EarningsState;
	/** The state in words. */
	stateLabel: string;
	/** The pay day in words, or "--". */
	payDate: string;
}

/**
 * An earnings state in the pane's words. A held month says until when; a
 * paid one says when.
 *
 * @param state - The wire state.
 * @param payDate - The pay day, when known.
 * @returns The label.
 */
export function earningsStateLabel(state: EarningsState, payDate: string | null): string {
	switch (state) {
		case 'accruing':
			return 'Accruing';
		case 'held':
			return payDate ? `Held until ${dayLabel(payDate)}` : 'Held';
		case 'payable':
			return 'Payable';
		case 'paid':
			return payDate ? `Paid ${dayLabel(payDate)}` : 'Paid';
		default:
			return state;
	}
}

/**
 * Turns earnings rows into grid rows, newest month first. No row carries a
 * customer: the server sends none, and the pane adds none.
 *
 * @param rows - Rows from `earnings`.
 * @returns One display row per month, publication and kind.
 */
export function earningsGridRows(rows: EarningsRow[]): EarningsGridRow[] {
	const out = rows.map((row) => ({
		id: `${row.period}:${row.subject}:${row.kind}`,
		period: row.period,
		month: periodLabel(row.period),
		publication: row.subject || '--',
		isApp: row.isApp,
		kind: row.kind === 'subscription' ? 'Subscription' : 'Usage share',
		requests: row.requests,
		units: row.units,
		valueCents: row.valueCents,
		sharePct: row.sharePct,
		earnedCents: row.earnedCents - row.reversedCents,
		state: row.state,
		stateLabel: earningsStateLabel(row.state, row.payDate),
		payDate: row.payDate ? dayLabel(row.payDate) : '--',
	}));
	out.sort((a, b) => b.period - a.period || b.earnedCents - a.earnedCents);
	return out;
}

/** One row of the Payouts grid. */
export interface PayoutRow extends Record<string, unknown> {
	/** Payout id (row identity). */
	id: string;
	/** The pay day in words, or "--". */
	payDate: string;
	/** The month paid, as `YYYYMM`, for sorting. */
	period: number;
	/** The month paid, in words. */
	covers: string;
	/** Subscription earnings, in cents. */
	subscriptionCents: number;
	/** Usage share, in cents. */
	usageCents: number;
	/** Carried from earlier runs, in cents. */
	carriedCents: number;
	/** The transfer's amount, in cents. */
	amountCents: number;
	/** The wire status. */
	status: string;
	/** The status in words. */
	statusLabel: string;
	/** Stripe transfer id, or empty. */
	transferId: string;
}

/**
 * A payout status in the pane's words.
 *
 * @param status - The wire status.
 * @returns The label; an unknown status shows as sent.
 */
export function payoutStatusLabel(status: string): string {
	return PAYOUT_STATUSES[status] ?? status;
}

/**
 * Turns payouts into grid rows, newest month first.
 *
 * @param payouts - Payouts from `payouts`.
 * @returns One display row per payout.
 */
export function payoutRows(payouts: Payout[]): PayoutRow[] {
	const out = payouts.map((payout) => ({
		id: String(payout.id),
		payDate: payout.payDate ? dayLabel(payout.payDate) : '--',
		period: payout.period,
		covers: periodLabel(payout.period),
		subscriptionCents: payout.subscriptionCents,
		usageCents: payout.usageCents,
		carriedCents: payout.carriedCents,
		amountCents: payout.amountCents,
		status: payout.status,
		statusLabel: payoutStatusLabel(payout.status),
		transferId: payout.transferId ?? '',
	}));
	out.sort((a, b) => b.period - a.period);
	return out;
}
