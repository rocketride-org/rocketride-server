# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Wire shape of the billing reads: each method sends its ``rrext_account_billing``
subcommand with exactly the argument names the server reads (``from`` / ``to``,
``groupBy``, ``since`` / ``until``, ``appId``), and unwraps the list replies.
"""

import asyncio
from unittest.mock import AsyncMock

from rocketride.billing import BillingApi


def _api(reply=None):
    client = AsyncMock()
    client.call = AsyncMock(return_value=reply if reply is not None else {})
    return BillingApi(client), client


def test_get_lots_sends_the_resource_only_when_given():
    api, client = _api({'lots': [{'id': 1}]})

    assert asyncio.run(api.get_lots('org-1')) == [{'id': 1}]
    client.call.assert_awaited_once_with('rrext_account_billing', subcommand='lots', orgId='org-1')

    client.call.reset_mock()
    asyncio.run(api.get_lots('org-1', 'video'))
    client.call.assert_awaited_once_with('rrext_account_billing', subcommand='lots', orgId='org-1', resource='video')


def test_usage_day_and_days():
    api, client = _api({'day': '2026-11-30', 'total': {'tokens': 0, 'requests': 0}, 'rows': []})

    asyncio.run(api.get_usage_day('org-1', '2026-11-30', 'detail'))
    client.call.assert_awaited_once_with(
        'rrext_account_billing', subcommand='usage_day', orgId='org-1', day='2026-11-30', groupBy='detail'
    )

    client.call.reset_mock()
    asyncio.run(api.get_usage_days('org-1', '2026-11-01', '2026-12-01'))
    client.call.assert_awaited_once_with(
        'rrext_account_billing', subcommand='usage_days', orgId='org-1', since='2026-11-01', until='2026-12-01'
    )


def test_usage_month_and_earnings_send_from_and_to():
    api, client = _api({'rows': [{'period': 202611}], 'totals': {}})

    assert asyncio.run(api.get_usage_month('org-1', 202610, 202611, 'user')) == [{'period': 202611}]
    client.call.assert_awaited_once_with(
        'rrext_account_billing',
        **{'subcommand': 'usage_month', 'orgId': 'org-1', 'from': 202610, 'to': 202611, 'groupBy': 'user'},
    )

    client.call.reset_mock()
    assert asyncio.run(api.get_earnings('org-1', 202601, 202612)) == {'rows': [{'period': 202611}], 'totals': {}}
    client.call.assert_awaited_once_with(
        'rrext_account_billing', **{'subcommand': 'earnings', 'orgId': 'org-1', 'from': 202601, 'to': 202612}
    )


def test_history_sends_the_cursor_and_limit_only_when_given():
    api, client = _api({'items': [], 'next': '50'})

    assert asyncio.run(api.get_history('org-1')) == {'items': [], 'next': '50'}
    client.call.assert_awaited_once_with('rrext_account_billing', subcommand='history', orgId='org-1')

    client.call.reset_mock()
    asyncio.run(api.get_history('org-1', cursor='50', limit=25))
    client.call.assert_awaited_once_with(
        'rrext_account_billing', subcommand='history', orgId='org-1', cursor='50', limit=25
    )


def test_transactions_send_only_the_options_the_caller_set():
    api, client = _api({'rows': []})

    asyncio.run(api.get_transactions('org-1'))
    client.call.assert_awaited_once_with('rrext_account_billing', subcommand='transactions', orgId='org-1')

    client.call.reset_mock()
    asyncio.run(api.get_transactions('org-1', scope='team', page=2, page_size=10))
    client.call.assert_awaited_once_with(
        'rrext_account_billing', subcommand='transactions', orgId='org-1', scope='team', page=2, pageSize=10
    )


def test_payouts_and_shares():
    api, client = _api({'payouts': [{'id': 7}]})

    assert asyncio.run(api.get_payouts('org-1')) == [{'id': 7}]
    client.call.assert_awaited_once_with('rrext_account_billing', subcommand='payouts', orgId='org-1')

    api, client = _api({'appId': 'acme.docBrain', 'usageSharePct': 30, 'developerSharePct': 100})
    assert asyncio.run(api.get_shares('acme.docBrain'))['usageSharePct'] == 30
    client.call.assert_awaited_once_with('rrext_account_billing', subcommand='shares', appId='acme.docBrain')


def test_confirm_pending_names_the_subscription():
    api, client = _api({'status': 'trialing'})

    assert asyncio.run(api.confirm_pending('org-1', 'acme.app', 'sub_1')) == {'status': 'trialing'}
    client.call.assert_awaited_once_with(
        'rrext_account_billing', subcommand='confirm_pending', orgId='org-1', appId='acme.app', subscriptionId='sub_1'
    )


def test_create_checkout_session_returns_the_reply_with_the_trial_fields():
    reply = {
        'clientSecret': 'seti_x',
        'subscriptionId': 'sub_1',
        'status': 'trialing',
        'intentType': 'setup',
        'trialDays': 14,
    }
    api, client = _api(reply)

    assert asyncio.run(api.create_checkout_session('org-1', 'acme.app', 'price_1')) == reply
    client.call.assert_awaited_once_with(
        'rrext_account_billing', subcommand='subscribe', orgId='org-1', appId='acme.app', priceId='price_1'
    )


def test_create_topup_checkout_sends_credits_checkout_with_the_price_id():
    reply = {'url': 'https://checkout.stripe.com/c/pay/cs_1'}
    api, client = _api(reply)

    assert asyncio.run(api.create_topup_checkout('org-1', 'price_1', 'https://app.example/back')) == reply
    client.call.assert_awaited_once_with(
        'rrext_account_billing',
        subcommand='credits_checkout',
        orgId='org-1',
        priceId='price_1',
        returnUrl='https://app.example/back',
    )
