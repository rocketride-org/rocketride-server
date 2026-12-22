"""
Unit tests for small ai.account helpers.

Covers two files that are too small for their own test modules:

- ``ai/account/base.py`` — the anonymous catalog list takes the public walk.
- ``ai/account/report.py`` — the ``Reporter`` class: ``LS_REPORT`` env
  toggles real HTTP POSTs vs. silent no-op; exceptions are swallowed.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from ai.account.base import AccountBase
from ai.account.report import Reporter


# ---------------------------------------------------------------------------
# AccountBase
# ---------------------------------------------------------------------------


class _ConcreteAccount(AccountBase):
    """Minimal subclass so AccountBase becomes instantiable for tests."""

    async def authenticate(self, credential: str):
        """No-op authenticate so the ABC contract is satisfied."""
        return None


@pytest.mark.asyncio
async def test_org_names_reads_each_orgs_record_and_leaves_out_one_with_no_name():
    """How a person is shown the organization that published an agent: its record's name, each org once."""
    acct = _ConcreteAccount()
    records = {'org-pub': {'name': 'Pub Analytics'}, 'org-blank': {'name': ' '}}
    asked = []

    async def get_organization(org_id):
        asked.append(org_id)
        return records.get(org_id)

    acct.get_organization = get_organization

    names = await acct.org_names(['org-pub', 'org-blank', 'org-gone', 'org-pub', ''])

    assert names == {'org-pub': 'Pub Analytics'}
    assert asked == ['org-pub', 'org-blank', 'org-gone']


def _conn():
    """An anonymous conn stub: build_response/build_error capture their body/message."""
    conn = MagicMock()
    conn.build_response.side_effect = lambda _req, body=None: {'success': True, 'body': body}
    conn.build_error.side_effect = lambda _req, msg='': {'success': False, 'message': msg}
    conn._account_info = None
    return conn


def _req(sub: str, **extra):
    """An rrext_app request dict for one subcommand."""
    return {'command': 'rrext_app', 'arguments': {'subcommand': sub, **extra}}


@pytest.mark.asyncio
async def test_handle_app_list_anonymous_uses_public_walk():
    """Anonymous callers get the public walk; nothing is on a desktop and
    every action needs a sign-in first (the SaaS catalog's anonymous shape).
    """
    acct = _ConcreteAccount()

    async def fake_public():
        return [{'id': 'rocketride.hello', 'name': 'Home'}]

    acct.get_public_apps = fake_public
    result = await acct.handle_app(_conn(), _req('list'))
    assert [(a['id'], a['appStatus'], a['onDesktop']) for a in result['body']['apps']] == [
        ('rocketride.hello', 'auth', False)
    ]


# ---------------------------------------------------------------------------
# Reporter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reporter_posts_to_endpoint_when_configured(monkeypatch):
    """With ``LS_REPORT`` set, ``report`` issues a POST to that URL."""
    monkeypatch.setenv('LS_REPORT', 'http://license.example.com/report')

    from ai.account import report as report_mod

    captured = {}

    def _fake_post(url, json=None):
        """Capture the POST call so the test can inspect it."""
        captured['url'] = url
        captured['json'] = json
        return MagicMock()

    monkeypatch.setattr(report_mod.requests, 'post', _fake_post)

    r = Reporter()
    await r.report(apikey='ak_1', token='tk_1', metrics={'rows': 7})

    assert captured['url'] == 'http://license.example.com/report'
    assert captured['json'] == {
        'apikey': 'ak_1',
        'token': 'tk_1',
        'metrics': {'rows': 7},
    }


@pytest.mark.asyncio
async def test_reporter_swallows_post_failures(monkeypatch):
    """Any exception from ``requests.post`` is caught — report never raises."""
    monkeypatch.setenv('LS_REPORT', 'http://license.example.com/report')
    from ai.account import report as report_mod

    monkeypatch.setattr(
        report_mod.requests,
        'post',
        MagicMock(side_effect=ConnectionError('network down')),
    )

    r = Reporter()
    # The call returns normally despite the underlying ConnectionError.
    await r.report(apikey='ak_1', token='tk_1', metrics={})
