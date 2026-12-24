# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for tool_workos (no network).

Uses ``httpx.MockTransport`` so real ``httpx.Client`` / ``httpx.Response``
objects exercise request building, query parameters, 429 retry/backoff, error
mapping, organization allowlist enforcement, minimal field trimming, cursor
pagination, and read-only refusal.

If the engine's ``rocketlib`` / ``ai.common`` packages are not installed in the
current interpreter, lightweight stubs are installed only for the import block
and removed immediately afterward (mirroring ``test_slack.py``).
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any, List, Tuple
from unittest.mock import MagicMock

import httpx
import pytest

_NODES_SRC = Path(__file__).resolve().parents[2] / 'src'
if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))

TEST_API_KEY_STAGING = 'sk_test_mock_placeholder_not_real'  # gitleaks:allow
TEST_API_KEY_PROD = 'sk_live_mock_placeholder_not_real'  # gitleaks:allow
TEST_CLIENT_ID = 'client_mock_placeholder_not_real'


def _require_str(args, key, *, tool_name=''):
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{tool_name or key}: "{key}" is required')
    return value.strip()


def _sanitize_provider_message(text: str, *, keep_uuids: bool = False) -> str:
    cleaned = ' '.join(str(text or '').split())
    return cleaned[:300]


def _install_stubs() -> List[str]:
    added: List[str] = []

    def _put(name: str, mod: Any) -> None:
        if name not in sys.modules:
            sys.modules[name] = mod
            added.append(name)

    try:
        importlib.import_module('rocketlib')
    except ModuleNotFoundError:
        rl = MagicMock()
        rl.IGlobalBase = object
        rl.IInstanceBase = object
        rl.tool_function = lambda **kwargs: lambda f: f
        _put('rocketlib', rl)

    try:
        importlib.import_module('ai.common.egress_chat')
    except ModuleNotFoundError:
        ec = MagicMock()
        ec.sanitize_provider_message = _sanitize_provider_message
        _put('ai', MagicMock())
        _put('ai.common', MagicMock())
        _put('ai.common.egress_chat', ec)

    try:
        importlib.import_module('ai.common.utils')
    except ModuleNotFoundError:
        utils = MagicMock()
        utils.normalize_tool_input = lambda args, **kw: args if isinstance(args, dict) else {}
        utils.require_str = _require_str
        utils.no_cookies = lambda: httpx.Cookies()
        _put('ai', MagicMock())
        _put('ai.common', MagicMock())
        _put('ai.common.utils', utils)

    return added


_added = _install_stubs()
try:
    wc = importlib.import_module('nodes.tool_workos.workos_client')
    ii = importlib.import_module('nodes.tool_workos.IInstance')
finally:
    for _mod_name in _added:
        sys.modules.pop(_mod_name, None)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_client(
    handler,
    *,
    environment: str = 'staging',
    allowed_orgs=(),
    max_results: int = 25,
    read_only: bool = True,
    sleeps: List[float] | None = None,
) -> Tuple[Any, httpx.Client]:
    """Create a WorkOSClient backed by an ``httpx.MockTransport``."""
    http_client = httpx.Client(
        base_url=wc.WORKOS_API_BASE,
        headers={'Authorization': f'Bearer {TEST_API_KEY_STAGING}'},
        transport=httpx.MockTransport(handler),
    )
    sleep_fn = (lambda s: sleeps.append(s)) if sleeps is not None else (lambda _s: None)
    client = wc.WorkOSClient(
        client=http_client,
        environment=environment,
        client_id=TEST_CLIENT_ID,
        allowed_orgs=frozenset(allowed_orgs),
        max_results=max_results,
        read_only=read_only,
        sleep_fn=sleep_fn,
        jitter_fn=lambda lo, hi: 0.25,
    )
    return client, http_client


def _make_instance(workos_client):
    inst = ii.IInstance.__new__(ii.IInstance)
    glob = MagicMock()
    glob._workos = workos_client
    inst.IGlobal = glob
    return inst


def _sample_user(user_id='user_1', email='alice@acme.test', **extra):
    payload = {
        'object': 'user',
        'id': user_id,
        'email': email,
        'first_name': 'Alice',
        'last_name': 'Smith',
        'email_verified': True,
        'created_at': '2026-01-01T00:00:00.000Z',
        'updated_at': '2026-01-02T00:00:00.000Z',
        # Sensitive / excluded fields
        'metadata': {'secret_tier': 'vip'},
        'profile_picture_url': 'https://cdn.example.test/pic.png',
        'external_id': 'ext_123',
        'locale': 'en-US',
    }
    payload.update(extra)
    return payload


