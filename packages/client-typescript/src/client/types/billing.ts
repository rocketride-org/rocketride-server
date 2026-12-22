/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Billing type definitions for the RocketRide TypeScript SDK.
 *
 * Data shapes for subscription management, compute credits, and Stripe
 * integration. These mirror the server's DAP response shapes without
 * importing any platform-specific modules.
 */

// =============================================================================
// SUBSCRIPTION TYPES
// =============================================================================

/**
 * Per-app subscription detail row returned by the `rrext_account_billing`
 * `list` subcommand. One row per subscribed app.
 */
export interface BillingDetail {
	/** App identifier matching AppManifestEntry.id (e.g. "brandi"). */
	appId: string;

	/** Resolved app display name (e.g. "Pipe Builder"). */
	appName?: string;

	/** Stripe sub_* subscription identifier. */
	stripeSubscriptionId: string;

	/** Stripe price_* for the subscribed plan. */
	stripePriceId: string;

	/** One of: active, trialing, past_due, canceled. */
	status: string;

	/** Human-readable plan name from Stripe price nickname (e.g. "Pro Monthly"), or null. */
	planNickname: string | null;

	/** Price in USD cents for the subscribed plan, or null. */
	unitAmount: number | null;

	/** Billing interval: "month" or "year", or null. */
	billingInterval: string | null;

	/** ISO 8601 datetime when the current billing period started, or null. */
	currentPeriodStart: string | null;

	/** ISO 8601 datetime when the current billing period ends, or null. */
	currentPeriodEnd: string | null;

	/** True when the user has requested cancellation at period end. */
	cancelAtPeriodEnd: boolean;

	/** Credit grants config from Stripe price metadata, or null. */
	credits: { initial?: Record<string, number>; recurring?: Record<string, number> } | null;

	/** Display templates for credit resource types (e.g. ``{amount} minutes of Audio``), or null. */
	labels: Record<string, string> | null;
}

/**
 * Alternative click action for a plan card. Plans without an action
 * proceed to Stripe checkout. Plans with an action navigate the user
 * elsewhere (e.g. GitHub repo for free tier, mailto for enterprise).
 */
export interface PlanAction {
	/** ``link`` opens a URL, ``mailto`` opens email compose. */
	type: 'link' | 'mailto';

	/** Target URL (for ``link``) or email address (for ``mailto``). */
	url: string;

	/** Optional email subject line (only for ``mailto``). */
	subject?: string;

	/** Button label shown on the card (e.g. "Get started", "Contact us"). */
	label: string;
}

/**
 * App pricing tier row from the ``app_prices`` table.
 * Returned by the ``prices`` subcommand. Used in the checkout plan picker.
 */
export interface AppPrice {
	/** Internal price UUID. */
	id: string;

	/** App identifier. */
	appId: string;

	/** Stripe price_* identifier. */
	stripePriceId: string;

	/** Human-readable tier label (e.g. "Starter", "Pro", "3,700 tokens"). */
	nickname: string;

	/** Price in smallest currency unit (e.g. cents for USD). */
	amountCents: number;

	/** ISO 4217 currency code. */
	currency: string;

	/** Billing interval: "month", "year", or "one_time". */
	interval: 'month' | 'year' | 'one_time' | '';

	/** Full plan metadata from the app manifest (description, action, order, kind, credits, labels, seats, features, etc.). */
	metadata?: Record<string, any> | null;

	/** Whether the price is active. */
	isActive: boolean;

	/** ISO 8601 creation timestamp. */
	createdAt: string | null;
}

/** @deprecated Use {@link AppPrice} instead. */
export type StripePlan = AppPrice;

// =============================================================================
// COMPUTE CREDITS TYPES
// =============================================================================

/**
 * Net credit balance for an organisation, grouped by resource.
 * Returned by the `credits_balance` subcommand.
 *
 * Balance is computed from ``SUM(amount) GROUP BY resource`` on the credit
 * ledger.  Positive = net credit remaining, negative = overspent.
 */
