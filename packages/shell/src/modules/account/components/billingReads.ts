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
 *
 * Every metered resource is shown on its own: tokens, and the media minutes
 * (video, audio) sold beside them. A resource is named by the balance
 * reply's label, and its amounts are never added to another resource's:
 * tokens and minutes are different units, each with its own balance.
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

/**
 * What a resource's units are called when the balance reply carries no label
 * for it. The media resources are sold by the minute.
 */
const RESOURCE_UNITS: Record<string, string> = {
	tokens: 'tokens',
	video: 'minutes of video',
	audio: 'minutes of audio',
};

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

/**
 * Formats an amount of one resource: tokens are counted whole, minutes to
 * two decimals (a run may use a minute and a half of audio).
 *
 * @param resource - The resource key (`tokens`, `video`, ...).
 * @param amount - The amount, in the resource's units.
 * @returns The grouped number.
 */
export function formatUnits(resource: string, amount: number): string {
	if (resource === TOKEN_RESOURCE) return formatCount(amount);
	return amount.toLocaleString('en-US', { maximumFractionDigits: 2 });
}

// =============================================================================
// RESOURCES
// =============================================================================

/**
 * Per-resource amounts a usage or history line carries beside its tokens:
 * one entry per metered resource (tokens, minutes of video, minutes of
 * audio, ...). The SDK's usage rows and day totals carry it already; a
 * history line carries it once the server sends it. Absent, the line's
 * `tokens` stands for the whole line.
 */
export interface WithResources {
	/** Amount per resource; absent from a server that sends tokens only. */
	resources?: Record<string, number> | null;
}

/**
 * What a resource's units are called. The balance reply's label wins (a
 * `{amount}` template such as "{amount} minutes of Audio", or a bare name
 * such as "minutes of Video"); a resource it does not label falls back to
 * its known unit, then to its key.
 *
 * @param resource - The resource key (`tokens`, `video`, ...).
 * @param labels - Labels per resource from the balance reply, if any.
 * @returns The unit in words ("tokens", "minutes of Video").
 */
export function resourceUnit(resource: string, labels?: Record<string, string> | null): string {
	const label = labels?.[resource]?.replace('{amount}', '').trim();
	return label || RESOURCE_UNITS[resource] || resource;
}

/**
 * A resource's unit as a column or tile heading ("Tokens", "Minutes of Video").
 *
 * @param resource - The resource key.
 * @param labels - Labels per resource from the balance reply, if any.
 * @returns The unit with its first letter capitalized.
 */
export function resourceTitle(resource: string, labels?: Record<string, string> | null): string {
	const unit = resourceUnit(resource, labels);
	return unit.charAt(0).toUpperCase() + unit.slice(1);
}

/**
 * An amount of a resource in words ("1,200 tokens", "45 minutes of Video").
 *
 * @param resource - The resource key.
 * @param amount - The amount, in the resource's units.
 * @param labels - Labels per resource from the balance reply, if any.
 * @returns The amount and its unit; a `{amount}` label is filled in.
 */
export function formatResourceAmount(resource: string, amount: number, labels?: Record<string, string> | null): string {
	const template = labels?.[resource];
	if (template && template.includes('{amount}')) return template.replace('{amount}', formatUnits(resource, amount)).trim();
	return `${formatUnits(resource, amount)} ${resourceUnit(resource, labels)}`;
}

/**
 * Resource keys in the order the panes list them: tokens first, then the
 * rest by key, each once.
 *
 * @param resources - Resource keys, in any order and possibly repeated.
 * @returns The ordered keys.
 */
export function orderResources(resources: Iterable<string>): string[] {
	return [...new Set(resources)].sort((a, b) => Number(b === TOKEN_RESOURCE) - Number(a === TOKEN_RESOURCE) || a.localeCompare(b));
}

/**
 * A line's amount per resource: its `resources` map when the server sent
 * one, with its tokens; else its tokens alone (an older server).
 *
 * @param line - A usage row, a day's total or a history line.
 * @returns Amount per resource; empty when the line moves none.
 */
