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
Billing API namespace for the RocketRide Python SDK.

Provides typed methods for managing subscriptions, Stripe checkout
sessions, billing portal access, and compute credit wallets via DAP
commands over the existing WebSocket connection.

Usage:
    details = await client.billing.get_details(org_id)
    plans = await client.billing.get_product_prices(app_id)
    balance = await client.billing.get_credit_balance(org_id)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .types.billing import (
    AppPrice,
    BillingDetail,
    BillingHistoryPage,
    CreditBalance,
    CreditPack,
    EarningsResult,
    Payout,
    PromoRedemption,
    PromoValidation,
    PublicationShares,
    PublicationUsage,
    SubscribeResult,
    TokenLot,
    TransactionsResult,
    UsageDayResult,
    UsageDaysResult,
    UsageGroupBy,
    UsageRollup,
    UsageRow,
)

if TYPE_CHECKING:
    from .client import RocketRideClient


class BillingApi:
    """
    Billing and subscription namespace on RocketRideClient.

    Accessed via ``client.billing`` -- not instantiated directly. All methods
    delegate to the parent client's ``call()`` method which handles envelope
    construction, sending, error detection, and tracing.
    """

    def __init__(self, client: RocketRideClient) -> None:
        """
        Bind this namespace to its parent client.

        Args:
            client: The RocketRideClient instance that owns this namespace.
        """
        self._client = client

    # =========================================================================
    # SUBSCRIPTION OPERATIONS
    # =========================================================================

    async def get_details(self, org_id: str) -> list[BillingDetail]:
        """
        Fetch the per-app subscription details for the given org.

        Args:
            org_id: Organisation UUID whose subscriptions to load.

        Returns:
            Array of BillingDetail rows (one per subscribed app).
        """
        body = await self._client.call('rrext_account_billing', subcommand='list', orgId=org_id)
        return body.get('subscriptions', [])

    async def get_product_prices(self, app_id: str) -> list[AppPrice]:
        """
        Fetch the active subscription plans (prices) for an app.

        Plans are returned sorted month-first, year-second, formatted for
        display in the checkout plan picker. The server resolves the app's
        Stripe product internally and calls ``stripe.Price.list()`` so pricing
        changes in the Stripe dashboard are reflected immediately.

        Args:
            app_id: App identifier ("rocketride.platform" for RocketRide's own plans).

        Returns:
            Array of AppPrice rows from the local database.
        """
        body = await self._client.call('rrext_account_billing', subcommand='prices', appId=app_id)
        return body.get('plans', [])

    async def create_checkout_session(
        self,
        org_id: str,
        app_id: str,
        price_id: str,
        promotion_code: str | None = None,
    ) -> SubscribeResult:
        """
        Create a Stripe subscription and return the Stripe Elements client_secret.

        The returned ``clientSecret`` is passed to ``stripe.confirmPayment()`` to
        complete the checkout without a browser redirect to Stripe.

        ``clientSecret`` is None when the first invoice is $0 (e.g. a 100%-off
        promotion code) — the subscription is already active and no payment
        step is needed.

        ``intentType`` says what the secret confirms: ``'payment'``, or
        ``'setup'`` for a plan with a free trial, where the card is saved and
        nothing is charged yet (``stripe.confirmSetup()``). ``trialDays`` is
        the plan's trial length (0 for none); with a trial and a card already
        on file ``clientSecret`` is None and the trial has started.

        Args:
            org_id: Organisation UUID to subscribe.
            app_id: App being subscribed (e.g. "brandi").
            price_id: Stripe price_* identifier for the plan.
            promotion_code: Optional promo code to apply (validated server-side).

        Returns:
            Dict with ``clientSecret`` (or None), ``subscriptionId``, ``status``,
            ``intentType`` and ``trialDays``.
        """
        kwargs: dict = {
            'subcommand': 'subscribe',
            'orgId': org_id,
            'appId': app_id,
            'priceId': price_id,
        }
        if promotion_code:
            kwargs['promotionCode'] = promotion_code
        return await self._client.call('rrext_account_billing', **kwargs)

    async def confirm_pending(self, org_id: str, app_id: str, subscription_id: str) -> dict:
        """
        Tell the server the checkout was confirmed in the browser, before Stripe's webhook lands.

        The app then shows as pending (or active, or trialing, when Stripe
        already reports that) at once. The server checks with Stripe that the
        subscription belongs to this org and app. Org admins only.

        Args:
            org_id: Organisation UUID that subscribed.
            app_id: App that was subscribed.
            subscription_id: The ``subscriptionId`` :meth:`create_checkout_session` returned.

        Returns:
            Dict with ``status`` as recorded: ``incomplete``, ``active``, ``trialing`` or ``past_due``.
        """
        return await self._client.call(
            'rrext_account_billing',
            subcommand='confirm_pending',
            orgId=org_id,
            appId=app_id,
            subscriptionId=subscription_id,
        )

    async def validate_promo_code(
        self,
        org_id: str,
        code: str,
        price_id: str | None = None,
    ) -> PromoValidation:
        """
        Resolve a promo code without side effects.

        An unknown or expired code returns ``{'valid': False, 'reason': ...}``
        — it never raises. Pass ``price_id`` to also get the discounted
        first-invoice amount for the selected plan.

        Args:
            org_id: Organisation UUID (context only — validation is global).
            code: Customer-facing code string (case-insensitive).
            price_id: Optional plan to compute ``discountedAmountCents`` against.

        Returns:
            Promo validation result.
        """
        kwargs: dict = {
            'subcommand': 'promo_validate',
            'orgId': org_id,
            'code': code,
        }
        if price_id:
            kwargs['priceId'] = price_id
        return await self._client.call('rrext_account_billing', **kwargs)

    async def redeem_promo_code(self, org_id: str, code: str) -> PromoRedemption:
        """
        Redeem a credit-grant (hackathon) code for the caller's org.

        Creates a $0 subscription for the app named in the code's metadata
        (no payment method required) and grants the metadata-defined credits
        immediately. If the org is already subscribed to the app, only the
        credits are granted (``mode: 'credits_only'``). Discount-only codes
        are rejected — those are applied during checkout instead.

        Any authenticated org member may redeem; the server derives the org
        from the caller's own membership.

        Args:
            org_id: Organisation UUID (context only — server uses the caller's org).
            code: Customer-facing code string (case-insensitive).

        Returns:
            Redemption result with mode and granted credits.
        """
        return await self._client.call(
            'rrext_account_billing',
            subcommand='promo_redeem',
            orgId=org_id,
            code=code,
        )

    async def create_portal_session(self, org_id: str, return_url: str) -> dict:
        """
        Create a Stripe Billing Portal session for managing payment methods.

        Args:
            org_id: Organisation UUID whose Stripe customer portal to open.
            return_url: URL to redirect the user back to after portal interaction.

        Returns:
            Dict with ``url`` to redirect the user to.
        """
        return await self._client.call(
            'rrext_account_billing',
            subcommand='portal',
            orgId=org_id,
            returnUrl=return_url,
        )

    async def cancel_subscription(self, org_id: str, app_id: str) -> dict:
        """
        Schedule an app subscription for cancellation at the end of the current period.

        The user retains access until the period ends. The webhook handler will
        update ``cancel_at_period_end`` in the database asynchronously.

        Args:
            org_id: Organisation UUID that owns the subscription.
            app_id: App to cancel (e.g. "brandi").

        Returns:
            Dict with ``canceled: True`` on success.
        """
        return await self._client.call(
            'rrext_account_billing',
            subcommand='cancel',
            orgId=org_id,
            appId=app_id,
        )

    async def upgrade_subscription(
        self,
        org_id: str,
        app_id: str,
        new_price_id: str,
    ) -> dict:
        """
        Upgrade (or downgrade) an existing subscription to a different plan.

        The server swaps the Stripe subscription item to the new price and
        handles proration automatically. The local database row is updated
        before the response is returned.

        Args:
            org_id: Organisation UUID that owns the subscription.
            app_id: App whose plan is changing.
            new_price_id: Stripe price_* identifier for the target plan.

        Returns:
            Dict with ``status``, ``subscriptionId``, ``newPriceId``,
            ``planNickname``, ``unitAmount``, ``billingInterval``.
        """
        return await self._client.call(
            'rrext_account_billing',
            subcommand='upgrade',
            orgId=org_id,
            appId=app_id,
            newPriceId=new_price_id,
        )

    # =========================================================================
    # TOP-UP PURCHASE
    # =========================================================================

    async def purchase_topup(self, org_id: str, price_id: str) -> dict:
        """
        Purchase a top-up pack by charging the customer's card on file.

        On success, credits are applied to the ledger immediately.

        Args:
            org_id: Organisation UUID.
            price_id: Stripe price_* identifier for the top-up plan.

        Returns:
            Dict with ``status`` ('succeeded' or 'requires_action') and
            optionally ``clientSecret`` for 3DS.
        """
        return await self._client.call(
            'rrext_account_billing',
            subcommand='purchase_topup',
            orgId=org_id,
            priceId=price_id,
        )

    # =========================================================================
    # COMPUTE CREDITS WALLET
    # =========================================================================

    async def get_credit_balance(self, org_id: str) -> CreditBalance:
        """
        Read the org's compute credit balance.

        The balance lives in a Redis-backed wallet on the engine side; this
        call is cheap and safe to poll (~1 req/s is fine for a live widget).

        Args:
            org_id: Organisation UUID to query.

        Returns:
            The credit balance with lifetime stats.
        """
        return await self._client.call(
            'rrext_account_billing',
            subcommand='credits_balance',
            orgId=org_id,
        )

    async def list_credit_packs(self) -> list[CreditPack]:
        """
        Load the purchasable credit packs from the Stripe catalog.

        Sourced from the Terraform ``credit_packs`` map so operators
        can add/edit packs without a frontend deploy. Call once on modal mount.

        Returns:
            Array of credit pack pricing rows.
        """
        body = await self._client.call('rrext_account_billing', subcommand='credits_packs')
        return body.get('packs', [])

    # =========================================================================
    # TRANSACTIONS & USAGE
    # =========================================================================

    async def get_transactions(
        self,
        org_id: str,
        scope: str | None = None,
        scope_id: str | None = None,
        page: int | None = None,
        page_size: int | None = None,
        since: str | None = None,
        sort: list[dict] | None = None,
        filters: dict | None = None,
        search: str | None = None,
    ) -> TransactionsResult:
        """
        Fetch paginated transaction detail from the credit ledger.

        Sort / filters / search follow the platform list-API convention:
        sorters name camelCase row keys; filter values are a string
        (type-driven match) or a list (set membership), with
        ``field__gte`` / ``field__lte`` string entries for ranges; search
        matches case-insensitively across the ledger's string columns.
        Unknown keys are dropped server-side, and the caller's org/scope
        restriction always applies first.

        Args:
            org_id: Organisation UUID.
            scope: ``org``, ``team``, or ``user``; not sent when None (the
                server's default is ``org``).
            scope_id: Team or user ID when scope is not ``org``.
            page: 1-based page number; not sent when None (server default: 1).
            page_size: Rows per page, max 100; not sent when None (server
                default: 50).
            since: ISO datetime string -- only return rows at or after this time.
            sort: ``[{'field': wire key, 'dir': 'asc'|'desc'}]`` or None.
            filters: ``{wire key: str | list}`` per the list convention.
            search: Free-text term over the ledger's string columns.

        Returns:
            Paginated transaction result.
        """
        kwargs: dict = {
            'subcommand': 'transactions',
            'orgId': org_id,
        }
        # Send only what the caller set; the server owns the defaults
        optional = {'scope': scope, 'page': page, 'pageSize': page_size}
        kwargs.update({key: value for key, value in optional.items() if value is not None})
        if scope_id:
            kwargs['scopeId'] = scope_id
        if since:
            kwargs['since'] = since
        if sort:
            kwargs['sort'] = sort
        if filters:
            kwargs['filters'] = filters
        if search:
            kwargs['search'] = search
        return await self._client.call('rrext_account_billing', **kwargs)

    async def get_transaction_distinct(self, org_id: str, field: str) -> list:
        """
        Fetch distinct values of one ledger column (org-scoped server-side)
        for checklist-style filters.

        Args:
            org_id: Organisation UUID.
            field: camelCase wire key (e.g. ``type``, ``resource``).

        Returns:
            Sorted distinct values ([] for unknown/excluded fields).
        """
        body = await self._client.call(
            'rrext_account_billing',
            subcommand='transactions_distinct',
            orgId=org_id,
            field=field,
        )
        return body.get('values', []) if isinstance(body, dict) else []

    async def get_usage_by_user(self, org_id: str) -> list[UsageRollup]:
        """
        Fetch per-user consumption rollup for an org.

        Args:
            org_id: Organisation UUID.

        Returns:
            List of usage rollup rows ordered by total consumption descending.
        """
        body = await self._client.call('rrext_account_billing', subcommand='usage_by_user', orgId=org_id)
        return body.get('usage', [])

    async def get_usage_by_team(self, org_id: str) -> list[UsageRollup]:
        """
        Fetch per-team consumption rollup for an org.

        Args:
            org_id: Organisation UUID.

        Returns:
            List of usage rollup rows ordered by total consumption descending.
        """
        body = await self._client.call('rrext_account_billing', subcommand='usage_by_team', orgId=org_id)
        return body.get('usage', [])

    async def get_usage_by_publication(
        self, org_id: str, since: str | None = None, until: str | None = None
    ) -> list[PublicationUsage]:
        """
        Fetch the org's own named-pipe usage grouped by the publication that served it.

        Groups by pipe, rung, answering team and version. Only the org's rows
        are read, so a publisher never sees other orgs' calls.

        Args:
            org_id: Organisation UUID.
            since: ISO datetime — the first UTC day counted.
            until: ISO datetime — the first UTC day not counted.

        Returns:
            One row per publication, ordered by total consumption descending.
        """
        kwargs: dict = {'subcommand': 'usage_by_publication', 'orgId': org_id}
        if since:
            kwargs['since'] = since
        if until:
            kwargs['until'] = until
        body = await self._client.call('rrext_account_billing', **kwargs)
        return body.get('usage', [])

    # =========================================================================
    # TOKEN LOTS, USAGE BY DAY AND MONTH, HISTORY
    # =========================================================================

    async def get_lots(self, org_id: str, resource: str | None = None) -> list[TokenLot]:
        """
        Fetch the org's token lots.

        The open lots come first, in the order they are used (``order`` 1 is
        used next), then the ones used up or expired in the last 180 days.
        Any org member may read them.

        Args:
            org_id: Organisation UUID.
            resource: Only this resource (e.g. "tokens"); every resource when omitted.

        Returns:
            The lots.
        """
        kwargs: dict = {'subcommand': 'lots', 'orgId': org_id}
        if resource:
            kwargs['resource'] = resource
        body = await self._client.call('rrext_account_billing', **kwargs)
        return body.get('lots', [])

    async def get_usage_day(self, org_id: str, day: str, group_by: UsageGroupBy) -> UsageDayResult:
        """
        Fetch one UTC day of the org's usage, grouped, biggest token use first.

        A day older than the detail window (180 days) answers no rows and
        ``detailUntil``, the oldest day kept. Org admins only.

        Args:
            org_id: Organisation UUID.
            day: The day, 'YYYY-MM-DD' (UTC).
            group_by: 'user', 'team', 'subject' (the publication), 'app', or 'detail'
                (one row per user, team, publication and app).

        Returns:
            The day, its totals and its rows.
        """
        return await self._client.call(
            'rrext_account_billing', subcommand='usage_day', orgId=org_id, day=day, groupBy=group_by
        )

    async def get_usage_days(self, org_id: str, since: str, until: str) -> UsageDaysResult:
        """
        Fetch the org's daily usage totals over a range of UTC days, oldest first.

        Days with no usage are absent. Org admins only.

        Args:
            org_id: Organisation UUID.
            since: First day, 'YYYY-MM-DD' (inclusive).
            until: The day after the last one, 'YYYY-MM-DD' (exclusive).

        Returns:
            The days, and ``detailUntil`` when the range starts before the detail window.
        """
        return await self._client.call(
            'rrext_account_billing', subcommand='usage_days', orgId=org_id, since=since, until=until
        )

    async def get_usage_month(
        self, org_id: str, period_from: int, period_to: int, group_by: UsageGroupBy
    ) -> list[UsageRow]:
        """
        Fetch the org's usage per month and group over a range of months, newest month first.

        Monthly totals are kept without limit. Org admins only.

        Args:
            org_id: Organisation UUID.
            period_from: First month, YYYYMM (inclusive; 0 includes usage from before the
                billing cutover). Sent as ``from``.
            period_to: Last month, YYYYMM (inclusive). Sent as ``to``.
            group_by: 'user', 'team', 'subject', 'app' or 'detail'.

        Returns:
            One row per month and group.
        """
        # ``from`` is a Python keyword, so the wire names go through a dict.
        kwargs: dict = {
            'subcommand': 'usage_month',
            'orgId': org_id,
            'from': period_from,
            'to': period_to,
            'groupBy': group_by,
        }
        body = await self._client.call('rrext_account_billing', **kwargs)
        return body.get('rows', [])

    async def get_history(self, org_id: str, cursor: str | None = None, limit: int | None = None) -> BillingHistoryPage:
        """
        Fetch one page of the org's billing history, newest first.

        Payments, token grants and days of usage for the last 180 days, then
        one ``rollup`` line per kind per month before that. Org admins only.

        Args:
            org_id: Organisation UUID.
            cursor: The ``next`` of the previous page; the first page when omitted.
            limit: Lines per page (default 50, at most 200).

        Returns:
            The page's lines, and ``next`` when there are more.
        """
        kwargs: dict = {'subcommand': 'history', 'orgId': org_id}
        if cursor:
            kwargs['cursor'] = cursor
        if limit is not None:
            kwargs['limit'] = limit
        return await self._client.call('rrext_account_billing', **kwargs)

    # =========================================================================
    # PUBLISHER: EARNINGS, PAYOUTS, SHARES
    # =========================================================================

    async def get_earnings(self, org_id: str, period_from: int, period_to: int) -> EarningsResult:
        """
        Fetch what the org earned as a publisher over a range of months.

        One row per published name, kind (usage or subscription) and month,
        with where each stands (accruing, held, payable, paid) and its pay
        date. Rows never name who paid. The totals are all-time for the org.
        Org admins only.

        Args:
            org_id: The publisher's organisation UUID.
            period_from: First month, YYYYMM (inclusive). Sent as ``from``.
            period_to: Last month, YYYYMM (inclusive). Sent as ``to``.

        Returns:
            The rows and the totals.
        """
        # ``from`` is a Python keyword, so the wire names go through a dict.
        kwargs: dict = {'subcommand': 'earnings', 'orgId': org_id, 'from': period_from, 'to': period_to}
        return await self._client.call('rrext_account_billing', **kwargs)

    async def get_payouts(self, org_id: str) -> list[Payout]:
        """
        Fetch the org's payouts as a publisher, newest month first. Org admins only.

        Args:
            org_id: The publisher's organisation UUID.

        Returns:
            The payouts.
        """
        body = await self._client.call('rrext_account_billing', subcommand='payouts', orgId=org_id)
        return body.get('payouts', [])

    async def get_shares(self, app_id: str) -> PublicationShares:
        """
        Fetch the revenue shares in force for a name the caller's org publishes (read-only).

        Any member of the publisher org may read them.

        Args:
            app_id: Registry name (an app id, or a pipe's ``developerId.pipeId``).

        Returns:
            The usage share and the subscription share, in percent.
        """
        return await self._client.call('rrext_account_billing', subcommand='shares', appId=app_id)

    # =========================================================================
    # CREDIT PACK CHECKOUT
    # =========================================================================

    async def create_credit_checkout(
        self,
        org_id: str,
        pack_id: str,
        return_url: str,
    ) -> dict:
        """
        Create a one-off Stripe Checkout session for a credit pack purchase.

        The frontend redirects the user to Stripe-hosted checkout; on success
        Stripe redirects back to the app, and the ``checkout.session.completed``
        webhook increments the wallet server-side.

        Args:
            org_id: Organisation UUID that the credits belong to.
            pack_id: Pack key returned by :meth:`list_credit_packs`.
            return_url: Where Stripe sends the user after payment.

        Returns:
            Dict with the Stripe checkout ``url``.
        """
        return await self._client.call(
            'rrext_account_billing',
            subcommand='credits_checkout',
            orgId=org_id,
            packId=pack_id,
            returnUrl=return_url,
        )

    async def create_topup_checkout(
        self,
        org_id: str,
        price_id: str,
        return_url: str,
    ) -> dict:
        """
        Start a hosted Stripe Checkout session for a token top-up pack, named by its Stripe price id.

        Unlike :meth:`purchase_topup` it needs no card on file and no
        subscription: the buyer pays in Checkout and is sent back to
        ``return_url``; the tokens are credited when Stripe confirms the
        payment. Org admins only.

        Args:
            org_id: Organisation UUID that the tokens belong to.
            price_id: Stripe price_* identifier of the top-up pack.
            return_url: Where Stripe sends the buyer after payment.

        Returns:
            Dict with the Stripe checkout ``url``.
        """
        return await self._client.call(
            'rrext_account_billing',
            subcommand='credits_checkout',
            orgId=org_id,
            priceId=price_id,
            returnUrl=return_url,
        )
