# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
``post_with_retry`` / ``get_with_retry`` with a ``client``: the egress proxy's httpx client.

A node that reaches its provider through the egress proxy passes the
``httpx.Client`` that ``ai.egress.client.http_client`` builds on its
connection. These tests send through such a client on an
``httpx.MockTransport`` (the stand-in upstream) and check the policy the
requests path has: four attempts, retrying 429, 5xx, timeouts and connection
errors, giving up after the fourth with the last error, never retrying
another 4xx; each attempt sent with the caller's timeout (httpx's
``extensions['timeout']``); and the request carrying the proxy's hooks. One
test pins that without a client the requests path sends exactly what it
always sent.
"""

from __future__ import annotations


import ai.common.utils.http_retry as hr
from ai.common.utils import get_with_retry, post_with_retry


# =============================================================================
# Without a client: requests, as always
# =============================================================================


def test_without_a_client_requests_is_sent_exactly_what_it_always_was(monkeypatch):
    sent = []

    class _Ok:
        status_code = 200

        def raise_for_status(self):
            pass

    def fake(url, **kwargs):
        sent.append((url, kwargs))
        return _Ok()

    monkeypatch.setattr(hr.requests, 'post', fake)
    monkeypatch.setattr(hr.requests, 'get', fake)
    post_with_retry('https://api.example.com/search', headers={'h': '1'}, json={'q': 1}, base_delay=0)
    get_with_retry('https://api.example.com/status', headers={'h': '1'}, params={'p': 2}, timeout=7, base_delay=0)

    assert sent == [
        (
            'https://api.example.com/search',
            {'headers': {'h': '1'}, 'json': {'q': 1}, 'data': None, 'files': None, 'timeout': 30},
        ),
        ('https://api.example.com/status', {'headers': {'h': '1'}, 'params': {'p': 2}, 'timeout': 7}),
    ]