def _sample_org(org_id='org_1', name='Acme Inc.', domains=None):
    return {
        'object': 'organization',
        'id': org_id,
        'name': name,
        'domains': domains
        if domains is not None
        else [
            {
                'object': 'organization_domain',
                'id': 'org_domain_1',
                'domain': 'acme.test',
                'state': 'verified',
                'verification_token': 'tok_should_be_stripped',
            }
        ],
        'metadata': {'internal_note': 'strip me'},
        'stripe_customer_id': 'cus_should_be_stripped',
    }


# ---------------------------------------------------------------------------
# Pure helpers & guardrails
# ---------------------------------------------------------------------------


class TestHelpers:
    @pytest.mark.parametrize(
        'key,expected',
        [
            (TEST_API_KEY_STAGING, 'staging'),
            (TEST_API_KEY_PROD, 'production'),
            ('sk_other_123', 'unknown'),
            ('', 'unknown'),
            ('  sk_test_padded  ', 'staging'),
        ],
    )
    def test_detect_environment(self, key, expected):
        assert wc.detect_environment(key) == expected

    @pytest.mark.parametrize(
        'raw,expected',
        [
            (None, frozenset()),
            ('', frozenset()),
            ('   ', frozenset()),
            ('org_1', frozenset({'org_1'})),
            (' org_1 , org_2 , ,org_3 ', frozenset({'org_1', 'org_2', 'org_3'})),
        ],
    )
    def test_parse_organizations(self, raw, expected):
        assert wc.parse_organizations(raw) == expected

    def test_parse_organizations_rejects_non_string(self):
        with pytest.raises(ValueError, match='comma-separated string'):
            wc.parse_organizations(['org_1'])

    @pytest.mark.parametrize('bad', [',', ', ,', ' , , '])
    def test_parse_organizations_rejects_separator_only_value(self, bad):
        with pytest.raises(ValueError, match='no valid organization IDs'):
            wc.parse_organizations(bad)

    @pytest.mark.parametrize(
        'raw,expected',
        [
            (None, 25),
            (0, 1),
            (-5, 1),
            (10, 10),
            (100, 100),
            (500, 100),
        ],
    )
    def test_clamp_max_results(self, raw, expected):
        assert wc.clamp_max_results(raw) == expected

    @pytest.mark.parametrize('bad', [True, False, '25', 12.5])
    def test_clamp_max_results_rejects_invalid_types(self, bad):
        with pytest.raises(ValueError, match='integer between 1 and 100'):
            wc.clamp_max_results(bad)

    def test_resolve_limit_respects_max_results(self):
        assert wc.resolve_limit(None, 25) == 25
        assert wc.resolve_limit(10, 25) == 10
        assert wc.resolve_limit(80, 25) == 25
        assert wc.resolve_limit(0, 25) == 1
        assert wc.resolve_limit(200, 100) == 100

    def test_resolve_limit_rejects_bool(self):
        with pytest.raises(wc.WorkOSAPIError, match='integer between 1 and 100'):
            wc.resolve_limit(True, 25)

    def test_require_writable_refuses_when_read_only(self):
        with pytest.raises(wc.WorkOSAPIError) as exc_info:
            wc.require_writable(True, 'workos_invitation_send')
        assert exc_info.value.status_code == 403
        assert 'workos.readOnly' in str(exc_info.value)

    def test_require_writable_allows_when_false(self):
        wc.require_writable(False, 'workos_invitation_send')

    def test_validate_credential_value_never_echoes_secret(self):
        with pytest.raises(ValueError, match='missing'):
            wc.validate_credential_value('API key', '   ')
        with pytest.raises(ValueError, match='redacted') as exc_info:
            wc.validate_credential_value('API key', 'prefix-<REDACTED>-secret-value')
        assert 'secret-value' not in str(exc_info.value)

    @pytest.mark.parametrize('bad_id', ['', '   ', '.', '..', 'bad\x00id', 'bad\nid'])
    def test_encode_path_segment_rejects_bad_ids(self, bad_id):
        with pytest.raises(wc.WorkOSAPIError):
            wc._encode_path_segment(bad_id, 'user_id')

    def test_encode_path_segment_escapes_slashes(self):
        assert wc._encode_path_segment('user/with/slash', 'user_id') == 'user%2Fwith%2Fslash'


# ---------------------------------------------------------------------------
# Request layer: retry, backoff, error mapping
# ---------------------------------------------------------------------------