export interface CreditBalance {
	/** Net balance per resource type (positive = remaining, negative = overspent). */
	balances: Record<string, number>;

	/** Total credits granted (purchased/credited) per resource. */
	granted: Record<string, number>;

	/** Total credits consumed (debited) per resource. */
	consumed: Record<string, number>;

	/**
	 * Human-readable display templates per resource type, from Stripe price metadata.
	 * Supports ``{amount}`` substitution (e.g. ``"{amount} minutes of Audio"``).
	 * Falls back to the raw resource key when a label is not configured.
	 */
	labels: Record<string, string>;
}

// =============================================================================
// TRANSACTION TYPES
// =============================================================================

/**
 * A single ledger transaction row returned by the `transactions` subcommand.
 */
export interface LedgerTransaction {
	/** Auto-increment row ID. */
	id: number;

	/** Transaction type: purchase, usage, credit, refund, etc. */
	type: string;

	/** Resource type (e.g. cpu_utilization, gpu_memory, tokens). */
	resource: string;

	/** Signed amount: positive for credits, negative for debits. */
	amount: number;

	/** Namespaced idempotency key (e.g. task:abc123:cpu_utilization, stripe:cs_xxx:tokens). */
	idempotencyKey: string;

	/** User who triggered the transaction, or null for system events. */
	userId: string | null;

	/** Resolved display name of the triggering user, or null. */
	userName?: string | null;

	/** Team context, or null. */
	teamId: string | null;

	/** Resolved display name of the team context, or null. */
	teamName?: string | null;

	/** Human-readable context (pipeline name, source, pack_id, etc.). */
	context: Record<string, any> | null;

	/** Line-item detail (e.g. gpu_memory, cpu_utilization). */
	description: string | null;

	/** ISO 8601 creation timestamp. */
	createdAt: string | null;
}

/**
 * Paginated result from the `transactions` subcommand.
 */
export interface TransactionsResult {
	/** Transaction rows for the current page. */
	transactions: LedgerTransaction[];

	/** Total matching rows (for pagination). */
	total: number;

	/** Current page number (1-based). */
	page: number;

	/** Rows per page. */
	pageSize: number;
}

/**
 * Per-user or per-team consumption rollup row returned by usage_by_user / usage_by_team.
 */
export interface UsageRollup {
	/** User or team ID (or '__none__' for unattributed). */
	id: string;

	/** Resolved display name of the user or team, or null when unresolvable. */
	name?: string | null;

	/** Consumption per resource type (absolute values — always positive). */
	credits: Record<string, number>;
}

/**
 * One publication's share of the org's own named-pipe usage, returned by
 * usage_by_publication. Computed from the VIEWER's org rows only: the org's
 * calls through each publication, never other orgs' calls to it.
 */
export interface PublicationUsage {
	/** Published pipe name, `developerId.pipeId`. */
	pipe: string;

	/** Rung that answered: `me`, `team`, `org` or `public`. A pipeline a person sent answers on `me`. */
	rung: string;

	/** Answering team (the publication's audience slot), or null when no publication answered (a pipeline a person sent). */
	team: string | null;

	/** Display name of the answering team when it is one of the org's own teams, else null. */
	teamName: string | null;

	/** Artifact version that answered, or null when no publication answered (a pipeline a person sent). */
	version: number | null;

	/** Requests served in the period. */
	requestCount: number;

	/** Consumption per resource type (absolute values — always positive). */
	credits: Record<string, number>;
}

/**
 * Result of the `subscribe` subcommand: what the browser must confirm with
 * Stripe, if anything, to finish the checkout.
 */
export interface SubscribeResult {
	/** Stripe client secret to confirm, or null when nothing is left to confirm ($0 first invoice, or a trial with a card on file). */
	clientSecret: string | null;

	/** Stripe sub_* identifier of the subscription created. */
	subscriptionId: string;

