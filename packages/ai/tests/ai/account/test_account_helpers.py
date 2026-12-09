"""
Unit tests for ``ai/account/report.py``: the ``Reporter`` class.

``LS_REPORT`` toggles real HTTP POSTs; exceptions are swallowed.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from ai.account.report import Reporter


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
