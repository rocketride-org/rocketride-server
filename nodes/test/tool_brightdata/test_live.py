# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Live test for tool_brightdata: one search and one fetch against Bright Data.

Skipped unless all three variables are set, so it never runs in CI without a
key. It spends two Bright Data credits.

    ROCKETRIDE_BRIGHTDATA_API_KEY        the API key
    ROCKETRIDE_BRIGHTDATA_UNLOCKER_ZONE  name of a Web Unlocker API zone
    ROCKETRIDE_BRIGHTDATA_SERP_ZONE      name of a SERP API zone

A passing search test confirms ``brd_json=1`` works in the search URL together
with ``format: json`` and ``data_format: parsed``.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest
import requests

API_KEY = os.environ.get('ROCKETRIDE_BRIGHTDATA_API_KEY', '').strip()
UNLOCKER_ZONE = os.environ.get('ROCKETRIDE_BRIGHTDATA_UNLOCKER_ZONE', '').strip()
SERP_ZONE = os.environ.get('ROCKETRIDE_BRIGHTDATA_SERP_ZONE', '').strip()

pytestmark = pytest.mark.skipif(
    not (API_KEY and UNLOCKER_ZONE and SERP_ZONE),
    reason='ROCKETRIDE_BRIGHTDATA_API_KEY, _UNLOCKER_ZONE and _SERP_ZONE must be set',
)

_CLIENT = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_brightdata' / 'brightdata_client.py'


def _client():
    # The client has no engine dependencies, so it loads standalone.
    spec = importlib.util.spec_from_file_location('brightdata_client_live', _CLIENT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_google_search_returns_parsed_results():
    bd = _client()
    url = bd.build_search_url('google', 'pizza', num=5, country='us', language='en')
    resp = bd.request(
        session=requests.Session(),
        api_key=API_KEY,
        zone=SERP_ZONE,
        url=url,
        response_format='json',
        data_format='parsed',
        country='us',
    )
    results = bd.map_results(bd.parse_search_body(resp.text), 5)
    assert results, 'no parsed results came back'
    assert all(r['url'].startswith('http') and r['title'] for r in results)


def test_fetch_returns_markdown_for_a_public_page():
    bd = _client()
    resp = bd.request(
        session=requests.Session(),
        api_key=API_KEY,
        zone=UNLOCKER_ZONE,
        url='https://example.com/',
        data_format='markdown',
    )
    body = resp.text
    assert 'Example Domain' in body
    assert '<h1>' not in body, 'got HTML, not markdown'
