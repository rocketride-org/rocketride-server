# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Live staging tests for tool_workos.

Gated on ``ROCKETRIDE_WORKOS_API_KEY`` and ``ROCKETRIDE_WORKOS_CLIENT_ID``
(WorkOS staging is free and isolated from production). Optional env vars
``ROCKETRIDE_WORKOS_TEST_ORG_ID``, ``ROCKETRIDE_WORKOS_TEST_USER_ID``,
``ROCKETRIDE_WORKOS_TEST_EMAIL``, and ``ROCKETRIDE_WORKOS_TEST_DIRECTORY_ID``
exercise the resource-specific lookups against seeded staging records.
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import httpx
import pytest

_NODES_SRC = Path(__file__).resolve().parents[2] / 'src'
if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))

_API_KEY = os.environ.get('ROCKETRIDE_WORKOS_API_KEY', '').strip()
_CLIENT_ID = os.environ.get('ROCKETRIDE_WORKOS_CLIENT_ID', '').strip()

pytestmark = pytest.mark.skipif(
    not (_API_KEY and _CLIENT_ID),
    reason='Set ROCKETRIDE_WORKOS_API_KEY and ROCKETRIDE_WORKOS_CLIENT_ID to run WorkOS live staging tests.',
)


@pytest.fixture
def live_client():
    wc = importlib.import_module('nodes.tool_workos.workos_client')
    env = wc.detect_environment(_API_KEY)
    if env != 'staging':
        pytest.fail(
            f'Refusing to run staging suite with non-staging API key (detected environment: {env!r}). '
            'Use a WorkOS staging key prefixed with sk_test_.'
        )
    http_client = httpx.Client(
        base_url=wc.WORKOS_API_BASE,
        headers={'Authorization': f'Bearer {_API_KEY}'},
    )
    client = wc.WorkOSClient(
        client=http_client,
        environment=env,
        client_id=_CLIENT_ID,
    )
    try:
        yield client
    finally:
        http_client.close()


def test_live_check_connection(live_client):
    res = live_client.check_connection()
    assert res['ok'] is True
    assert res['environment'] == 'staging'


def test_live_organizations_list(live_client):
    res = live_client.organizations_list(limit=5)
    assert isinstance(res['organizations'], list)


def test_live_users_search(live_client):
    res = live_client.users_search(email=os.environ.get('ROCKETRIDE_WORKOS_TEST_EMAIL') or None, limit=5)
    assert isinstance(res['users'], list)


def test_live_user_get_and_memberships(live_client):
    user_id = os.environ.get('ROCKETRIDE_WORKOS_TEST_USER_ID', '').strip()
    if not user_id:
        pytest.skip('ROCKETRIDE_WORKOS_TEST_USER_ID not set')
    user = live_client.user_get(user_id)
    assert user['id'] == user_id
    memberships = live_client.user_memberships(user_id)
    assert isinstance(memberships['memberships'], list)


def test_live_organization_members(live_client):
    org_id = os.environ.get('ROCKETRIDE_WORKOS_TEST_ORG_ID', '').strip()
    if not org_id:
        pytest.skip('ROCKETRIDE_WORKOS_TEST_ORG_ID not set')
    res = live_client.organization_members(org_id, limit=5)
    assert isinstance(res['members'], list)


def test_live_directory_users(live_client):
    directory_id = os.environ.get('ROCKETRIDE_WORKOS_TEST_DIRECTORY_ID', '').strip()
    if not directory_id:
        pytest.skip('ROCKETRIDE_WORKOS_TEST_DIRECTORY_ID not set')
    res = live_client.directory_users(directory_id, limit=5)
    assert isinstance(res['users'], list)


def test_live_sso_connections(live_client):
    org_id = os.environ.get('ROCKETRIDE_WORKOS_TEST_ORG_ID', '').strip() or None
    res = live_client.sso_connections(organization_id=org_id, limit=5)
    assert isinstance(res['connections'], list)