	/** Subscription status as Stripe reports it (e.g. incomplete, active, trialing). */
	status: string;

	/** What `clientSecret` confirms: a payment, or (for a free trial) the setup of the card; null when there is no secret. */
	intentType?: 'payment' | 'setup' | null;

	/** The plan's free-trial length in days (0 = no trial). */
	trialDays?: number;
}

// =============================================================================
// TOKEN LOTS, USAGE BY DAY AND MONTH, HISTORY
// =============================================================================

/**
 * One lot of an org, returned by the `lots` subcommand. Tokens, and every
 * other resource, are granted in lots and used in a fixed order: `order` says
 * which is used next. A lot holds ONE resource, so its amounts are `units` of
 * that resource (tokens only when `resource` is "tokens").
 */
export interface TokenLot {
	/** Lot id. */
	id: number;

	/** ISO 8601 datetime (UTC) the lot was granted. */
	grantedAt: string | null;

	/** Where the lot came from. */
	source: 'topup' | 'allowance' | 'promo' | 'trial' | 'bootstrap' | 'opening';

	/** Resource the lot holds (e.g. "tokens", "video"). */
	resource: string;

	/** Units of the resource granted. */
	units: number;

	/** Units left (0 for a lot that is used up or expired). */
	remaining: number;

	/** What was paid for the lot, in cents (its share of the payment); null for a free lot. */
	paidCents: number | null;

	/** ISO 8601 datetime (UTC) the lot expires, or null when it does not. */
	expiresAt: string | null;

	/** Position in the order of use within its resource (1 = used next); null for a lot no longer open. */
	order: number | null;
}

/** How usage is grouped: by one fact, or `detail` for one row per user, team, publication and app together. */
export type UsageGroupBy = 'user' | 'team' | 'subject' | 'app' | 'detail';

/**
 * One group of an org's usage, returned by `usage_day` and `usage_month`.
 *
 * Grouped by one fact, the row carries that fact's id (`userId`, `teamId`,
 * `subject` or `appId`), absent for the usage that has none. Grouped by
 * `detail`, it carries all four ids (null when the usage has none) and their
 * labels, and `key` is the four ids joined by `|`.
 */
export interface UsageRow {
	/** YYYYMM month of the row (`usage_month` only). */
	period?: number;

	/** The group's key: its id, `__none__` for usage with none, or the four ids joined by `|` for `detail`. */
	key: string;

	/** Display name of the group (the user's, for `detail`). */
	label: string;

	/** The user, when grouped by user or by `detail`. */
	userId?: string | null;

	/** Display name of the user (`detail` only). */
	userLabel?: string;

	/** The team, when grouped by team or by `detail`. */
	teamId?: string | null;

	/** Display name of the team (`detail` only). */
	teamLabel?: string;

	/** Registry name of the publication that served, when grouped by subject or by `detail`. */
	subject?: string | null;

	/** Display name of the publication (`detail` only). */
	subjectLabel?: string;

	/** The app the run was made for, when grouped by app or by `detail`. */
	appId?: string | null;

	/** Display name of the app (`detail` only). */
	appLabel?: string;

	/** Requests in the group. */
	requests: number;

	/** Tokens used (the `tokens` resource). */
	tokens: number;

	/** Amount used per resource, every resource of the group. */
	resources: Record<string, number>;
}

/**
 * One UTC day of an org's usage, returned by `usage_day`. A day older than
 * the detail window (180 days) has no rows and carries `detailUntil`.
 */
export interface UsageDayResult {
	/** The day asked, 'YYYY-MM-DD' (UTC). */
	day: string;

	/** The day's totals. */
	total: { tokens: number; requests: number };

	/** The groups, biggest token use first. */
	rows: UsageRow[];

	/** The oldest day usage is kept for by day; present only when the day asked is older. */
	detailUntil?: string;
}

/** One day's total of an org's usage, in `usage_days`. */
export interface UsageDayTotal {
	/** 'YYYY-MM-DD' (UTC). */
	day: string;