export function resourceAmounts(line: { tokens?: number | null } & WithResources): Record<string, number> {
	const amounts: Record<string, number> = line.tokens == null ? {} : { [TOKEN_RESOURCE]: line.tokens };
	// The map is the whole line when sent; its tokens agree with the field's.
	return line.resources ? { ...amounts, ...line.resources } : amounts;
}

/**
 * The resources other than tokens that any row moved, in pane order: the
 * extra columns a usage or history grid shows (tokens keep their own).
 *
 * @param amounts - Each row's amount per resource.
 * @returns The ordered keys.
 */
export function extraResources(amounts: Array<Record<string, number>>): string[] {
	const keys: string[] = [];
	for (const row of amounts) for (const [resource, amount] of Object.entries(row)) if (resource !== TOKEN_RESOURCE && amount) keys.push(resource);
	return orderResources(keys);
}

/**
 * The grid field a resource's amount rides in, so each resource is its own
 * numeric column that sorts and filters in its own units.
 *
 * @param resource - The resource key.
 * @returns The field name (a dot would read as a nested field).
 */
export function resourceField(resource: string): string {
	return `units_${resource.replace(/\./g, '_')}`;
}

/**
 * A grid row's per-resource fields, one per extra resource.
 *
 * @param amounts - The row's amount per resource.
 * @param extras - The extra resources of the whole grid.
 * @param missing - What a resource the row has none of shows as.
 * @returns The fields to spread into the row.
 */
function resourceFields(amounts: Record<string, number>, extras: string[], missing: number | null): Record<string, number | null> {
	const fields: Record<string, number | null> = {};
	for (const resource of extras) fields[resourceField(resource)] = amounts[resource] ?? missing;
	return fields;
}

/**
 * Amounts in words, tokens first, leaving out what is zero ("1,200 tokens
 * and 45 minutes of Video").
 *
 * @param amounts - Amount per resource.
 * @param labels - Labels per resource from the balance reply, if any.
 * @returns The list; empty when every amount is zero.
 */
export function formatResourceList(amounts: Record<string, number>, labels?: Record<string, string> | null): string {
	return joinWords(
		orderResources(Object.keys(amounts))
			.filter((resource) => amounts[resource])
			.map((resource) => formatResourceAmount(resource, amounts[resource], labels))
	);
}

/**
 * Joins words as a sentence lists them ("a", "a and b", "a, b and c").
 *
 * @param parts - The words.
 * @returns The list, or an empty string for none.
 */
