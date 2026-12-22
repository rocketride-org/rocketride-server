# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Billing Type Definitions for the RocketRide Python SDK.

Data shapes for subscription management, compute credits, and Stripe
integration. These mirror the server's DAP response shapes and the
TypeScript SDK's ``types/billing.ts`` definitions.

Types Defined:
    BillingDetail: Per-app subscription detail row.
    StripePlan: Stripe plan/price row for a given product.
    CreditBalance: Current credit balance for an org's compute wallet.
    CreditPack: Per-pack pricing row for the credit top-up modal.
    PromoValidation: Result of resolving a promo code.
    PromoRedemption: Result of redeeming a credit-grant code.
"""

from typing import Literal

# TypedDict comes with NotRequired: on Python 3.10, typing's TypedDict takes typing_extensions' NotRequired as required
from typing_extensions import NotRequired, TypedDict


# =============================================================================
# SUBSCRIPTION TYPES
# =============================================================================


class BillingDetail(TypedDict):
    """
    Per-app subscription detail row returned by the ``rrext_account_billing``
    ``list`` subcommand. One row per subscribed app.

    Attributes:
        appId: App identifier matching AppManifestEntry.appId (e.g. "rocketride.brandy").
        appName: Human-readable app name resolved server-side (falls back to appId
            when the app registry has no row).
        stripeSubscriptionId: Stripe sub_* subscription identifier.
        stripePriceId: Stripe price_* for the subscribed plan.
        status: One of: active, trialing, past_due, canceled.
        planNickname: Human-readable plan name from Stripe price (e.g. "Pro Monthly"), or None.
        unitAmount: Price in USD cents for the subscribed plan, or None.
        billingInterval: Billing interval ("month" or "year"), or None.
        currentPeriodStart: ISO 8601 datetime when the current billing period started, or None.
        currentPeriodEnd: ISO 8601 datetime when the current billing period ends, or None.
        cancelAtPeriodEnd: True when the user has requested cancellation at period end.
        credits: Credit grants config from Stripe price metadata, or None.
        labels: Display templates for credit resource types, or None. (This is the
            actual wire key; the type previously declared ``creditLabels``, which
            never matched what the server sends.)
    """

    appId: str
    appName: str
    stripeSubscriptionId: str
    stripePriceId: str
    status: str
    planNickname: str | None
    unitAmount: int | None
    billingInterval: str | None
    currentPeriodStart: str | None
    currentPeriodEnd: str | None
    cancelAtPeriodEnd: bool
    credits: dict[str, dict[str, int]] | None
    labels: dict[str, str] | None


class PlanAction(TypedDict):
    """
    Alternative click action for a plan card. Plans without an action
    proceed to Stripe checkout. Plans with an action navigate the user
    elsewhere (e.g. GitHub repo for free tier, mailto for enterprise).

    Attributes:
        type: ``link`` opens a URL, ``mailto`` opens email compose.
        url: Target URL (for ``link``) or email address (for ``mailto``).
        subject: Optional email subject line (only for ``mailto``).
        label: Button label shown on the card (e.g. "Get started", "Contact us").
    """

    type: Literal['link', 'mailto']
    url: str
    subject: NotRequired[str]
    label: str


class AppPrice(TypedDict):
    """
    App pricing tier row from the ``app_prices`` table.

    Returned by the ``prices`` subcommand. Used in the checkout plan picker.

    Attributes:
        id: Internal price UUID.
        appId: App identifier.
        stripePriceId: Stripe price_* identifier.
        nickname: Human-readable tier label (e.g. "Starter", "Pro").
        amountCents: Price in smallest currency unit (e.g. cents for USD).
        currency: ISO 4217 currency code.
        interval: Billing interval: "month", "year", or "one_time".
        metadata: Full plan metadata (description, action, order, kind, credits, etc.).
        isActive: Whether the price is active.
        createdAt: ISO 8601 creation timestamp, or None.
    """

    id: str
    appId: str
    stripePriceId: str
    nickname: str
    amountCents: int
    currency: str
    interval: Literal['month', 'year', 'one_time', '']
    metadata: NotRequired[dict | None]
    isActive: bool
    createdAt: str | None


# Backward compatibility alias
StripePlan = AppPrice


# =============================================================================
# COMPUTE CREDITS TYPES
# =============================================================================


class CreditBalance(TypedDict):
    """
    Net credit balance for an organisation, grouped by resource.

    Returned by the ``credits_balance`` subcommand. Balance is computed from
    ``SUM(amount) GROUP BY resource`` on the credit ledger.

    Attributes:
        balances: Net balance per resource type (positive = remaining, negative = overspent).
        labels: Human-readable display templates per resource type, from Stripe
            price metadata. Supports ``{amount}`` substitution. Falls back to
            the raw resource key when a label is not configured.
    """

    balances: dict[str, float]
    labels: dict[str, str]


class CreditPack(TypedDict):
    """
    Per-pack pricing row for the credit top-up modal.

    Mirrors the output of the Terraform ``credit_packs`` map so operators
    can add/edit packs without a frontend deploy.

    Attributes:
        packId: Terraform key ("small", "medium", "large").
        priceId: Stripe price_* identifier for the one-off pack.
        usdCents: Cost of the pack in USD cents.
        credits: Credits added to the wallet on successful purchase.
        nickname: Human-readable label, e.g. "55k credits (10% bonus)".
    """

    packId: str
    priceId: str
    usdCents: int
    credits: int
    nickname: str


# =============================================================================
# PROMO CODE TYPES
# =============================================================================


class PromoValidation(TypedDict):
    """
    Result of resolving a promo code via the ``promo_validate`` subcommand.

    ``valid: False`` carries a human-readable ``reason``. A grant/hackathon
    code is recognisable by ``appId`` + ``creditsGranted``; a discount-only
    code has neither and applies to whichever plan is selected at checkout.

    Attributes:
        valid: Whether the code resolved to an active Stripe promotion code.
        reason: Human-readable failure reason when ``valid`` is False.
        code: Canonical code string as stored in Stripe.
        promotionCodeId: Stripe promo_* identifier (informational).
        description: Human-readable description, e.g. "25% off for 3 months".
        percentOff: Percentage discount (e.g. 25 or 100), if percent-based.
        amountOffCents: Fixed discount in cents, if amount-based.
        currency: ISO currency for ``amountOffCents``.
        duration: Coupon duration: 'once' | 'repeating' | 'forever'.
        durationInMonths: Months the discount repeats for.
        creditsGranted: Credits granted on redemption ({resource: amount}).
        appId: Target app for a grant code.
        amountCents: List price in cents of the plan passed as priceId.
        discountedAmountCents: First-invoice price in cents after the discount.
    """

    valid: bool
    reason: NotRequired[str]
    code: NotRequired[str]
    promotionCodeId: NotRequired[str]
    description: NotRequired[str]
    percentOff: NotRequired[float | None]
    amountOffCents: NotRequired[int | None]
    currency: NotRequired[str | None]
    duration: NotRequired[str | None]
    durationInMonths: NotRequired[int | None]
    creditsGranted: NotRequired[dict[str, float] | None]
    appId: NotRequired[str | None]
    amountCents: NotRequired[int]
    discountedAmountCents: NotRequired[int]


class PromoRedemption(TypedDict):
    """
    Result of redeeming a credit-grant code via the ``promo_redeem`` subcommand.

    Attributes:
        redeemed: True when the redemption succeeded.
        mode: 'subscribed' = new $0 subscription created;
            'credits_only' = org was already subscribed.
        appId: App the code targets.
        status: Subscription status after redemption (e.g. 'active').
        credits: Credits granted ({resource: amount}).
    """

    redeemed: bool
    mode: Literal['subscribed', 'credits_only']
    appId: str
    status: NotRequired[str]
    credits: dict[str, float]


# =============================================================================
# TRANSACTION TYPES
# =============================================================================


class LedgerTransaction(TypedDict):
    """
    A single ledger transaction row returned by the ``transactions`` subcommand.

    Attributes:
        id: Auto-increment row ID.
        type: Transaction type (purchase, usage, credit, refund, etc.).
        resource: Resource type (e.g. cpu_utilization, gpu_memory, tokens).
        amount: Signed amount (positive for credits, negative for debits).
        idempotencyKey: Namespaced dedup key.
        userId: User who triggered the transaction, or None.
        userName: Display name of that user resolved server-side
            (coalesce of display name and email), or None when unattributed.
        teamId: Team context, or None.
        teamName: Name of that team resolved server-side, or None.
        context: Human-readable audit context, or None.
        createdAt: ISO 8601 creation timestamp, or None.
    """

    id: int
    type: str
    resource: str
    amount: float
    idempotencyKey: str
    userId: str | None
    userName: str | None
    teamId: str | None
    teamName: str | None
    context: dict | None
    createdAt: str | None


class TransactionsResult(TypedDict):
    """
    Paginated result from the ``transactions`` subcommand.

    Attributes:
        transactions: Transaction rows for the current page.
        total: Total matching rows (for pagination).
        page: Current page number (1-based).
        pageSize: Rows per page.
    """

    transactions: list[LedgerTransaction]
    total: int
    page: int
    pageSize: int


class UsageRollup(TypedDict):
    """
    Per-user or per-team consumption rollup row.

    Returned by ``usage_by_user`` / ``usage_by_team`` subcommands.

    Attributes:
        id: User or team ID (or '__none__' for unattributed).
        name: Display name resolved server-side (user display name / email
            coalesce, or team name), or None when unresolved.
        credits: Consumption per resource type (absolute values).
    """

    id: str
    name: str | None
    credits: dict[str, float]


class PublicationUsage(TypedDict):
    """
    One publication's share of the org's own named-pipe usage.

    Returned by the ``usage_by_publication`` subcommand. Computed from the
    VIEWER's org rows only: the org's calls through each publication, never
    other orgs' calls to it.

    Attributes:
        pipe: Published pipe name, ``developerId.pipeId``.
        rung: Rung that answered: ``me``, ``team``, ``org`` or ``public``. A
            pipeline a person sent answers on ``me``.
        team: Answering team (the publication's audience slot), or None when
            no publication answered (a pipeline a person sent).
        teamName: Display name of the answering team when it is one of the
            org's own teams, else None.
        version: Artifact version that answered, or None when no publication
            answered (a pipeline a person sent).
        requestCount: Requests served in the period.
        credits: Consumption per resource type (absolute values).
    """

    pipe: str
    rung: str
    team: str | None
    teamName: str | None
    version: int | None
    requestCount: int
    credits: dict[str, float]


class SubscribeResult(TypedDict):
    """
    Result of the ``subscribe`` subcommand: what the browser must confirm with Stripe, if anything.

    Attributes:
        clientSecret: Stripe client secret to confirm, or None when nothing is left
            to confirm ($0 first invoice, or a trial with a card on file).
        subscriptionId: Stripe sub_* identifier of the subscription created.
        status: Subscription status as Stripe reports it (e.g. incomplete, active, trialing).
        intentType: What ``clientSecret`` confirms: 'payment', or 'setup' (a free
            trial: the card is saved, nothing is charged yet); None when there is no secret.
        trialDays: The plan's free-trial length in days (0 = no trial).
    """

    clientSecret: str | None
    subscriptionId: str
    status: str
    intentType: NotRequired[Literal['payment', 'setup'] | None]
    trialDays: NotRequired[int]


# =============================================================================
# TOKEN LOTS, USAGE BY DAY AND MONTH, HISTORY
# =============================================================================

#: How usage is grouped: by one fact, or 'detail' for one row per user, team, publication and app together.
UsageGroupBy = Literal['user', 'team', 'subject', 'app', 'detail']


class TokenLot(TypedDict):
    """
    One lot of an org, returned by the ``lots`` subcommand.

    Tokens, and every other resource, are granted in lots and used in a fixed
    order. A lot holds ONE resource, so its amounts are ``units`` of that
    resource (tokens only when ``resource`` is "tokens").

    Attributes:
        id: Lot id.
        grantedAt: ISO 8601 datetime (UTC) the lot was granted.
        source: Where it came from: topup, allowance, promo, trial, bootstrap or opening.
        resource: Resource the lot holds (e.g. "tokens", "video").
        units: Units of the resource granted.
        remaining: Units left (0 for a lot that is used up or expired).
        paidCents: What was paid for the lot, in cents (its share of the payment); None for a free lot.
        expiresAt: ISO 8601 datetime (UTC) the lot expires, or None.
        order: Position in the order of use within its resource (1 = used next);
            None for a lot no longer open.
    """

    id: int
    grantedAt: str | None
    source: str
    resource: str
    units: float
    remaining: float
    paidCents: int | None
    expiresAt: str | None
    order: int | None


class UsageRow(TypedDict):
    """
    One group of an org's usage, returned by ``usage_day`` and ``usage_month``.

    Grouped by one fact, the row carries that fact's id (``userId``,
    ``teamId``, ``subject`` or ``appId``), absent for the usage that has none.
    Grouped by ``detail``, it carries all four ids (None when the usage has
    none) and their labels, and ``key`` is the four ids joined by ``|``.

    Attributes:
        period: YYYYMM month of the row (``usage_month`` only).
        key: The group's key: its id, ``__none__`` for usage with none, or the
            four ids joined by ``|`` for ``detail``.
        label: Display name of the group (the user's, for ``detail``).
        userId: The user, when grouped by user or by ``detail``.
        userLabel: Display name of the user (``detail`` only).
        teamId: The team, when grouped by team or by ``detail``.
        teamLabel: Display name of the team (``detail`` only).
        subject: Registry name of the publication that served.
        subjectLabel: Display name of the publication (``detail`` only).
        appId: The app the run was made for.
        appLabel: Display name of the app (``detail`` only).
        requests: Requests in the group.
        tokens: Tokens used (the ``tokens`` resource).
        resources: Amount used per resource, every resource of the group.
    """

    period: NotRequired[int]
    key: str
    label: str
    userId: NotRequired[str | None]
    userLabel: NotRequired[str]
    teamId: NotRequired[str | None]
    teamLabel: NotRequired[str]
    subject: NotRequired[str | None]
    subjectLabel: NotRequired[str]
    appId: NotRequired[str | None]
    appLabel: NotRequired[str]
    requests: int
    tokens: float
    resources: dict[str, float]


class UsageTotal(TypedDict):
    """
    The totals of one day of usage.

    Attributes:
        tokens: Tokens used (the ``tokens`` resource).
        requests: Requests.
    """

    tokens: float
    requests: int


class UsageDayResult(TypedDict):
    """
    One UTC day of an org's usage, returned by ``usage_day``.

    Attributes:
        day: The day asked, 'YYYY-MM-DD' (UTC).
        total: The day's totals.
        rows: The groups, biggest token use first.
        detailUntil: The oldest day usage is kept for by day; present only
            when the day asked is older (the rows are then empty).
    """

    day: str
    total: UsageTotal
    rows: list[UsageRow]
    detailUntil: NotRequired[str]


class UsageDayTotal(TypedDict):
    """
    One day's total of an org's usage, in ``usage_days``.

    Attributes:
        day: 'YYYY-MM-DD' (UTC).
        tokens: Tokens used (the ``tokens`` resource).
        requests: Requests that day.
        resources: Amount used per resource.
    """

    day: str
    tokens: float
    requests: int
    resources: dict[str, float]


class UsageDaysResult(TypedDict):
    """
    An org's daily usage totals, returned by ``usage_days``.

    Attributes:
        days: One entry per day with usage, oldest first.
        detailUntil: The oldest day usage is kept for by day; present only
            when the range asked starts before it.
    """

    days: list[UsageDayTotal]
    detailUntil: NotRequired[str]


class BillingHistoryItem(TypedDict):
    """
    One line of an org's billing history, returned by ``history``.

    A payment, a grant of tokens, a day of usage, or, for months older than
    the detail window, a ``rollup`` of one of the three for one month.

    Attributes:
        id: Stable id of the line: ``payment:<id>``, ``lot:<id>``,
            ``usage:<day>`` or ``rollup:<kind>:<period>``.
        kind: payment, grant, usage or rollup.
        rollupKind: What a rollup line rolls up: payment, grant or usage.
        date: ISO 8601 datetime, or 'YYYY-MM-DD' for a day of usage (absent on a rollup).
        period: YYYYMM month of a rollup (0 = usage carried from before the billing cutover).
        description: Human-readable line.
        count: Requests of a day of usage; payments, grants or requests a rollup covers.
        tokens: Tokens granted or used (the ``tokens`` resource).
        amountCents: Amount charged, in cents (payments and their rollups).
        status: Payment status: paid, refunded, partial_refund, disputed, dispute_lost.
    """

    id: str
    kind: Literal['payment', 'grant', 'usage', 'rollup']
    rollupKind: NotRequired[Literal['payment', 'grant', 'usage']]
    date: NotRequired[str]
    period: NotRequired[int]
    description: str
    count: NotRequired[int]
    tokens: NotRequired[float]
    amountCents: NotRequired[int]
    status: NotRequired[str]


class BillingHistoryPage(TypedDict):
    """
    One page of ``history``, newest first.

    Attributes:
        items: The lines of the page.
        next: Cursor of the next page; absent on the last.
    """

    items: list[BillingHistoryItem]
    next: NotRequired[str]


# =============================================================================
# PUBLISHER TYPES: EARNINGS, PAYOUTS, SHARES
# =============================================================================


class EarningsRow(TypedDict):
    """
    What a publisher org earned through one published name in one month.

    Returned by ``earnings``. Rows never name who paid.

    Attributes:
        period: YYYYMM month.
        subject: Registry name of the publication or app ('' = usage through no publication).
        label: Display name of the publication or app.
        kind: usage (through the name) or subscription (to it).
        isApp: True when the name is an app.
        requests: Requests served (usage), or payments received (subscription).
        units: Units used through the name, every resource added up.
        valueCents: Net value earned on, in cents (fractions of a cent on usage rows).
        sharePct: The publisher's share applied, 0-100.
        earnedCents: Earned, in cents (fractions of a cent on usage rows).
        reversedCents: Taken back by refunds and disputes, in cents.
        state: accruing, held, payable or paid.
        payDate: 'YYYY-MM-DD' the month's earnings are due: 30 days after the month ends.
    """

    period: int
    subject: str
    label: str
    kind: Literal['usage', 'subscription']
    isApp: bool
    requests: int
    units: float
    valueCents: float
    sharePct: int
    earnedCents: float
    reversedCents: float
    state: Literal['accruing', 'held', 'payable', 'paid']
    payDate: str


class EarningsTotals(TypedDict):
    """
    A publisher org's all-time earnings totals, in whole cents.

    Attributes:
        earnedCents: Earned, net of what was taken back.
        paidCents: Already paid out.
        owedCents: earnedCents - paidCents.
    """

    earnedCents: int
    paidCents: int
    owedCents: int


class EarningsResult(TypedDict):
    """
    Result of ``earnings``.

    Attributes:
        rows: One row per published name, kind and month of the range asked, newest month first.
        totals: The org's all-time totals.
    """

    rows: list[EarningsRow]
    totals: EarningsTotals


class Payout(TypedDict):
    """
    One monthly payout to a publisher org, returned by ``payouts``.

    Attributes:
        id: Payout id.
        period: YYYYMM month of the earnings paid.
        subscriptionCents: Subscription earnings of the month, in cents.
        usageCents: Usage earnings of the month, in cents.
        carriedCents: Carried in from earlier months, in cents (negative after a refund).
        amountCents: What the payout pays, in cents.
        status: draft, approved, sent, failed or held.
        payDate: 'YYYY-MM-DD' the payout is due.
        transferId: Stripe transfer id, once the payout was sent.
    """

    id: int
    period: int
    subscriptionCents: int
    usageCents: int
    carriedCents: int
    amountCents: int
    status: Literal['draft', 'approved', 'sent', 'failed', 'held']
    payDate: str
    transferId: NotRequired[str]


class PublicationShares(TypedDict):
    """
    The revenue shares in force for a published name, returned by ``shares``.

    Attributes:
        appId: Registry name.
        usageSharePct: Publisher share of the net value of usage through the name, 0-100.
        developerSharePct: Publisher share of net subscription revenue, 0-100.
    """

    appId: str
    usageSharePct: int
    developerSharePct: int


class CatalogCost(TypedDict):
    """
    What 1,000 requests through a published name used in the last full month.

    Carried as ``costPer1k`` by catalog entries that have enough use to show it.

    Attributes:
        tokens: Tokens per 1,000 requests.
        cents: Those tokens at the floor price of a token, in cents.
        period: YYYYMM month the figure is from.
    """

    tokens: float
    cents: int
    period: int