class TestRequestAndErrors:
    def test_429_retries_once_honoring_retry_after_then_succeeds(self):
        calls = 0
        sleeps: List[float] = []

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(429, headers={'Retry-After': '2.5'}, json={'message': 'slow down'})
            return httpx.Response(200, json={'data': []})

        client, http_client = _make_client(handler, sleeps=sleeps)
        try:
            out = client.check_connection()
        finally:
            http_client.close()

        assert out == {'ok': True, 'environment': 'staging'}
        assert calls == 2
        assert sleeps == [2.5]

    def test_429_without_retry_after_uses_jittered_backoff_and_returns_error_after_one_retry(self):
        calls = 0
        sleeps: List[float] = []

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(429, json={'message': 'too many requests'})

        client, http_client = _make_client(handler, sleeps=sleeps)
        inst = _make_instance(client)
        try:
            res = inst.workos_check_connection({})
        finally:
            http_client.close()

        assert res['success'] is False
        assert '429' in res['error']
        assert calls == 2
        assert sleeps == [1.25]

    def test_429_write_max_retries_zero_never_retries(self):
        calls = 0
        sleeps: List[float] = []

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(429, headers={'Retry-After': '5'}, json={'message': 'rate limited'})

        http_client = httpx.Client(base_url=wc.WORKOS_API_BASE, transport=httpx.MockTransport(handler))
        try:
            with pytest.raises(wc.WorkOSAPIError) as exc_info:
                wc.request(
                    'POST',
                    '/user_management/invitations',
                    client=http_client,
                    environment='staging',
                    json_body={'email': 'a@b.test'},
                    max_retries=0,
                    sleep_fn=sleeps.append,
                )
        finally:
            http_client.close()

        assert exc_info.value.status_code == 429
        assert calls == 1
        assert sleeps == []

    def test_401_names_api_key_and_environment(self):
        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={'message': f'bad key {TEST_API_KEY_STAGING}'})

        client, http_client = _make_client(handler, environment='production')
        inst = _make_instance(client)
        try:
            res = inst.workos_check_connection({})
        finally:
            http_client.close()

        assert res['success'] is False
        assert '401' in res['error']
        assert 'API key' in res['error']
        assert 'production' in res['error']
        assert TEST_API_KEY_STAGING not in res['error']

    def test_404_names_environment(self):
        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={'message': 'User not found'})

        client, http_client = _make_client(handler, environment='staging')
        inst = _make_instance(client)
        try:
            res = inst.workos_user_get({'user_id': 'user_missing'})
        finally:
            http_client.close()

        assert res['success'] is False
        assert '404' in res['error']
        assert 'staging' in res['error']

    def test_500_maps_to_error_envelope(self):
        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={'code': 'server_error', 'message': 'internal failure'})

        client, http_client = _make_client(handler)
        inst = _make_instance(client)
        try:
            res = inst.workos_organizations_list({})
        finally:
            http_client.close()

        assert res['success'] is False
        assert '500' in res['error']
        assert 'server_error' in res['error']

    def test_invalid_json_success_maps_to_error_envelope(self):
        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text='<html>oops</html>')

        client, http_client = _make_client(handler)
        inst = _make_instance(client)
        try:
            res = inst.workos_check_connection({})
        finally:
            http_client.close()

        assert res['success'] is False
        assert 'invalid_json_response' in res['error']

    def test_timeout_error_sanitized(self):
        def handler(req: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout('timed out reaching https://api.workos.com/organizations')

        client, http_client = _make_client(handler)
        inst = _make_instance(client)
        try:
            res = inst.workos_check_connection({})
        finally:
            http_client.close()

        assert res['success'] is False
        assert 'timed out' in res['error']
        assert 'https://api.workos.com' not in res['error']

    def test_non_numeric_retry_after_falls_back_to_jitter(self):
        calls = 0
        sleeps: List[float] = []

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(429, headers={'Retry-After': 'Wed, 21 Oct 2026 07:28:00 GMT'})
            return httpx.Response(200, json={'data': []})

        client, http_client = _make_client(handler, sleeps=sleeps)
        try:
            out = client.check_connection()
        finally:
            http_client.close()

        assert out['ok'] is True
        assert sleeps == [1.25]


# ---------------------------------------------------------------------------
# Eight read-only tools: trimming, pagination, params, allowlist
# ---------------------------------------------------------------------------


class TestTools:
    def test_check_connection_requests_limit_one(self):
        seen: List[httpx.Request] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return httpx.Response(200, json={'data': [_sample_org()], 'list_metadata': {'after': None}})

        client, http_client = _make_client(handler, environment='staging')
        inst = _make_instance(client)
        try:
            res = inst.workos_check_connection({})
        finally:
            http_client.close()

        assert res == {'success': True, 'ok': True, 'environment': 'staging'}
        assert seen[0].url.path == '/organizations'
        assert seen[0].url.params['limit'] == '1'

    def test_users_search_trims_fields_and_returns_cursor(self):
        seen: List[httpx.Request] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return httpx.Response(
                200,
                json={
                    'data': [_sample_user()],
                    'list_metadata': {'before': None, 'after': 'cursor_u2'},
                },
            )

        client, http_client = _make_client(handler, max_results=20)
        inst = _make_instance(client)
        try:
            res = inst.workos_users_search({'email': 'alice@acme.test', 'organization_id': 'org_1', 'limit': 50})
        finally:
            http_client.close()

        assert res['success'] is True
        assert res['after'] == 'cursor_u2'
        assert res['users'] == [
            {
                'id': 'user_1',
                'email': 'alice@acme.test',
                'first_name': 'Alice',
                'last_name': 'Smith',
                'email_verified': True,
                'created_at': '2026-01-01T00:00:00.000Z',
            }
        ]
        # Verify stripped PII fields
        assert 'metadata' not in json.dumps(res)
        assert 'profile_picture_url' not in json.dumps(res)
        assert 'updated_at' not in res['users'][0]
        # Limit capped at max_results=20
        assert seen[0].url.path == '/user_management/users'
        assert seen[0].url.params['limit'] == '20'
        assert seen[0].url.params['email'] == 'alice@acme.test'
        assert seen[0].url.params['organization_id'] == 'org_1'

    def test_users_search_without_org_refused_when_allowlist_set(self):
        called = False

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(200, json={'data': []})

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_users_search({'email': 'alice@acme.test'})
        finally:
            http_client.close()

        assert res['success'] is False
        assert 'workos.organizations' in res['error']
        assert not called

    def test_users_search_disallowed_org_refused(self):
        called = False

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(200, json={'data': []})

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_users_search({'organization_id': 'org_other'})
        finally:
            http_client.close()

        assert res['success'] is False
        assert 'allowlist' in res['error']
        assert not called

    def test_user_get_includes_updated_at_and_strips_metadata(self):
        def handler(req: httpx.Request) -> httpx.Response:
            assert req.url.path == '/user_management/users/user_1'
            return httpx.Response(200, json=_sample_user())

        client, http_client = _make_client(handler)
        inst = _make_instance(client)
        try:
            res = inst.workos_user_get({'user_id': 'user_1'})
        finally:
            http_client.close()

        assert res == {
            'success': True,
            'id': 'user_1',
            'email': 'alice@acme.test',
            'first_name': 'Alice',
            'last_name': 'Smith',
            'email_verified': True,
            'created_at': '2026-01-01T00:00:00.000Z',
            'updated_at': '2026-01-02T00:00:00.000Z',
        }

    def test_user_get_with_allowlist_checks_membership(self):
        seen: List[httpx.Request] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            if req.url.path == '/user_management/organization_memberships':
                assert req.url.params['organization_id'] == 'org_allowed'
                assert req.url.params['statuses'] == 'active,inactive,pending'
                return httpx.Response(200, json={'data': [], 'list_metadata': {}})
            raise AssertionError(f'unexpected call to {req.url.path}')

        client, http_client = _make_client(handler, allowed_orgs=['org_allowed'])
        inst = _make_instance(client)
        try:
            res = inst.workos_user_get({'user_id': 'user_outside'})
        finally:
            http_client.close()

        assert res['success'] is False
        assert '404' in res['error']
        assert len(seen) == 1

    def test_user_get_with_large_allowlist_reports_incomplete_when_truncated(self):
        calls = 0

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            assert req.url.path == '/user_management/organization_memberships'
            assert req.url.params['statuses'] == 'active,inactive,pending'
            return httpx.Response(
                200,
                json={
                    'data': [{'organization_id': f'org_unrelated_{calls}', 'status': 'active'}],
                    'list_metadata': {'after': f'cursor_{calls}'},
                },
            )

        large_allowlist = [f'org_allowed_{i}' for i in range(6)]
        client, http_client = _make_client(handler, allowed_orgs=large_allowlist)
        inst = _make_instance(client)
        try:
            res = inst.workos_user_get({'user_id': 'user_many_orgs'})
        finally:
            http_client.close()

        assert res['success'] is False
        assert 'incomplete_membership_check' in res['error']
        assert '404' not in res['error']
        assert calls == 10

    def test_user_get_with_allowlist_succeeds_for_member_of_allowed_org(self):
        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == '/user_management/organization_memberships':
                assert req.url.params['organization_id'] == 'org_allowed'
                assert req.url.params['statuses'] == 'active,inactive,pending'
                return httpx.Response(
                    200,
                    json={'data': [{'organization_id': 'org_allowed', 'status': 'active'}], 'list_metadata': {}},
                )
            if req.url.path == '/user_management/users/user_in':
                return httpx.Response(200, json=_sample_user(user_id='user_in'))
            raise AssertionError(f'unexpected call to {req.url.path}')

        client, http_client = _make_client(handler, allowed_orgs=['org_allowed'])
        inst = _make_instance(client)
        try:
            res = inst.workos_user_get({'user_id': 'user_in'})
        finally:
            http_client.close()

        assert res['success'] is True
        assert res['id'] == 'user_in'

    def test_user_get_with_allowlist_returns_embedded_user_without_second_request(self):
        seen_paths: List[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen_paths.append(req.url.path)
            if req.url.path == '/user_management/organization_memberships':
                return httpx.Response(
                    200,
                    json={
                        'data': [
                            {
                                'organization_id': 'org_allowed',
                                'status': 'active',
                                'user': _sample_user(user_id='user_in'),
                            }
                        ],
                        'list_metadata': {},
                    },
                )
            raise AssertionError(f'unexpected second request to {req.url.path}')

        client, http_client = _make_client(handler, allowed_orgs=['org_allowed'])
        inst = _make_instance(client)
        try:
            res = inst.workos_user_get({'user_id': 'user_in'})
        finally:
            http_client.close()

        assert seen_paths == ['/user_management/organization_memberships']
        assert res == {
            'success': True,
            'id': 'user_in',
            'email': 'alice@acme.test',
            'first_name': 'Alice',
            'last_name': 'Smith',
            'email_verified': True,
            'created_at': '2026-01-01T00:00:00.000Z',
            'updated_at': '2026-01-02T00:00:00.000Z',
        }

    @pytest.mark.parametrize(
        'bad_embedded',
        [
            _sample_user(user_id='user_other'),
            {'id': 'user_in', 'email': 'alice@acme.test'},
        ],
    )
    def test_user_get_with_allowlist_ignores_mismatched_or_incomplete_embedded_user(self, bad_embedded):
        seen_paths: List[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen_paths.append(req.url.path)
            if req.url.path == '/user_management/organization_memberships':
                return httpx.Response(
                    200,
                    json={
                        'data': [
                            {
                                'organization_id': 'org_allowed',
                                'status': 'active',
                                'user': bad_embedded,
                            }
                        ],
                        'list_metadata': {},
                    },
                )
            if req.url.path == '/user_management/users/user_in':
                return httpx.Response(200, json=_sample_user(user_id='user_in'))
            raise AssertionError(f'unexpected call to {req.url.path}')

        client, http_client = _make_client(handler, allowed_orgs=['org_allowed'])
        inst = _make_instance(client)
        try:
            res = inst.workos_user_get({'user_id': 'user_in'})
        finally:
            http_client.close()

        assert seen_paths == ['/user_management/organization_memberships', '/user_management/users/user_in']
        assert res['success'] is True
        assert res['id'] == 'user_in'

    def test_user_get_requires_user_id(self):
        client, http_client = _make_client(lambda req: httpx.Response(200, json={}))
        inst = _make_instance(client)
        try:
            res = inst.workos_user_get({})
        finally:
            http_client.close()

        assert res['success'] is False
        assert 'user_id' in res['error']

    def test_organizations_list_trims_and_filters_allowlist(self):
        seen: List[httpx.Request] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            if req.url.params.get('after') == 'cursor_o2':
                return httpx.Response(200, json={'data': [_sample_org('org_3', 'Gamma')], 'list_metadata': {}})
            return httpx.Response(
                200,
                json={
                    'data': [_sample_org('org_1', 'Acme'), _sample_org('org_2', 'Beta')],
                    'list_metadata': {'after': 'cursor_o2'},
                },
            )

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_organizations_list({'search': 'Ac', 'domain': 'acme.test', 'limit': 10})
        finally:
            http_client.close()

        assert res == {
            'success': True,
            'organizations': [{'id': 'org_1', 'name': 'Acme', 'domains': ['acme.test']}],
            'after': None,
        }
        assert 'verification_token' not in json.dumps(res)
        assert 'stripe_customer_id' not in json.dumps(res)
        assert seen[0].url.params['search'] == 'Ac'
        assert seen[0].url.params['domains'] == 'acme.test'
        assert seen[0].url.params['limit'] == str(wc.MAX_LIMIT)
        assert len(seen) == 2

    def test_organizations_list_scoped_pagination_scans_past_disallowed_page_and_uses_allowed_cursor(self):
        seen_cursors: List[str | None] = []
        seen_limits: List[str | None] = []

        def handler(req: httpx.Request) -> httpx.Response:
            cursor = req.url.params.get('after')
            seen_cursors.append(cursor)
            seen_limits.append(req.url.params.get('limit'))
            if cursor is None:
                return httpx.Response(
                    200,
                    json={
                        'data': [_sample_org('org_x', 'Excluded')],
                        'list_metadata': {'after': 'org_x'},
                    },
                )
            if cursor == 'org_x':
                return httpx.Response(
                    200,
                    json={
                        'data': [_sample_org('org_1', 'Allowed 1'), _sample_org('org_2', 'Allowed 2')],
                        'list_metadata': {'after': 'org_2'},
                    },
                )
            raise AssertionError(f'unexpected cursor {cursor}')

        client, http_client = _make_client(handler, allowed_orgs=['org_1', 'org_2'])
        inst = _make_instance(client)
        try:
            res = inst.workos_organizations_list({'limit': 1})
        finally:
            http_client.close()

        assert seen_cursors == [None, 'org_x']
        assert seen_limits == [str(wc.MAX_LIMIT), str(wc.MAX_LIMIT)]
        assert res == {
            'success': True,
            'organizations': [{'id': 'org_1', 'name': 'Allowed 1', 'domains': ['acme.test']}],
            'after': 'org_1',
        }

    def test_scoped_list_reports_incomplete_when_page_bound_exhausted(self):
        calls = 0

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(
                200,
                json={
                    'data': [_sample_org(f'org_other_{calls}', 'Other')],
                    'list_metadata': {'after': f'cursor_{calls}'},
                },
            )

        client, http_client = _make_client(handler, allowed_orgs=['org_allowed'])
        inst = _make_instance(client)
        try:
            res = inst.workos_organizations_list({'limit': 5})
        finally:
            http_client.close()

        assert calls == 10
        assert res['success'] is False
        assert 'incomplete_scoped_search' in res['error']

    def test_user_memberships_hides_cursor_when_only_disallowed_items_follow(self):
        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.params.get('after') == 'om_other':
                return httpx.Response(
                    200,
                    json={
                        'data': [
                            {
                                'id': 'om_other_2',
                                'organization_id': 'org_2',
                                'organization_name': 'Other 2',
                                'role': {'slug': 'member'},
                                'status': 'active',
                            }
                        ],
                        'list_metadata': {'after': None},
                    },
                )
            return httpx.Response(
                200,
                json={
                    'data': [
                        {
                            'id': 'om_other',
                            'organization_id': 'org_2',
                            'organization_name': 'Other',
                            'role': {'slug': 'member'},
                            'status': 'active',
                        }
                    ],
                    'list_metadata': {'after': 'om_other'},
                },
            )

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_user_memberships({'user_id': 'user_1'})
        finally:
            http_client.close()

        assert res == {'success': True, 'memberships': [], 'after': None}

    def test_sso_connections_hides_cursor_when_subsequent_pages_have_no_allowed_items(self):
        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.params.get('after') == 'conn_other':
                return httpx.Response(200, json={'data': [], 'list_metadata': {'after': None}})
            return httpx.Response(
                200,
                json={
                    'data': [
                        {
                            'id': 'conn_other',
                            'organization_id': 'org_other',
                            'name': 'Other SSO',
                            'connection_type': 'OktaSAML',
                            'state': 'active',
                        }
                    ],
                    'list_metadata': {'after': 'conn_other'},
                },
            )

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_sso_connections({'domain': 'acme.test'})
        finally:
            http_client.close()

        assert res == {'success': True, 'connections': [], 'after': None}

    def test_user_memberships_filters_allowlist_and_trims(self):
        def handler(req: httpx.Request) -> httpx.Response:
            assert req.url.path == '/user_management/organization_memberships'
            assert req.url.params['user_id'] == 'user_1'
            return httpx.Response(
                200,
                json={
                    'data': [
                        {
                            'organization_id': 'org_1',
                            'organization_name': 'Acme',
                            'role': {'slug': 'admin'},
                            'status': 'active',
                            'custom_attributes': {'secret': 'drop'},
                        },
                        {
                            'organization_id': 'org_2',
                            'organization_name': 'Other',
                            'role': {'slug': 'member'},
                            'status': 'active',
                        },
                    ],
                    'list_metadata': {'after': None},
                },
            )

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_user_memberships({'user_id': 'user_1'})
        finally:
            http_client.close()

        assert res == {
            'success': True,
            'memberships': [
                {'organization_id': 'org_1', 'organization_name': 'Acme', 'role': 'admin', 'status': 'active'}
            ],
            'after': None,
        }

    def test_organization_members_returns_empty_for_disallowed_org(self):
        called = False

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(200, json={'data': []})

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_organization_members({'organization_id': 'org_other'})
        finally:
            http_client.close()

        assert res == {'success': True, 'members': [], 'after': None}
        assert not called

    def test_organization_members_passes_status_and_extracts_nested_email(self):
        seen: List[httpx.Request] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return httpx.Response(
                200,
                json={
                    'data': [
                        {
                            'user_id': 'user_1',
                            'user': {'email': 'alice@acme.test'},
                            'role': {'slug': 'owner'},
                            'status': 'pending',
                        }
                    ],
                    'list_metadata': {'after': 'cursor_m2'},
                },
            )

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_organization_members({'organization_id': 'org_1', 'status': 'pending', 'limit': 5})
        finally:
            http_client.close()

        assert res == {
            'success': True,
            'members': [{'user_id': 'user_1', 'email': 'alice@acme.test', 'role': 'owner', 'status': 'pending'}],
            'after': 'cursor_m2',
        }
        assert seen[0].url.params['statuses'] == 'pending'
        assert seen[0].url.params['limit'] == '5'

    def test_organization_members_rejects_invalid_status(self):
        client, http_client = _make_client(lambda req: httpx.Response(200, json={}))
        inst = _make_instance(client)
        try:
            res = inst.workos_organization_members({'organization_id': 'org_1', 'status': 'banned'})
        finally:
            http_client.close()

        assert res['success'] is False
        assert 'status' in res['error']

    def test_directory_users_trims_and_enforces_allowlist(self):
        seen: List[httpx.Request] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            if req.url.path == '/directories/dir_1':
                return httpx.Response(200, json={'id': 'dir_1', 'organization_id': 'org_1'})
            if req.url.path == '/directory_users':
                return httpx.Response(
                    200,
                    json={
                        'data': [
                            {
                                'id': 'directory_user_1',
                                'organization_id': 'org_1',
                                'email': 'bob@acme.test',
                                'state': 'active',
                                'groups': [{'id': 'grp_1', 'name': 'Engineering'}],
                                'raw_attributes': {'ssn': 'never-return'},
                                'custom_attributes': {'badge': 'drop'},
                            }
                        ],
                        'list_metadata': {'after': 'cursor_d2'},
                    },
                )
            raise AssertionError(f'unexpected path {req.url.path}')

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_directory_users({'directory_id': 'dir_1', 'email': 'bob@acme.test', 'limit': 15})
        finally:
            http_client.close()

        assert res == {
            'success': True,
            'users': [
                {'id': 'directory_user_1', 'email': 'bob@acme.test', 'state': 'active', 'groups': ['Engineering']}
            ],
            'after': 'cursor_d2',
        }
        assert 'raw_attributes' not in json.dumps(res)
        assert 'custom_attributes' not in json.dumps(res)
        assert seen[1].url.params['directory'] == 'dir_1'
        assert seen[1].url.params['email'] == 'bob@acme.test'

    def test_directory_users_returns_empty_for_disallowed_directory_org(self):
        seen_paths: List[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen_paths.append(req.url.path)
            return httpx.Response(200, json={'id': 'dir_other', 'organization_id': 'org_other'})

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_directory_users({'directory_id': 'dir_other'})
        finally:
            http_client.close()

        assert res == {'success': True, 'users': [], 'after': None}
        assert seen_paths == ['/directories/dir_other']

    def test_directory_users_returns_same_empty_response_for_missing_directory_when_allowlist_set(self):
        seen_paths: List[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen_paths.append(req.url.path)
            return httpx.Response(404, json={'message': 'Directory not found'})

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_directory_users({'directory_id': 'dir_missing'})
        finally:
            http_client.close()

        assert res == {'success': True, 'users': [], 'after': None}
        assert seen_paths == ['/directories/dir_missing']

    def test_directory_users_does_not_mask_credential_or_transport_errors_on_directory_lookup(self):
        def auth_handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={'message': 'Unauthorized'})

        client, http_client = _make_client(auth_handler, allowed_orgs=['org_1'], environment='staging')
        inst = _make_instance(client)
        try:
            auth_res = inst.workos_directory_users({'directory_id': 'dir_1'})
        finally:
            http_client.close()

        assert auth_res['success'] is False
        assert '401' in auth_res['error']

        def timeout_handler(req: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout('timed out')

        client2, http_client2 = _make_client(timeout_handler, allowed_orgs=['org_1'])
        inst2 = _make_instance(client2)
        try:
            timeout_res = inst2.workos_directory_users({'directory_id': 'dir_1'})
        finally:
            http_client2.close()

        assert timeout_res['success'] is False
        assert 'timed out' in timeout_res['error']

    def test_directory_users_requires_directory_id(self):
        client, http_client = _make_client(lambda req: httpx.Response(200, json={}))
        inst = _make_instance(client)
        try:
            res = inst.workos_directory_users({})
        finally:
            http_client.close()

        assert res['success'] is False
        assert 'directory_id' in res['error']

    def test_sso_connections_trims_and_filters_allowlist(self):
        seen: List[httpx.Request] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return httpx.Response(
                200,
                json={
                    'data': [
                        {
                            'id': 'conn_1',
                            'organization_id': 'org_1',
                            'name': 'Acme Okta',
                            'connection_type': 'OktaSAML',
                            'state': 'active',
                            'domains': [{'domain': 'acme.test'}],
                        },
                        {
                            'id': 'conn_2',
                            'organization_id': 'org_other',
                            'name': 'Other Azure',
                            'connection_type': 'AzureSAML',
                            'state': 'active',
                        },
                    ],
                    'list_metadata': {'after': None},
                },
            )

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_sso_connections({'domain': 'acme.test'})
        finally:
            http_client.close()

        assert res == {
            'success': True,
            'connections': [{'id': 'conn_1', 'name': 'Acme Okta', 'type': 'OktaSAML', 'state': 'active'}],
            'after': None,
        }
        assert seen[0].url.path == '/connections'
        assert seen[0].url.params['domain'] == 'acme.test'

    def test_sso_connections_returns_empty_for_disallowed_org(self):
        called = False

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(200, json={'data': []})

        client, http_client = _make_client(handler, allowed_orgs=['org_1'])
        inst = _make_instance(client)
        try:
            res = inst.workos_sso_connections({'organization_id': 'org_other'})
        finally:
            http_client.close()

        assert res == {'success': True, 'connections': [], 'after': None}
        assert not called

    def test_directory_users_falls_back_to_emails_array(self):
        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    'data': [
                        {
                            'id': 'du_2',
                            'state': 'inactive',
                            'emails': [
                                {'value': 'alt@acme.test', 'primary': False},
                                {'value': 'main@acme.test', 'primary': True},
                            ],
                            'groups': ['Admins'],
                        }
                    ],
                    'list_metadata': {},
                },
            )

        client, http_client = _make_client(handler)
        try:
            res = client.directory_users('dir_1')
        finally:
            http_client.close()

        assert res['users'] == [{'id': 'du_2', 'email': 'main@acme.test', 'state': 'inactive', 'groups': ['Admins']}]

    def test_directory_users_returns_none_when_groups_omitted(self):
        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    'data': [{'id': 'du_3', 'email': 'nogrp@acme.test', 'state': 'active'}],
                    'list_metadata': {},
                },
            )

        client, http_client = _make_client(handler)
        try:
            res = client.directory_users('dir_1')
        finally:
            http_client.close()

        assert res['users'] == [{'id': 'du_3', 'email': 'nogrp@acme.test', 'state': 'active', 'groups': None}]

    def test_uninitialized_client_returns_error_envelope(self):
        inst = _make_instance(None)
        res = inst.workos_check_connection({})
        assert res['success'] is False
        assert 'not initialized' in res['error']

    def test_pagination_after_cursor_forwarded_on_all_list_tools(self):
        seen: List[httpx.Request] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return httpx.Response(200, json={'data': [], 'list_metadata': {'after': None}})

        client, http_client = _make_client(handler)
        try:
            client.users_search(after='cur_u')
            client.organizations_list(after='cur_o')
            client.user_memberships('user_1', after='cur_um')
            client.organization_members('org_1', after='cur_om')
            client.directory_users('dir_1', after='cur_d')
            client.sso_connections(after='cur_s')
        finally:
            http_client.close()

        cursors = [req.url.params.get('after') for req in seen]
        assert cursors == ['cur_u', 'cur_o', 'cur_um', 'cur_om', 'cur_d', 'cur_s']