function joinWords(parts: string[]): string {
	if (parts.length <= 1) return parts[0] ?? '';
	return `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`;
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
	/** The resource the lot holds (`tokens`, `video`, ...). */
	resource: string;
	/** What the lot's units are called ("tokens", "minutes of Video"). */
	unit: string;
	/** Units granted. */
	units: number;
	/** Price per unit (a token, a minute), or "free". */
	pricePerUnit: string;
	/** What was paid for the lot, in cents (0 for a free lot). */
	paidCents: number;
	/** Units left. */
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
 * Turns the server's lots of every resource into grid rows: open lots first,
 * tokens before the other resources, each resource in its own draw order
 * (a lot's place in line counts within its resource); spent lots last.
 *
 * @param lots - Lots from `lots`.
 * @param labels - Labels per resource from the balance reply, if any.
 * @returns One display row per lot.
 */
export function lotRows(lots: TokenLot[], labels?: Record<string, string> | null): LotRow[] {
	const rows = lots.map((lot) => {
		const free = isFreeLot(lot);
		const paidCents = free ? 0 : (lot.paidCents as number);
		const resource = lot.resource || TOKEN_RESOURCE;
		return {
			id: String(lot.id),
			grantedAt: lot.grantedAt,
			source: lotSourceLabel(lot.source),
			free,
			resource,
			unit: resourceUnit(resource, labels),
			units: lot.units,
			// Up to five decimals: a token costs a fraction of a cent, a minute a few cents.
			pricePerUnit: free || lot.units <= 0 ? 'free' : `$${(paidCents / 100 / lot.units).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 5 })}`,
			paidCents,
			remaining: lot.remaining,
			// A lot with no place in line sorts after those that have one.
			order: lot.order ?? Number.MAX_SAFE_INTEGER,
			orderLabel: lotOrderLabel(lot),
			expiresAt: lot.expiresAt,
		};
	});
	const rank = new Map(orderResources(rows.map((row) => row.resource)).map((resource, index) => [resource, index]));
	rows.sort((a, b) => Number(a.remaining <= 0) - Number(b.remaining <= 0) || (rank.get(a.resource) ?? 0) - (rank.get(b.resource) ?? 0) || a.order - b.order);
	return rows;
}

/**
 * The lot card's title: "Your tokens" while every lot holds tokens; once
 * minutes are held too, the card lists more than tokens.
 *
 * @param rows - The card's rows.
 * @returns The title.
 */
export function lotsTitle(rows: LotRow[]): string {
	return rows.every((row) => row.resource === TOKEN_RESOURCE) ? 'Your tokens' : 'Your balance by purchase and grant';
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
	/**
	 * Amount used per resource, tokens included. Each other resource also
	 * rides in its own {@link resourceField} (0 where the row used none).
	 */
	amounts: Record<string, number>;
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
 * Turns usage rows into grid rows, largest first. Each resource other than
 * tokens gets its own field (see {@link extraResources}), never added to
 * the tokens.
 *
 * @param rows - Rows from `usage_day` or `usage_month`.
 * @param groupBy - The grouping asked for.
 * @returns One display row per group (and month).
 */
export function usageGridRows(rows: Array<UsageRow & WithResources & { period?: number }>, groupBy: UsageGroupBy): UsageGridRow[] {
	const amounts = rows.map((row) => resourceAmounts(row));
	const extras = extraResources(amounts);
	const out = rows.map((row, index) => ({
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
		amounts: amounts[index],
		...resourceFields(amounts[index], extras, 0),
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
 * What a line used, in words: every resource it moved, or "0 tokens".
 *
 * @param amounts - Amount per resource.
 * @param labels - Labels per resource from the balance reply, if any.
 * @returns The list of amounts.
 */
function usedText(amounts: Record<string, number>, labels?: Record<string, string> | null): string {
	return formatResourceList(amounts, labels) || formatResourceAmount(TOKEN_RESOURCE, 0, labels);
}

/**
 * The sentence above the day grid: who used how much on the day, each
 * resource in its own units.
 *
 * @param reply - The day's reply.
 * @param groupBy - The grouping asked for.
 * @param labels - Labels per resource from the balance reply, if any.
 * @returns The sentence; a day with no usage says so.
 */
export function daySummary(reply: UsageDayReply, groupBy: UsageGroupBy, labels?: Record<string, string> | null): string {
	const day = dayLabel(reply.day);
	if (!reply.total.tokens && !reply.rows.length) return `No usage on ${day}.`;
	// The reply totals the tokens; the rows split the day between them, so they total the rest.
	const totals: Record<string, number> = { [TOKEN_RESOURCE]: reply.total.tokens };
	for (const row of reply.rows) {
		for (const [resource, amount] of Object.entries(resourceAmounts(row))) if (resource !== TOKEN_RESOURCE) totals[resource] = (totals[resource] ?? 0) + amount;
	}
	const head = `On ${day} your organization used ${usedText(totals, labels)} in ${formatCount(reply.total.requests)} requests.`;
	const top = [...reply.rows].sort((a, b) => b.tokens - a.tokens)[0];
	if (!top || reply.rows.length < 2) return head;
	// A detail row is one person through one app: say both.
	const via = groupBy === 'detail' && top.appId ? `, through ${top.appId}` : '';
	return `${head} The largest: ${usageName(top, groupBy)}${via}, ${usedText(resourceAmounts(top), labels)}.`;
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
	/** Amount used per resource, tokens included. */
	amounts: Record<string, number>;
	/** Amount of the drawn resource used (what the bar's height measures). */
	amount: number;
	/** Bar height, 0 to 100 percent of the month's largest day. */
	percent: number;
}

/**
 * The daily chart's bars: every day of the month, with or without usage,
 * drawn in one resource's units (a bar never adds minutes to tokens).
 *
 * @param days - Totals from `usage_days` (days outside the month are ignored).
 * @param monthDay - Any day of the month to draw.
 * @param resource - The resource the bars measure; tokens unless picked.
 * @returns One bar per day of the month, in order.
 */
export function dayBars(days: Array<UsageDayTotal & WithResources>, monthDay: string, resource: string = TOKEN_RESOURCE): DayBar[] {
	const month = monthOfDay(monthDay);
	const byDay = new Map(days.map((entry) => [entry.day.slice(0, 10), entry]));
	const bars: DayBar[] = [];
	for (let index = 0; index < month.days; index++) {
		const day = addDays(month.since, index);
		const entry = byDay.get(day);
		const amounts = entry ? resourceAmounts(entry) : {};
		bars.push({ day, dayOfMonth: index + 1, tokens: entry?.tokens ?? 0, requests: entry?.requests ?? 0, amounts, amount: amounts[resource] ?? 0, percent: 0 });
	}
	const peak = bars.reduce((max, bar) => Math.max(max, bar.amount), 0);
	// At least 1 for a day with usage: rounded to 0 beside a far larger peak,
	// it would draw like a day with none.
	if (peak > 0) for (const bar of bars) bar.percent = bar.amount > 0 ? Math.max(1, Math.round((bar.amount / peak) * 100)) : 0;
	return bars;
}

/**
 * The resources used on any of the days, in pane order: what the daily
 * chart can be drawn in.
 *
 * @param days - Totals from `usage_days`.
 * @returns The ordered keys; empty when nothing was used.
 */
export function dayResources(days: Array<UsageDayTotal & WithResources>): string[] {
	const keys: string[] = [];
	for (const entry of days) for (const [resource, amount] of Object.entries(resourceAmounts(entry))) if (amount) keys.push(resource);
	return orderResources(keys);
}

/**
 * The resource the chart draws: the one picked while the days still hold it,
 * else the first used (tokens when they were), else tokens.
 *
 * @param picked - The resource the user picked, or null.
 * @param used - The resources the days used, from {@link dayResources}.
 * @returns The resource to draw.
 */
export function chartResource(picked: string | null, used: string[]): string {
	if (picked && used.includes(picked)) return picked;
	return used[0] ?? TOKEN_RESOURCE;
}

/**
 * A bar's tooltip: the day and everything used on it.
 *
 * @param bar - The bar.
 * @param labels - Labels per resource from the balance reply, if any.
 * @returns "Nov 18, 2026: 400 tokens and 3 minutes of video in 4 requests", or "... no usage".
 */
export function dayBarText(bar: DayBar, labels?: Record<string, string> | null): string {
	const used = formatResourceList(bar.amounts, labels);
	return used ? `${dayLabel(bar.day)}: ${used} in ${formatCount(bar.requests)} requests` : `${dayLabel(bar.day)}: no usage`;
}

// =============================================================================
// BALANCE
// =============================================================================

/** The burn rate behind the Spending Velocity card, in one resource's units. */
export interface BurnStats {
	/** Average units used per day over the measured days. */
	dailyRate: number;
	/** Units used over the measured days. */
	burned: number;
	/** Days the balance lasts at that rate; null when nothing is being used. */
	daysRemaining: number | null;
	/** True when the balance runs out within {@link LOW_BALANCE_DAYS}. */
	low: boolean;
}

/** One resource's burn rate, measured against that resource's own balance. */
export interface ResourceBurn extends BurnStats {
	/** The resource measured. */
	resource: string;
}

/** One ledger entry as the ledger-fed velocity reads it. */
export interface LedgerUse {
	/** Ledger entry kind; only `usage` is a burn. */
	type: string;
	/** The resource it moved. */
	resource: string;
	/** Signed amount: a usage debit is negative. */
	amount: number;
	/** When it was written (epoch milliseconds). */
	at: number;
}

/**
 * The burn rate of one resource over the last {@link BURN_DAYS} complete
 * days, and how long that resource's balance lasts at it.
 *
 * @param days - Daily totals covering at least those days.
 * @param balance - Units of the resource the org has left (negative when overspent).
 * @param now - The current instant.
 * @param resource - The resource measured; tokens unless given.
 * @returns The stats, or null when the days hold no usage of the resource.
 */
export function burnStats(days: Array<UsageDayTotal & WithResources>, balance: number, now: Date, resource: string = TOKEN_RESOURCE): BurnStats | null {
	const today = utcDay(now);
	const first = addDays(today, -BURN_DAYS);
	const burned = days.filter((entry) => entry.day >= first && entry.day < today).reduce((sum, entry) => sum + (resourceAmounts(entry)[resource] ?? 0), 0);
	if (burned <= 0) return null;
	const dailyRate = burned / BURN_DAYS;
	const daysRemaining = Math.max(balance, 0) / dailyRate;
	return { dailyRate, burned, daysRemaining, low: daysRemaining < LOW_BALANCE_DAYS };
}

/**
 * The burn rate of every resource used over the last {@link BURN_DAYS}
 * complete days, each against its own balance: minutes left never stretch
 * the tokens, and tokens left never hide minutes running out.
 *
 * @param days - Daily totals covering at least those days.
 * @param balances - Net balance per resource, or nothing while loading.
 * @param now - The current instant.
 * @returns One entry per resource used, tokens first.
 */
export function resourceBurnStats(days: Array<UsageDayTotal & WithResources>, balances: Record<string, number> | null | undefined, now: Date): ResourceBurn[] {
	const out: ResourceBurn[] = [];
	for (const resource of dayResources(days)) {
		const stats = burnStats(days, balances?.[resource] ?? 0, now, resource);
		if (stats) out.push({ resource, ...stats });
	}
	return out;
}

/**
 * The burn rate the ledger-fed Spending Velocity shows, from the loaded
 * ledger page: the usage debits of the last {@link BURN_DAYS} days, one rate
 * per resource over the days its debits span (at least one), each against
 * that resource's own balance. Tokens and minutes are never added together.
 *
 * @param entries - The loaded ledger entries.
 * @param balances - Net balance per resource, or nothing while loading.
 * @param now - The current instant (epoch milliseconds).
 * @returns One entry per resource with usage, tokens first.
 */
export function ledgerBurnStats(entries: LedgerUse[], balances: Record<string, number> | null | undefined, now: number): ResourceBurn[] {
	const since = now - BURN_DAYS * DAY_MS;
	const used = new Map<string, { burned: number; earliest: number }>();
	for (const entry of entries) {
		if (entry.type !== 'usage' || entry.amount >= 0 || entry.at < since) continue;
		const held = used.get(entry.resource) ?? { burned: 0, earliest: now };
		held.burned += Math.abs(entry.amount);
		held.earliest = Math.min(held.earliest, entry.at);
		used.set(entry.resource, held);
	}
	const out: ResourceBurn[] = [];
	for (const resource of orderResources(used.keys())) {
		const { burned, earliest } = used.get(resource) ?? { burned: 0, earliest: now };
		const dailyRate = burned / Math.max((now - earliest) / DAY_MS, 1);
		const daysRemaining = dailyRate > 0 ? Math.max(balances?.[resource] ?? 0, 0) / dailyRate : null;
		out.push({ resource, dailyRate, burned, daysRemaining, low: daysRemaining !== null && daysRemaining < LOW_BALANCE_DAYS });
	}
	return out;
}

/**
 * The low-capacity warning: names each resource that runs out within
 * {@link LOW_BALANCE_DAYS} at its own rate.
 *
 * @param burns - The rates, one per resource.
 * @param labels - Labels per resource from the balance reply, if any.
 * @returns The warning, or null when nothing runs low.
 */
export function lowBalanceNotice(burns: ResourceBurn[], labels?: Record<string, string> | null): string | null {
	const low = burns.filter((burn) => burn.low).map((burn) => resourceUnit(burn.resource, labels));
	if (!low.length) return null;
	return `Based on your current usage velocity, you will be running out of ${joinWords(low)} soon. We suggest you upgrade your current plan or purchase more capacity to ensure uninterrupted service.`;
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

/** One resource used past its own balance. */
export interface OwedResource {
	/** The resource. */
	resource: string;
	/** Units used past the balance (whole tokens, rounded up, as {@link owedTokens}). */
	owed: number;
}

/**
 * Every resource used past its own balance, tokens first: each is owed in
 * its own units.
 *
 * @param balances - Net balance per resource, or nothing while loading.
 * @returns One entry per overspent resource; empty when none is.
 */
export function owedResources(balances: Record<string, number> | null | undefined): OwedResource[] {
	if (!balances) return [];
	return orderResources(Object.keys(balances))
		.filter((resource) => balances[resource] < 0)
		.map((resource) => ({ resource, owed: resource === TOKEN_RESOURCE ? owedTokens(balances) : -balances[resource] }));
}

/**
 * The used-past-the-balance warning on the Billing pane, naming each
 * resource owed in its own units.
 *
 * @param owed - The overspent resources (at least one).
 * @param labels - Labels per resource from the balance reply, if any.
 * @returns The sentences.
 */
export function owedText(owed: OwedResource[], labels?: Record<string, string> | null): string {
	const what = joinWords(owed.map((entry) => formatResourceAmount(entry.resource, entry.owed, labels)));
	// Each resource is paid back by a purchase of that resource.
	const pays = owed.length > 1 ? 'Your next purchase of each pays for what was used of it first' : 'Your next purchase pays for them first';
	return `You have used ${what} more than you had. They were used by agents that were already running when your balance reached zero. ${pays}, and the rest is yours to use.`;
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
	/** Tokens added (positive) or used (negative); null when the line moves none. */
	tokens: number | null;
	/**
	 * Amount added (positive) or used (negative) per resource, tokens
	 * included. Each other resource also rides in its own
	 * {@link resourceField} (null where the line moves none of it).
	 */
	amounts: Record<string, number>;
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
 * A history line's amount per resource, signed as the grid shows it: the
 * server sends what usage used as a plain amount, so a usage line (or a
 * month of usage) shows it as used, negative, whatever its sign; a payment
 * or a grant keeps its own (positive: added).
 *
 * @param item - The history line.
 * @returns Amount per resource; empty when the line moves none.
 */
export function historyAmounts(item: HistoryItem & WithResources): Record<string, number> {
	const amounts = resourceAmounts(item);
	if (item.kind !== 'usage' && item.rollupKind !== 'usage') return amounts;
	const used: Record<string, number> = {};
	for (const [resource, amount] of Object.entries(amounts)) used[resource] = amount ? -Math.abs(amount) : 0;
	return used;
}

/**
 * Turns history lines into grid rows, keeping the server's order (newest
 * first, rollups of old months after the detail). A line's per-resource
 * amounts are read when the server sends them, else its tokens.
 *
 * @param items - Lines loaded so far.
 * @returns One display row per line.
 */
export function historyRows(items: Array<HistoryItem & WithResources>): HistoryRow[] {
	const amounts = items.map((item) => historyAmounts(item));
	const extras = extraResources(amounts);
	return items.map((item, index) => {
		const rollup = item.kind === 'rollup';
		return {
			id: `${index}:${item.kind}:${item.date ?? item.period ?? ''}`,
			// A rollup has no date of its own: it is named by its month.
			when: rollup || !item.date ? (item.period ? periodLabel(item.period) : '--') : item.date,
			rollup,
			type: historyTypeOf(item),
			description: rollup && item.count ? `${item.description} (${formatCount(item.count)} records)` : item.description,
			tokens: amounts[index][TOKEN_RESOURCE] ?? null,
			amounts: amounts[index],
			...resourceFields(amounts[index], extras, null),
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