	/** Tokens used (the `tokens` resource). */
	tokens: number;

	/** Requests that day. */
	requests: number;

	/** Amount used per resource. */
	resources: Record<string, number>;
}

/**
 * An org's daily usage totals, returned by `usage_days`: oldest day first,
 * days with no usage absent.
 */
export interface UsageDaysResult {
	/** One entry per day with usage. */
	days: UsageDayTotal[];

	/** The oldest day usage is kept for by day; present only when the range asked starts before it. */
	detailUntil?: string;
}

/**
 * One line of an org's billing history, returned by `history`: a payment, a
 * grant of tokens, a day of usage, or, for months older than the detail
 * window, a `rollup` of one of the three for one month.
 */
export interface BillingHistoryItem {
	/** Stable id of the line: `payment:<id>`, `lot:<id>`, `usage:<day>` or `rollup:<kind>:<period>`. */
	id: string;

	/** What the line is. */
	kind: 'payment' | 'grant' | 'usage' | 'rollup';

	/** What a `rollup` line rolls up. */
	rollupKind?: 'payment' | 'grant' | 'usage';

	/** ISO 8601 datetime, or 'YYYY-MM-DD' for a day of usage (absent on a rollup). */
	date?: string;

	/** YYYYMM month of a rollup (0 = usage carried from before the billing cutover). */
	period?: number;

	/** Human-readable line. */
	description: string;

	/** Requests of a day of usage; payments, grants or requests a rollup covers. */
	count?: number;

	/** Tokens granted or used (the `tokens` resource). */
	tokens?: number;

	/** Amount charged, in cents (payments and their rollups). */
	amountCents?: number;

	/** Payment status: paid, refunded, partial_refund, disputed, dispute_lost. */
	status?: string;
}

/** One page of `history`, newest first. */
export interface BillingHistoryPage {
	/** The lines of the page. */
	items: BillingHistoryItem[];

	/** Cursor of the next page; absent on the last. */
	next?: string;
}

// =============================================================================
// PUBLISHER TYPES: EARNINGS, PAYOUTS, SHARES
// =============================================================================

/**
 * What a publisher org earned through one published name in one month,
 * returned by `earnings`. Rows never name who paid.
 */
export interface EarningsRow {
	/** YYYYMM month. */
	period: number;

	/** Registry name of the publication or app ('' = usage through no publication). */
	subject: string;

	/** Display name of the publication or app. */
	label: string;

	/** What earned: usage through the name, or subscriptions to it. */
	kind: 'usage' | 'subscription';

	/** True when the name is an app. */
	isApp: boolean;

	/** Requests served (usage), or payments received (subscription). */
	requests: number;

	/** Units used through the name, every resource added up. */
	units: number;

	/** Net value earned on, in cents (fractions of a cent on usage rows). */
	valueCents: number;

	/** The publisher's share applied, 0-100. */
	sharePct: number;

	/** Earned, in cents (fractions of a cent on usage rows). */
	earnedCents: number;

	/** Taken back by refunds and disputes, in cents. */
	reversedCents: number;

	/** Where the month's earnings stand. */
	state: 'accruing' | 'held' | 'payable' | 'paid';

	/** 'YYYY-MM-DD' the month's earnings are due: 30 days after the month ends. */
	payDate: string;
}

/** Result of `earnings`: the rows of the months asked, and the org's all-time totals in whole cents. */
export interface EarningsResult {
	/** One row per published name, kind and month, newest month first. */
	rows: EarningsRow[];

	/** ALL TIME for the org, in cents: earned (net of what was taken back), already paid, and owed (earned - paid). */
	totals: { earnedCents: number; paidCents: number; owedCents: number };
}

/** One monthly payout to a publisher org, returned by `payouts`. */
export interface Payout {
	/** Payout id. */
	id: number;

	/** YYYYMM month of the earnings paid. */
	period: number;

	/** Subscription earnings of the month, in cents. */
	subscriptionCents: number;

	/** Usage earnings of the month, in cents. */
	usageCents: number;

	/** Carried in from earlier months, in cents (negative after a refund). */
	carriedCents: number;

	/** What the payout pays, in cents. */
	amountCents: number;

	/** Where the payout stands. */
	status: 'draft' | 'approved' | 'sent' | 'failed' | 'held';

	/** 'YYYY-MM-DD' the payout is due. */
	payDate: string;

	/** Stripe transfer id, once the payout was sent. */
	transferId?: string;
}

/** The revenue shares in force for a published name, returned by `shares`. */
export interface PublicationShares {
	/** Registry name. */
	appId: string;

	/** Publisher share of the net value of usage through the name, 0-100. */
	usageSharePct: number;

	/** Publisher share of net subscription revenue, 0-100. */
	developerSharePct: number;
}

/**
 * What 1,000 requests through a published name used in the last full month,
 * carried as `costPer1k` by catalog entries that have enough use to show it.
 */
export interface CatalogCost {
	/** Tokens per 1,000 requests. */
	tokens: number;

	/** Those tokens at the floor price of a token, in cents. */
	cents: number;

	/** YYYYMM month the figure is from. */
	period: number;
}

/**
 * Result of resolving a promo code via `promo_validate`.
 *
 * `valid: false` carries a human-readable `reason`. A grant/hackathon code
 * is recognisable by `appId` + `creditsGranted`; a discount-only code has
 * neither and applies to whichever plan is selected at checkout.
 */
export interface PromoValidation {
	/** Whether the code resolved to an active Stripe promotion code. */
	valid: boolean;

	/** Human-readable failure reason when `valid` is false. */
	reason?: string;

	/** Canonical code string as stored in Stripe. */
	code?: string;

	/** Stripe promo_* identifier (informational — never sent back). */
	promotionCodeId?: string;

	/** Human-readable description, e.g. "25% off for 3 months". */
	description?: string;

	/** Percentage discount (e.g. 25 or 100), if percent-based. */
	percentOff?: number | null;

	/** Fixed discount in cents, if amount-based. */
	amountOffCents?: number | null;

	/** ISO currency for `amountOffCents`. */
	currency?: string | null;

	/** Coupon duration: 'once' | 'repeating' | 'forever'. */
	duration?: string | null;

	/** Months the discount repeats for (duration === 'repeating'). */
	durationInMonths?: number | null;

	/** Credits granted on redemption ({resource: amount}) — grant codes only. */
	creditsGranted?: Record<string, number> | null;

	/** Target app for a grant code (e.g. "rocketride.platform"). */
	appId?: string | null;

	/** List price in cents of the plan passed as priceId (if any). */
	amountCents?: number;

	/** First-invoice price in cents after the discount (if priceId given). */
	discountedAmountCents?: number;
}

/**
 * Result of redeeming a credit-grant code via `promo_redeem`.
 */
export interface PromoRedemption {
	/** True when the redemption succeeded. */
	redeemed: boolean;

	/** 'subscribed' = new $0 subscription created; 'credits_only' = org was already subscribed. */
	mode: 'subscribed' | 'credits_only';

	/** App the code targets. */
	appId: string;

	/** Subscription status after redemption (e.g. 'active'). */
	status?: string;

	/** Credits granted ({resource: amount}). */
	credits: Record<string, number>;
}

/**
 * Per-pack pricing row for the credit top-up modal.
 * Mirrors the output of the Terraform `credit_packs` map so operators
 * can add/edit packs without a frontend deploy.
 */
export interface CreditPack {
	/** Terraform key ("small", "medium", "large"). */
	packId: string;

	/** Stripe price_* identifier for the one-off pack. */
	priceId: string;

	/** Cost of the pack in USD cents. */
	usdCents: number;

	/** Credits added to the wallet on successful purchase. */
	credits: number;

	/** Human-readable label, e.g. "55k credits (10% bonus)". */
	nickname: string;
}
