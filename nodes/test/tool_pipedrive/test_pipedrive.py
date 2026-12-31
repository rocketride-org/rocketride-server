"""
Unit tests for tool_pipedrive.

Covers the HTTP client (auth, envelope handling, error mapping, rate-limit
retries), the tool-group publication filter, and read-only enforcement. No
credentials and no network access are needed — see test_tools.py for the
env-gated live suite.
"""

from __future__ import annotations

import io
import json
import sys
import traceback
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests

from test.zone_audit import audit_time_fields

from .._real_utils import real_utils
from .._redirect import real_no_cookie_session, redirect_server

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src' / 'nodes'))


_STUB_MODULE_NAMES = ('rocketlib', 'ai', 'ai.common', 'ai.common.utils')

# Obviously fake. A real personal token is 40 hex characters, but a literal one
# here trips secret scanners, so use a placeholder of the same shape class:
# short, dot-free and under 64 characters, which is what selects api_token auth.
TEST_TOKEN = 'pipedrive-test-not-a-real-token'
PERSONAL_TOKEN = 'pipedrive-personal-token-placeholder'

#: The HTTP session the transport tests hand to call(); requests.Session.request is patched per test.
_SESSION = requests.Session()


def _install_stubs() -> None:
    mod_rl = types.ModuleType('rocketlib')

    def mock_tool_function(*args, **kwargs):
        def decorator(fn):
            fn.__tool_meta__ = kwargs
            return fn

        return decorator

    mod_rl.tool_function = mock_tool_function

    class IInstanceBase:
        def _collect_tool_methods(self):
            methods = {}
            for name in dir(type(self)):
                attr = getattr(type(self), name, None)
                if attr is not None and hasattr(attr, '__tool_meta__'):
                    methods[name] = getattr(self, name)
            return methods

    class IGlobalBase:
        pass

    mod_rl.IInstanceBase = IInstanceBase
    mod_rl.IGlobalBase = IGlobalBase
    mod_rl.OPEN_MODE = Mock()
    mod_rl.warning = Mock()
    sys.modules['rocketlib'] = mod_rl

    sys.modules['ai'] = types.ModuleType('ai')
    sys.modules['ai.common'] = types.ModuleType('ai.common')

    mod_utils = types.ModuleType('ai.common.utils')

    def normalize_tool_input(value, **kwargs):
        return value if isinstance(value, dict) else {}

    def require_str(args, key, **kwargs):
        value = args.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f'{key} is required')
        return value.strip()

    def require_int(args, key, **kwargs):
        value = args.get(key)
        if isinstance(value, bool) or value is None:
            raise ValueError(f'{key} is required')
        return int(value)

    mod_utils.normalize_tool_input = normalize_tool_input
    mod_utils.require_str = require_str
    mod_utils.require_int = require_int
    # The REAL session helper, loaded from its own file: a stand-in returning a plain session would
    # keep no cookie between calls and carry one through a redirect, which is the defect the node
    # moved off, so the redirect test would pass on a session that still has it
    mod_utils.no_cookie_session = real_no_cookie_session()
    # The real capped read: the download tests check where it stops and what a broken read raises
    mod_utils.read_capped = real_utils('pinned_http').read_capped
    sys.modules['ai.common.utils'] = mod_utils


@contextmanager
def _scoped_stubs() -> Iterator[None]:
    original = {name: sys.modules.get(name) for name in _STUB_MODULE_NAMES}
    _install_stubs()
    try:
        yield
    finally:
        for name, module in original.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


with _scoped_stubs():
    from tool_pipedrive.IGlobal import IGlobal
    from tool_pipedrive.IInstance import IInstance
    from tool_pipedrive.pipedrive_client import (
        BASE_URL,
        BASE_URL_V2,
        MAX_LIMIT,
        PipedriveAPIError,
        _auth,
        _use_bearer,
        base_url_for,
        base_url_v2_for,
        call,
        call_envelope,
        clean_deal,
        clean_person,
        paginated,
        paginated_v2,
        split_custom_fields,
    )
    from tool_pipedrive.tool_groups import oversized_warning as _oversized_warning
    from tool_pipedrive.tool_groups import (
        ALL_GROUPS,
        DEFAULT_GROUPS,
        RECOMMENDED_TOOL_LIMIT,
        normalize_groups,
        pipedrive_tool,
        published_tool_count,
        tool_counts_by_group,
        wants_all_groups,
    )
    from tool_pipedrive.tools._base import PAGING, PAGING_V2, body_from, paging_params, paging_params_v2


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resp(status=200, *, json_data=None, headers=None, text='', content=b'{}', ok=None):
    resp = Mock(spec=requests.Response)
    resp.status_code = status
    resp.ok = (200 <= status < 300) if ok is None else ok
    resp.headers = headers or {}
    resp.text = text
    resp.content = content
    resp.raw = io.BytesIO(content)
    resp.reason = 'reason'
    if json_data is None:
        resp.json.side_effect = ValueError('no json')
    else:
        resp.json.return_value = json_data
    return resp


def _ok(data, *, additional=None):
    payload = {'success': True, 'data': data}
    if additional is not None:
        payload['additional_data'] = additional
    return _resp(200, json_data=payload, content=b'{"success": true}')


def _instance(**overrides):
    """Build an IInstance without running the engine lifecycle."""
    inst = IInstance.__new__(IInstance)
    glob = Mock()
    glob.token = TEST_TOKEN
    glob.session = _SESSION
    glob.base_url = BASE_URL
    glob.base_url_v2 = BASE_URL_V2
    inst.IGlobal = glob
    # The write gate and the tool surface are the control's, read once at its start
    options = {'read_only': False, 'tool_groups': DEFAULT_GROUPS, 'allow_raw_request': True}
    options.update(overrides)
    for key, value in options.items():
        setattr(glob, key, value)
    return inst


class _Config(dict):
    """A stand-in for the control's resolved config serving exactly these values, by ``get`` and as attributes."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


def _config(**values) -> _Config:
    """A control's config as the schema fills it: the schema's defaults, then ``values``."""
    config = _Config(
        readOnly=False,
        toolGroups=sorted(DEFAULT_GROUPS),
        allowRawRequest=True,
    )
    config.update(values)
    return config


@pytest.fixture(autouse=True)
def _connection(monkeypatch):
    """The node's Pipedrive connection: the test token, for no company. The stand-in base has no server of its own."""
    from rocketlib.testing.credentials import StandInServer

    monkeypatch.setattr(IGlobal, 'server', StandInServer({'pipedrive': {'apiToken': TEST_TOKEN}}), raising=False)


# ---------------------------------------------------------------------------
# Base URL and auth
# ---------------------------------------------------------------------------


class TestBaseUrl:
    def test_default(self):
        assert base_url_for('') == BASE_URL
        assert base_url_for(None) == BASE_URL

    @pytest.mark.parametrize(
        'domain',
        ['acme', 'acme.pipedrive.com', 'https://acme.pipedrive.com', 'https://acme.pipedrive.com/', 'ACME', ' Acme '],
    )
    def test_company_domain_forms(self, domain):
        assert base_url_for(domain) == 'https://acme.pipedrive.com/api/v1'

    def test_garbage_domain_falls_back(self):
        assert base_url_for('https://') == BASE_URL

    @pytest.mark.parametrize(
        'domain',
        [
            'evil.example#',  # fragment: requests would send this to evil.example
            'evil.example?',
            'evil.example/',
            'acme@evil.example',
            'acme:8080',
            'evil.example',  # a company domain is one label, never a dotted host
            'acme_corp',
            '-acme',
            'acme.pipedrive.com.evil.example',
        ],
    )
    def test_domain_that_could_retarget_the_request_falls_back(self, domain):
        assert base_url_for(domain) == BASE_URL
        assert base_url_v2_for(domain) == BASE_URL_V2


class TestAuth:
    def test_personal_token_uses_query_param(self):
        headers, params = _auth(PERSONAL_TOKEN)
        assert headers == {}
        assert params == {'api_token': PERSONAL_TOKEN}
        assert _use_bearer(PERSONAL_TOKEN) is False

    def test_jwt_uses_bearer_header(self):
        token = 'header.payload.signature'
        headers, params = _auth(token)
        assert headers == {'Authorization': f'Bearer {token}'}
        assert params == {}

    def test_explicit_bearer_prefix_is_stripped(self):
        headers, params = _auth('Bearer abc123')
        assert headers == {'Authorization': 'Bearer abc123'}
        assert params == {}

    def test_long_opaque_token_uses_bearer(self):
        token = 'x' * 70
        assert _use_bearer(token) is True


# ---------------------------------------------------------------------------
# Envelope handling
# ---------------------------------------------------------------------------


class TestEnvelope:
    @patch.object(requests.Session, 'request')
    def test_call_unwraps_data(self, mock_request):
        mock_request.return_value = _ok({'id': 7, 'title': 'Deal'})
        assert call(TEST_TOKEN, 'GET', '/deals/7', session=_SESSION) == {'id': 7, 'title': 'Deal'}

    @patch.object(requests.Session, 'request')
    def test_null_data_becomes_empty_dict(self, mock_request):
        mock_request.return_value = _ok(None)
        assert call(TEST_TOKEN, 'DELETE', '/deals/7', session=_SESSION) == {}

    @patch.object(requests.Session, 'request')
    def test_204_returns_success_envelope(self, mock_request):
        mock_request.return_value = _resp(204, content=b'')
        assert call_envelope(TEST_TOKEN, 'DELETE', '/deals/7', session=_SESSION) == {'success': True, 'data': {}}

    @patch.object(requests.Session, 'request')
    def test_raw_returns_bytes(self, mock_request):
        mock_request.return_value = _resp(200, json_data={'success': True}, content=b'binary-bytes')
        assert call(TEST_TOKEN, 'GET', '/files/1/download', raw=True, session=_SESSION) == b'binary-bytes'

    @patch.object(requests.Session, 'request')
    def test_path_and_params_are_built(self, mock_request):
        mock_request.return_value = _ok([])
        call(TEST_TOKEN, 'GET', 'deals', params={'limit': 10, 'start': None}, session=_SESSION)
        _, kwargs = mock_request.call_args
        assert mock_request.call_args[0] == ('GET', f'{BASE_URL}/deals')
        assert kwargs['params'] == {'limit': 10, 'api_token': TEST_TOKEN}

    @patch.object(requests.Session, 'request')
    def test_custom_base_url_is_used(self, mock_request):
        mock_request.return_value = _ok([])
        call(TEST_TOKEN, 'GET', '/deals', base_url='https://acme.pipedrive.com/api/v1', session=_SESSION)
        assert mock_request.call_args[0][1] == 'https://acme.pipedrive.com/api/v1/deals'

    def test_paginated_wraps_items(self):
        envelope = {
            'data': [],
            'additional_data': {'pagination': {'more_items_in_collection': True, 'next_start': 100}},
        }
        assert paginated(envelope, [{'id': 1}]) == {
            'items': [{'id': 1}],
            'count': 1,
            'more_items_in_collection': True,
            'next_start': 100,
        }

    def test_paginated_without_pagination_block(self):
        assert paginated({'data': []}, [])['more_items_in_collection'] is False


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class TestErrors:
    @patch.object(requests.Session, 'request')
    def test_error_message_includes_info_and_code(self, mock_request):
        mock_request.return_value = _resp(
            403,
            json_data={
                'success': False,
                'error': 'Deal limit reached',
                'error_info': 'Upgrade your plan',
                'code': 'feature_capping_deals_limit',
            },
            text='Deal limit reached',
        )
        with pytest.raises(PipedriveAPIError) as exc:
            call(TEST_TOKEN, 'POST', '/deals', body={'title': 'x'}, session=_SESSION)
        assert exc.value.status_code == 403
        assert 'Deal limit reached' in exc.value.message
        assert 'Upgrade your plan' in exc.value.message
        assert exc.value.code == 'feature_capping_deals_limit'
        assert mock_request.call_count == 1  # a plain 403 is not retried

    @patch.object(requests.Session, 'request')
    def test_success_false_on_200_is_an_error(self, mock_request):
        mock_request.return_value = _resp(
            200, json_data={'success': False, 'error': 'Invalid filter'}, text='Invalid filter'
        )
        with pytest.raises(PipedriveAPIError) as exc:
            call(TEST_TOKEN, 'GET', '/deals', session=_SESSION)
        assert 'Invalid filter' in exc.value.message

    @patch.object(requests.Session, 'request')
    def test_non_json_error_falls_back_to_text(self, mock_request):
        mock_request.return_value = _resp(500, text='<html>boom</html>')
        with pytest.raises(PipedriveAPIError) as exc:
            call(TEST_TOKEN, 'GET', '/deals', session=_SESSION)
        assert 'boom' in exc.value.message

    @patch.object(requests.Session, 'request')
    def test_transport_failure_raises_value_error(self, mock_request):
        mock_request.side_effect = requests.ConnectionError('dns failure')
        with pytest.raises(ValueError, match='Pipedrive request failed'):
            call(TEST_TOKEN, 'GET', '/deals', session=_SESSION)

    @patch.object(requests.Session, 'request')
    def test_transport_failure_names_the_failure_and_the_call(self, mock_request):
        """The message has to stay useful once the exception text is dropped."""
        mock_request.side_effect = requests.ConnectTimeout('timed out')
        with pytest.raises(ValueError) as exc:
            call(TEST_TOKEN, 'GET', '/deals/1', session=_SESSION)
        assert 'ConnectTimeout' in str(exc.value)
        assert 'GET /deals/1' in str(exc.value)

    @patch.object(requests.Session, 'request')
    def test_api_token_is_not_in_the_transport_error_or_its_traceback(self, mock_request):
        """A personal token rides in the query string, so requests' exception text
        carries it. Neither the raised message nor a printed traceback may repeat it.
        """
        leaky_url = f'https://api.pipedrive.com/api/v1/deals?api_token={PERSONAL_TOKEN}'
        mock_request.side_effect = requests.ConnectionError(
            f"HTTPSConnectionPool(host='api.pipedrive.com', port=443): "
            f'Max retries exceeded with url: {leaky_url} (Caused by NameResolutionError)'
        )

        with pytest.raises(ValueError) as exc:
            call(PERSONAL_TOKEN, 'GET', '/deals', session=_SESSION)

        assert PERSONAL_TOKEN not in str(exc.value)
        # `from None` is what this half pins: a chained cause would put the same URL
        # back into any traceback the agent framework logs.
        rendered = ''.join(traceback.format_exception(type(exc.value), exc.value, exc.value.__traceback__))
        assert PERSONAL_TOKEN not in rendered


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------


class TestRateLimit:
    @patch('time.sleep')
    @patch.object(requests.Session, 'request')
    def test_429_retry_after_is_honoured(self, mock_request, mock_sleep):
        limited = _resp(
            429, json_data={'success': False, 'error': 'rate limit'}, headers={'Retry-After': '5'}, text='rate limit'
        )
        mock_request.side_effect = [limited, limited, _ok({'id': 1})]

        assert call(TEST_TOKEN, 'GET', '/deals/1', session=_SESSION) == {'id': 1}
        assert mock_request.call_count == 3
        assert mock_sleep.call_count == 2
        mock_sleep.assert_called_with(5.0)

    @patch('time.sleep')
    @patch.object(requests.Session, 'request')
    def test_ratelimit_reset_is_seconds_remaining_not_epoch(self, mock_request, mock_sleep):
        """Pipedrive's x-ratelimit-reset counts down; it is not a GitHub-style epoch."""
        limited = _resp(
            429,
            json_data={'success': False, 'error': 'rate limit'},
            headers={'x-ratelimit-reset': '10', 'x-ratelimit-remaining': '0'},
            text='rate limit',
        )
        mock_request.side_effect = [limited, _ok({'id': 1})]

        assert call(TEST_TOKEN, 'GET', '/deals/1', session=_SESSION) == {'id': 1}
        mock_sleep.assert_called_once_with(10.0)

    @patch('time.sleep')
    @patch.object(requests.Session, 'request')
    def test_403_with_rate_limit_markers_is_retried(self, mock_request, mock_sleep):
        limited = _resp(
            403,
            json_data={'success': False, 'error': 'rate limit exceeded'},
            headers={'x-ratelimit-remaining': '0', 'x-ratelimit-reset': '2'},
            text='rate limit exceeded',
        )
        mock_request.side_effect = [limited, limited, limited]

        with pytest.raises(PipedriveAPIError) as exc:
            call(TEST_TOKEN, 'GET', '/deals', session=_SESSION)
        assert exc.value.status_code == 403
        assert mock_request.call_count == 3
        assert mock_sleep.call_count == 2

    @patch('time.sleep')
    @patch.object(requests.Session, 'request')
    @pytest.mark.parametrize('bad_value', ['malformed', '-5', 'NaN', 'Inf'])
    def test_malformed_retry_after_falls_back_to_backoff(self, mock_request, mock_sleep, bad_value):
        limited = _resp(
            429,
            json_data={'success': False, 'error': 'rate limit'},
            headers={'Retry-After': bad_value},
            text='rate limit',
        )
        mock_request.side_effect = [limited, _ok({'id': 1})]

        assert call(TEST_TOKEN, 'GET', '/deals/1', session=_SESSION) == {'id': 1}
        assert mock_sleep.call_count == 1
        assert mock_sleep.call_args[0][0] >= 2.0

    @patch('time.sleep')
    @patch.object(requests.Session, 'request')
    def test_excessive_wait_fails_fast_with_hint(self, mock_request, mock_sleep):
        limited = _resp(
            429,
            json_data={'success': False, 'error': 'rate limit'},
            headers={'Retry-After': '3600'},
            text='rate limit',
        )
        mock_request.return_value = limited

        with pytest.raises(PipedriveAPIError) as exc:
            call(TEST_TOKEN, 'GET', '/deals', session=_SESSION)
        assert exc.value.status_code == 429
        assert 'retry after 3600s' in exc.value.message
        assert mock_request.call_count == 1
        assert mock_sleep.call_count == 0

    @patch('time.sleep')
    @patch.object(requests.Session, 'request')
    def test_daily_budget_hint(self, mock_request, mock_sleep):
        limited = _resp(
            429,
            json_data={'success': False, 'error': 'rate limit'},
            headers={'x-ratelimit-reset': '99999', 'x-daily-requests-left': '0'},
            text='rate limit',
        )
        mock_request.return_value = limited

        with pytest.raises(PipedriveAPIError) as exc:
            call(TEST_TOKEN, 'GET', '/deals', session=_SESSION)
        assert 'daily API token budget exhausted' in exc.value.message
        assert mock_sleep.call_count == 0


# ---------------------------------------------------------------------------
# Cleaners
# ---------------------------------------------------------------------------


class TestCleaners:
    def test_clean_deal_flattens_references_and_splits_custom_fields(self):
        custom_key = 'a' * 40
        cleaned = clean_deal(
            {
                'id': 1,
                'title': 'Big deal',
                'value': 1000,
                'person_id': {'value': 5, 'name': 'Ada'},
                'org_id': {'value': 9, 'name': 'Acme'},
                'user_id': {'id': 3, 'name': 'Rep'},
                'creator_user_id': {'id': 3, 'name': 'Rep'},
                custom_key: 'custom value',
                'noise_field': 'dropped',
            }
        )
        assert cleaned['id'] == 1
        assert cleaned['person'] == {'id': 5, 'name': 'Ada'}
        assert cleaned['organization'] == {'id': 9, 'name': 'Acme'}
        assert cleaned['custom_fields'] == {custom_key: 'custom value'}
        assert 'noise_field' not in cleaned

    def test_clean_person_flattens_contacts(self):
        cleaned = clean_person(
            {
                'id': 2,
                'name': 'Ada',
                'email': [{'value': 'ada@example.com', 'primary': True}],
                'phone': [{'value': '+123', 'primary': True}],
                'org_id': {'value': 9, 'name': 'Acme'},
            }
        )
        assert cleaned['emails'] == ['ada@example.com']
        assert cleaned['phones'] == ['+123']
        assert cleaned['organization'] == {'id': 9, 'name': 'Acme'}

    def test_split_custom_fields_only_matches_hex_keys(self):
        assert split_custom_fields({'a' * 40: 1, 'title': 2, 'z' * 40: 3}) == {'a' * 40: 1}


# ---------------------------------------------------------------------------
# Argument helpers
# ---------------------------------------------------------------------------


class TestArgHelpers:
    def test_paging_clamps_limit(self):
        assert paging_params({'limit': 10_000})['limit'] == MAX_LIMIT
        assert paging_params({'limit': 0})['limit'] == 1
        assert paging_params({'start': -5})['start'] == 0
        assert paging_params({}) == {}

    def test_body_from_omits_missing_and_merges_extra(self):
        custom_key = 'b' * 40
        body = body_from({'title': 'x', 'value': None, 'extra': {custom_key: 'v'}}, ('title', 'value', 'currency'))
        assert body == {'title': 'x', custom_key: 'v'}


# ---------------------------------------------------------------------------
# Tool groups
# ---------------------------------------------------------------------------


class TestToolGroups:
    def test_defaults_when_empty_or_invalid(self):
        assert normalize_groups(None) == DEFAULT_GROUPS
        assert normalize_groups([]) == DEFAULT_GROUPS
        assert normalize_groups(['nonsense']) == DEFAULT_GROUPS
        assert normalize_groups(42) == DEFAULT_GROUPS

    def test_all_sentinel(self):
        assert normalize_groups(['all']) == ALL_GROUPS
        assert normalize_groups('all') == ALL_GROUPS

    def test_comma_separated_string(self):
        assert normalize_groups('deals, leads') == frozenset({'deals', 'leads'})

    def test_unknown_names_are_dropped(self):
        assert normalize_groups(['deals', 'nope']) == frozenset({'deals'})

    def test_pipedrive_tool_rejects_unknown_group(self):
        with pytest.raises(ValueError, match='unknown group'):
            pipedrive_tool(group='not_a_group')


class TestToolPublication:
    def test_defaults_publish_core_groups_only(self):
        published = _instance()._collect_tool_methods()
        assert 'deal_list' in published
        assert 'person_search' in published
        assert 'lead_list' not in published
        assert 'project_task_create' not in published

    def test_all_groups_publish_everything(self):
        published = _instance(tool_groups=ALL_GROUPS)._collect_tool_methods()
        assert 'lead_list' in published
        assert 'webhook_create' in published
        assert 'currency_list' in published

    def test_request_tool_follows_its_own_switch(self):
        assert 'request' in _instance()._collect_tool_methods()
        assert 'request' not in _instance(allow_raw_request=False)._collect_tool_methods()

    def test_every_tool_belongs_to_a_known_group(self):
        untagged = []
        for name in dir(IInstance):
            attr = getattr(IInstance, name, None)
            if attr is None or not hasattr(attr, '__tool_meta__') or name == 'request':
                continue
            group = getattr(attr, '__pipedrive_group__', None)
            if group not in ALL_GROUPS:
                untagged.append(name)
        assert untagged == []

    def test_full_surface_is_large(self):
        """Guards against a mixin silently dropping out of the composition."""
        published = _instance(tool_groups=ALL_GROUPS)._collect_tool_methods()
        assert len(published) > 150


# ---------------------------------------------------------------------------
# Read-only mode
# ---------------------------------------------------------------------------


class TestReadOnly:
    @patch.object(requests.Session, 'request')
    def test_reads_are_allowed(self, mock_request):
        mock_request.return_value = _ok({'id': 1, 'title': 'Deal'})
        assert _instance(read_only=True).deal_get({'deal_id': 1})['id'] == 1

    @pytest.mark.parametrize(
        'tool,args',
        [
            ('deal_create', {'title': 'x'}),
            ('deal_update', {'deal_id': 1, 'title': 'x'}),
            ('deal_delete', {'deal_id': 1}),
            ('person_create', {'name': 'Ada'}),
            ('organization_delete', {'org_id': 1}),
            ('activity_create', {'subject': 'call'}),
            ('note_create', {'content': 'hi'}),
            ('lead_create', {'title': 'x'}),
            ('product_create', {'name': 'x'}),
            ('webhook_delete', {'webhook_id': 1}),
            ('field_delete', {'entity': 'deal', 'field_id': 1}),
            ('project_task_delete', {'task_id': 1}),
        ],
    )
    @patch.object(requests.Session, 'request')
    def test_writes_are_blocked(self, mock_request, tool, args):
        inst = _instance(read_only=True)
        with pytest.raises(ValueError, match='read-only mode'):
            getattr(inst, tool)(args)
        mock_request.assert_not_called()

    @patch.object(requests.Session, 'request')
    def test_bulk_delete_is_blocked(self, mock_request):
        with pytest.raises(ValueError, match='read-only mode'):
            _instance(read_only=True).deal_delete_bulk({'ids': [1, 2]})
        mock_request.assert_not_called()

    @patch.object(requests.Session, 'request')
    def test_bulk_delete_reports_read_only_before_argument_problems(self, mock_request):
        """The write gate runs first: a read-only node has nothing to say about ids."""
        with pytest.raises(ValueError, match='read-only mode'):
            _instance(read_only=True).deal_delete_bulk({})
        mock_request.assert_not_called()


# ---------------------------------------------------------------------------
# Path building
# ---------------------------------------------------------------------------


class TestPathSegments:
    @pytest.mark.parametrize(
        'tool,args,expected',
        [
            ('lead_get', {'lead_id': '../deals/1'}, '/leads/..%2Fdeals%2F1'),
            ('call_log_get', {'call_log_id': 'a/b'}, '/callLogs/a%2Fb'),
            ('permission_set_get', {'permission_set_id': 'x?y=1'}, '/permissionSets/x%3Fy%3D1'),
            ('lead_get', {'lead_id': 'plain-uuid'}, '/leads/plain-uuid'),
        ],
    )
    @patch.object(requests.Session, 'request')
    def test_string_ids_are_encoded_into_one_segment(self, mock_request, tool, args, expected):
        """An agent-supplied id must not be able to re-target the request."""
        mock_request.return_value = _ok({'id': 1})
        getattr(_instance(), tool)(args)
        assert mock_request.call_args[0][1] == f'{BASE_URL}{expected}'

    @pytest.mark.parametrize('bad_id', ['.', '..', ' .. '])
    @patch.object(requests.Session, 'request')
    def test_dot_segments_are_rejected_not_encoded(self, mock_request, bad_id):
        """quote() escapes nothing in ".."; it would reach the API and walk up a level."""
        with pytest.raises(ValueError, match='another resource'):
            _instance().lead_get({'lead_id': bad_id})
        mock_request.assert_not_called()


class TestBulkDeleteParams:
    @patch.object(requests.Session, 'request')
    def test_extra_cannot_override_the_validated_ids(self, mock_request):
        """A pass-through "ids" must not replace the list that was validated."""
        mock_request.return_value = _ok({'success': True})
        _instance().deal_delete_bulk({'ids': [1], 'extra': {'ids': '2,3'}})
        assert mock_request.call_args[1]['params']['ids'] == '1'

    @patch.object(requests.Session, 'request')
    def test_extra_still_passes_other_params_through(self, mock_request):
        mock_request.return_value = _ok({'success': True})
        _instance().deal_delete_bulk({'ids': [1, 2], 'extra': {'force': 1}})
        params = mock_request.call_args[1]['params']
        assert params['ids'] == '1,2'
        assert params['force'] == 1


# ---------------------------------------------------------------------------
# The raw request escape hatch
# ---------------------------------------------------------------------------


class TestRawRequest:
    @patch.object(requests.Session, 'request')
    def test_get_passes_through_and_returns_envelope(self, mock_request):
        mock_request.return_value = _ok([{'id': 1}], additional={'pagination': {'next_start': 10}})
        result = _instance().request({'method': 'get', 'path': '/goals', 'params': {'limit': 1}})
        assert result['data'] == [{'id': 1}]
        assert result['additional_data']['pagination']['next_start'] == 10
        assert mock_request.call_args[0] == ('GET', f'{BASE_URL}/goals')

    @patch.object(requests.Session, 'request')
    def test_write_blocked_in_read_only(self, mock_request):
        with pytest.raises(ValueError, match='read-only mode'):
            _instance(read_only=True).request({'method': 'POST', 'path': '/goals', 'body': {}})
        mock_request.assert_not_called()

    @patch.object(requests.Session, 'request')
    def test_get_allowed_in_read_only(self, mock_request):
        mock_request.return_value = _ok({'ok': True})
        assert _instance(read_only=True).request({'method': 'GET', 'path': '/currencies'})['data'] == {'ok': True}

    def test_rejects_full_url(self):
        with pytest.raises(ValueError, match='must be a path'):
            _instance().request({'method': 'GET', 'path': 'https://api.pipedrive.com/api/v1/deals'})

    def test_rejects_unknown_method(self):
        with pytest.raises(ValueError, match='method must be one of'):
            _instance().request({'method': 'TRACE', 'path': '/deals'})

    def test_rejects_non_object_body(self):
        with pytest.raises(ValueError, match='"body" must be an object'):
            _instance().request({'method': 'POST', 'path': '/deals', 'body': 'oops'})


class TestFileDownloadCap:
    @patch.object(requests.Session, 'request')
    def test_file_download_over_10mib_raises_instead_of_returning_it(self, mock_request):
        mock_request.return_value = _resp(content=b'x' * (10 * 1024 * 1024 + 1))
        with pytest.raises(ValueError, match='over the 10485760-byte cap'):
            _instance().file_download({'file_id': 7})

    @patch.object(requests.Session, 'request')
    def test_file_download_stops_reading_past_the_cap(self, mock_request):
        """The body is streamed and the read stops one byte past 10 MiB; the rest never reaches memory."""
        read = []

        class Endless:
            def read(self, amt):
                read.append(amt)
                return b'x' * amt

        resp = _resp()
        resp.raw = Endless()
        mock_request.return_value = resp
        with pytest.raises(ValueError, match='over the 10485760-byte cap'):
            _instance().file_download({'file_id': 7})
        assert mock_request.call_args[1]['stream'] is True
        assert read == [64 * 1024] * 160 + [1]
        resp.close.assert_called_once()

    @patch.object(requests.Session, 'request')
    def test_a_download_cut_one_byte_past_the_cap_reports_the_size(self, mock_request):
        """A body that breaks off right after the byte past the cap is not read again: the size error, not the break."""

        class CutAfterCap(io.BytesIO):
            def read(self, amt):
                chunk = super().read(amt)
                if not chunk:
                    raise requests.exceptions.ChunkedEncodingError('incomplete chunk')
                return chunk

        resp = _resp()
        resp.raw = CutAfterCap(b'x' * (10 * 1024 * 1024 + 1))
        mock_request.return_value = resp
        with pytest.raises(ValueError, match=r'^Pipedrive GET /files/7/download: the response is over'):
            _instance().file_download({'file_id': 7})

    @patch.object(requests.Session, 'request')
    def test_a_download_that_breaks_off_names_the_call(self, mock_request):
        """A body that fails mid-read gets the same message as a request that failed, not requests' own error."""
        resp = _resp()
        resp.raw = Mock(read=Mock(side_effect=requests.ConnectionError('Read timed out')))
        mock_request.return_value = resp
        with pytest.raises(ValueError, match=r'^Pipedrive request failed: ConnectionError on GET /files/7/download$'):
            _instance().file_download({'file_id': 7})

    @patch.object(requests.Session, 'request')
    def test_a_body_over_the_cap_raises_instead_of_coming_back_with_an_added_byte(self, mock_request):
        """The capped read returns the bytes Pipedrive sent or raises; it never pads the body for a later check."""
        mock_request.return_value = _resp(content=b'x' * 11)
        with pytest.raises(ValueError, match='over the 10-byte cap'):
            call_envelope(TEST_TOKEN, 'GET', '/files/7/download', raw=True, max_bytes=10, session=_SESSION)

    @patch.object(requests.Session, 'request')
    def test_a_refused_download_whose_body_breaks_off_names_the_call(self, mock_request):
        """A streamed error body is read inside the request's error handling, so requests' own error never surfaces."""
        resp = _resp(403)
        type(resp).content = property(Mock(side_effect=requests.exceptions.ChunkedEncodingError('incomplete chunk')))
        mock_request.return_value = resp
        with pytest.raises(
            ValueError, match=r'^Pipedrive request failed: ChunkedEncodingError on GET /files/7/download$'
        ):
            _instance().file_download({'file_id': 7})

    @patch('time.sleep')
    @patch.object(requests.Session, 'request')
    def test_a_rate_limited_download_is_closed_before_the_retry(self, mock_request, mock_sleep):
        """A streamed 429 holds its connection until closed; it is closed before the wait, its body kept for the message."""
        limited = _resp(429, headers={'Retry-After': '1'}, text='rate limit')
        mock_request.side_effect = [limited, _resp(content=b'file')]
        assert _instance().file_download({'file_id': 7})
        limited.close.assert_called_once()


# ---------------------------------------------------------------------------
# A few representative request shapes
# ---------------------------------------------------------------------------


class TestRequestShapes:
    @patch.object(requests.Session, 'request')
    def test_deal_list_sends_filters_and_paging(self, mock_request):
        mock_request.return_value = _ok(
            [{'id': 1, 'title': 'Deal'}],
            additional={'pagination': {'more_items_in_collection': True, 'next_start': 50}},
        )
        result = _instance().deal_list({'status': 'open', 'limit': 50, 'start': 0, 'user_id': 3})

        params = mock_request.call_args[1]['params']
        assert params['status'] == 'open'
        assert params['limit'] == 50
        assert params['start'] == 0
        assert params['user_id'] == 3
        assert result['items'][0]['title'] == 'Deal'
        assert result['next_start'] == 50

    @patch.object(requests.Session, 'request')
    def test_person_create_expands_plain_email_strings(self, mock_request):
        mock_request.return_value = _ok({'id': 2, 'name': 'Ada'})
        _instance().person_create({'name': 'Ada', 'email': ['ada@example.com', 'a2@example.com']})

        body = mock_request.call_args[1]['json']
        assert body['email'] == [
            {'value': 'ada@example.com', 'primary': True},
            {'value': 'a2@example.com', 'primary': False},
        ]

    @patch.object(requests.Session, 'request')
    def test_search_unwraps_items(self, mock_request):
        mock_request.return_value = _ok({'items': [{'result_score': 0.9, 'item': {'id': 4, 'title': 'Acme deal'}}]})
        result = _instance().deal_search({'term': 'acme'})
        assert result['items'] == [{'id': 4, 'title': 'Acme deal', 'result_score': 0.9}]

    @patch.object(requests.Session, 'request')
    def test_field_entity_selects_the_endpoint(self, mock_request):
        mock_request.return_value = _ok([])
        _instance(tool_groups=ALL_GROUPS).field_list({'entity': 'organization'})
        assert mock_request.call_args[0][1] == f'{BASE_URL}/organizationFields'

    def test_field_entity_is_validated(self):
        with pytest.raises(ValueError, match='must be one of'):
            _instance(tool_groups=ALL_GROUPS).field_list({'entity': 'spaceship'})

    @patch.object(requests.Session, 'request')
    def test_goal_find_uses_dotted_query_keys(self, mock_request):
        mock_request.return_value = _ok({'goals': []})
        _instance(tool_groups=ALL_GROUPS).goal_find({'assignee_id': 1, 'assignee_type': 'person'})
        params = mock_request.call_args[1]['params']
        assert params['assignee.id'] == 1
        assert params['assignee.type'] == 'person'
        assert 'assignee_id' not in params

    @patch.object(requests.Session, 'request')
    def test_project_list_uses_cursor_pagination(self, mock_request):
        mock_request.return_value = _ok([{'id': 1, 'title': 'P'}], additional={'next_cursor': 'abc'})
        result = _instance(tool_groups=ALL_GROUPS).project_list({'limit': 10})
        assert result['next_cursor'] == 'abc'
        assert mock_request.call_args[1]['params']['limit'] == 10

    @patch.object(requests.Session, 'request')
    def test_file_download_returns_base64(self, mock_request):
        mock_request.return_value = _resp(200, json_data={'success': True}, content=b'hello')
        result = _instance(tool_groups=ALL_GROUPS).file_download({'file_id': 1})
        assert result['content_base64'] == 'aGVsbG8='
        assert result['size'] == 5

    @patch.object(requests.Session, 'request')
    def test_file_download_decodes_on_1_and_refuses_any_other_as_text(self, mock_request):
        """An as_text of true or "true" used to return base64, not the text asked for."""
        mock_request.return_value = _resp(200, json_data={'success': True}, content=b'hello')
        assert _instance(tool_groups=ALL_GROUPS).file_download({'file_id': 1, 'as_text': '1'})['text'] == 'hello'

        for as_text in (True, 'true', 'yes'):
            with pytest.raises(ValueError, match='"as_text" must be "1" \\(text\\) or "0" \\(base64\\)'):
                _instance(tool_groups=ALL_GROUPS).file_download({'file_id': 1, 'as_text': as_text})
        assert mock_request.call_count == 1

    @patch.object(requests.Session, 'request')
    def test_file_download_reads_an_as_text_of_none_as_not_given(self, mock_request):
        """LangChain and Deep Agent pass None for an optional argument the model left out."""
        mock_request.return_value = _resp(200, json_data={'success': True}, content=b'hello')
        result = _instance(tool_groups=ALL_GROUPS).file_download({'file_id': 1, 'as_text': None})
        assert result['content_base64'] == 'aGVsbG8='

    @patch.object(requests.Session, 'request')
    def test_file_create_rejects_bad_base64(self, mock_request):
        with pytest.raises(ValueError, match='not valid base64'):
            _instance(tool_groups=ALL_GROUPS).file_create({'file_name': 'a.txt', 'content_base64': 'not base64!!'})
        mock_request.assert_not_called()

    @patch.object(requests.Session, 'request')
    def test_activity_mark_done_reopens_on_0_and_refuses_any_other_done(self, mock_request):
        """A done of false, "false" or 0.0 used to mark the activity done, the opposite of the request."""
        mock_request.return_value = _ok({'id': 7, 'done': False})
        _instance(tool_groups=ALL_GROUPS).activity_mark_done({'activity_id': 7, 'done': '0'})
        assert mock_request.call_args[1]['json'] == {'done': 0}

        for done in (False, 'false', 0.0):
            with pytest.raises(ValueError, match='"done" must be "0" \\(reopen\\) or "1" \\(done\\)'):
                _instance(tool_groups=ALL_GROUPS).activity_mark_done({'activity_id': 7, 'done': done})
        assert mock_request.call_count == 1

    @patch.object(requests.Session, 'request')
    def test_activity_mark_done_reads_a_done_of_none_as_not_given(self, mock_request):
        """LangChain and Deep Agent pass None for an optional argument the model left out: the activity is marked done."""
        mock_request.return_value = _ok({'id': 7, 'done': True})
        _instance(tool_groups=ALL_GROUPS).activity_mark_done({'activity_id': 7, 'done': None})
        assert mock_request.call_args[1]['json'] == {'done': 1}


class TestNonDictPayloads:
    """Some endpoints answer with a bare list; the cleaner must not assume a dict."""

    @patch.object(requests.Session, 'request')
    def test_team_user_add_accepts_list_payload(self, mock_request):
        mock_request.return_value = _ok([1, 2, 3])
        result = _instance(tool_groups=ALL_GROUPS).team_user_add({'team_id': 1, 'users': [2]})
        assert result == [1, 2, 3]

    @patch.object(requests.Session, 'request')
    def test_note_comment_create_accepts_list_payload(self, mock_request):
        mock_request.return_value = _ok([{'uuid': 'x'}])
        assert _instance().note_comment_create({'note_id': 1, 'content': 'hi'}) == [{'uuid': 'x'}]

    @patch.object(requests.Session, 'request')
    def test_team_user_delete_sends_form_not_json(self, mock_request):
        mock_request.return_value = _ok(True)
        _instance(tool_groups=ALL_GROUPS).team_user_delete({'team_id': 1, 'users': [2]})
        kwargs = mock_request.call_args[1]
        assert kwargs['data'] == {'users': [2]}
        assert kwargs['json'] is None

    @patch.object(requests.Session, 'request')
    def test_role_assignment_delete_sends_form_not_json(self, mock_request):
        mock_request.return_value = _ok(True)
        _instance(tool_groups=ALL_GROUPS).role_assignment_delete({'role_id': 1, 'user_id': 2})
        kwargs = mock_request.call_args[1]
        assert kwargs['data'] == {'user_id': 2}
        assert kwargs['json'] is None

    @patch.object(requests.Session, 'request')
    def test_file_create_sends_multipart(self, mock_request):
        mock_request.return_value = _ok({'id': 5, 'name': 'a.txt'})
        _instance(tool_groups=ALL_GROUPS).file_create(
            {'file_name': 'a.txt', 'content_base64': 'aGVsbG8=', 'deal_id': 3}
        )
        kwargs = mock_request.call_args[1]
        assert kwargs['files']['file'][0] == 'a.txt'
        assert kwargs['files']['file'][1] == b'hello'
        assert kwargs['data'] == {'deal_id': 3}


class TestToolCountGuardRail:
    """The cap counts published tools, warns rather than blocks, and exempts `all`."""

    def test_every_group_has_a_count(self):
        counts = tool_counts_by_group()
        assert set(counts) == ALL_GROUPS
        assert counts['deals'] > counts['permission_sets']  # sizes really are uneven

    def test_published_count_sums_only_selected_groups(self):
        counts = tool_counts_by_group()
        selection = {'deals', 'persons'}
        assert published_tool_count(selection) == counts['deals'] + counts['persons']

    def test_defaults_stay_under_the_limit(self):
        assert published_tool_count(DEFAULT_GROUPS) <= RECOMMENDED_TOOL_LIMIT

    def test_full_surface_exceeds_the_limit(self):
        assert published_tool_count(ALL_GROUPS) > RECOMMENDED_TOOL_LIMIT

    def test_no_warning_for_the_defaults(self):
        assert _oversized_warning(sorted(DEFAULT_GROUPS), DEFAULT_GROUPS) == ''

    def test_warns_when_an_explicit_selection_is_too_large(self):
        msg = _oversized_warning(sorted(ALL_GROUPS), ALL_GROUPS)
        assert str(published_tool_count(ALL_GROUPS)) in msg
        assert str(RECOMMENDED_TOOL_LIMIT) in msg

    @pytest.mark.parametrize('raw', [['all'], 'all', ['*'], ['deals', 'all']])
    def test_all_is_exempt(self, raw):
        assert wants_all_groups(raw) is True
        assert _oversized_warning(raw, ALL_GROUPS) == ''

    def test_listing_every_group_by_name_is_not_exempt(self):
        assert wants_all_groups(sorted(ALL_GROUPS)) is False
        assert _oversized_warning(sorted(ALL_GROUPS), ALL_GROUPS) != ''

    def test_warning_never_reduces_the_published_tools(self):
        """The guard rail is advisory: an oversized selection still publishes everything."""
        published = _instance(tool_groups=ALL_GROUPS)._collect_tool_methods()
        assert len(published) > RECOMMENDED_TOOL_LIMIT


_MANIFEST = json.loads(
    (Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_pipedrive' / 'services.json').read_text(
        encoding='utf-8'
    )
)


class TestToolGroupsField:
    """The manifest drives the config panel; it must not drift from the code.

    The field renders as a multi-select dropdown only when it is an array with
    `uniqueItems: true` and an `items.enum` — RJSF falls back to free-text
    add/remove inputs without them. It must also carry no `ui:widget` override,
    since `checkboxes` would switch the same schema to a checkbox list.
    """

    field = _MANIFEST['propertyDefinitions']['pipedrive.toolGroups']

    def test_renders_as_a_multi_select_dropdown(self):
        assert self.field['type'] == 'array'
        assert self.field['uniqueItems'] is True
        assert self.field['items']['type'] == 'string'

    def test_no_widget_override(self):
        """RJSF defaults an enum array to SelectWidget; any override changes the control."""
        assert 'ui' not in self.field

    def test_every_implemented_group_is_selectable(self):
        values = {option[0] for option in self.field['items']['enum']}
        assert ALL_GROUPS <= values

    def test_no_option_is_an_unknown_group(self):
        values = {option[0] for option in self.field['items']['enum']}
        assert values - ALL_GROUPS == {'all'}, 'only the "all" sentinel may sit outside ALL_GROUPS'

    def test_options_are_unique(self):
        values = [option[0] for option in self.field['items']['enum']]
        assert len(values) == len(set(values))

    def test_labels_carry_the_real_tool_counts(self):
        labels = {option[0]: option[1] for option in self.field['items']['enum']}
        for group, count in tool_counts_by_group().items():
            assert f'({count})' in labels[group], f'{group} label is stale: {labels[group]}'

    def test_default_selection_matches_the_code_default(self):
        assert set(self.field['default']) == DEFAULT_GROUPS

    def test_all_option_advertises_the_full_surface(self):
        labels = {option[0]: option[1] for option in self.field['items']['enum']}
        total = sum(tool_counts_by_group().values()) + 1  # + the request escape hatch
        assert str(total) in labels['all']


class TestSearchUsesApiV2:
    """Pipedrive retired the v1 search routes, and only those routes.

    v1 answered ``/persons/search`` and its siblings with 404 ``Unknown method .``
    (the resource still exists, the action does not) and ``/itemSearch`` with a
    plain 404 ``Not Found``. Every non-search v1 endpoint kept working, so the fix
    is scoped to search — a blanket swap would break the many endpoints that have
    no v2 equivalent.
    """

    @pytest.mark.parametrize(
        ('tool', 'args', 'path'),
        [
            ('person_search', {'term': 'ada'}, '/persons/search'),
            ('organization_search', {'term': 'acme'}, '/organizations/search'),
            ('deal_search', {'term': 'acme'}, '/deals/search'),
            ('lead_search', {'term': 'acme'}, '/leads/search'),
            ('product_search', {'term': 'widget'}, '/products/search'),
            ('item_search', {'term': 'acme'}, '/itemSearch'),
            ('lookup', {'term': 'acme'}, '/itemSearch'),
        ],
    )
    @patch.object(requests.Session, 'request')
    def test_search_tools_target_v2(self, mock_request, tool, args, path):
        mock_request.return_value = _ok({'items': []})
        getattr(_instance(tool_groups=ALL_GROUPS), tool)(args)
        assert mock_request.call_args[0][1] == f'{BASE_URL_V2}{path}'

    @patch.object(requests.Session, 'request')
    def test_item_search_by_field_targets_v2(self, mock_request):
        mock_request.return_value = _ok([])
        _instance(tool_groups=ALL_GROUPS).item_search_by_field(
            {'term': 'acme', 'entity_type': 'person', 'field_key': 'name'}
        )
        assert mock_request.call_args[0][1] == f'{BASE_URL_V2}/itemSearch/field'

    @patch.object(requests.Session, 'request')
    def test_item_search_by_field_uses_the_v2_parameter_names(self, mock_request):
        """v2 renamed ``field_type`` to ``entity_type`` and replaced the ``exact_match`` flag with ``match``."""
        mock_request.return_value = _ok([])
        _instance(tool_groups=ALL_GROUPS).item_search_by_field(
            {'term': 'acme', 'entity_type': 'person', 'field_key': 'name', 'match': 'beginning'}
        )
        params = mock_request.call_args[1]['params']
        assert params['entity_type'] == 'person'
        assert params['field_key'] == 'name'
        assert params['match'] == 'beginning'
        assert 'field_type' not in params
        assert 'exact_match' not in params

    @pytest.mark.parametrize(
        ('tool', 'args', 'path'),
        [
            ('organization_list', {}, '/organizations'),
            ('person_list', {}, '/persons'),
            ('deal_list', {}, '/deals'),
            ('recents_list', {'since_timestamp': '2026-07-16 00:00:00'}, '/recents'),
        ],
    )
    @patch.object(requests.Session, 'request')
    def test_non_search_tools_stay_on_v1(self, mock_request, tool, args, path):
        """Guards against an accidental global version swap."""
        mock_request.return_value = _ok([])
        getattr(_instance(tool_groups=ALL_GROUPS), tool)(args)
        assert mock_request.call_args[0][1] == f'{BASE_URL}{path}'

    def test_v2_base_url_defaults_to_the_generic_host(self):
        assert base_url_v2_for('') == BASE_URL_V2
        assert base_url_v2_for(None) == BASE_URL_V2

    @pytest.mark.parametrize('domain', ['acme', 'acme.pipedrive.com', 'https://acme.pipedrive.com/'])
    def test_v2_base_url_normalises_the_company_domain(self, domain):
        assert base_url_v2_for(domain) == 'https://acme.pipedrive.com/api/v2'

    def test_both_versions_address_the_same_company(self):
        """A domain that resolves differently per version would split one account in two."""
        assert base_url_for('acme').rsplit('/', 1)[0] == base_url_v2_for('acme').rsplit('/', 1)[0]


class TestCursorPagination:
    """v2 replaced v1's numeric offset with an opaque cursor.

    Running a v2 response through the v1 :func:`paginated` would read the absent
    ``additional_data.pagination`` key, report a single page, and silently hide
    every result after the first — hence the separate helpers.
    """

    def test_paging_params_v2_never_sends_start(self):
        assert 'start' not in paging_params_v2({'start': 40, 'limit': 10})

    def test_paging_params_v2_passes_the_cursor_through_trimmed(self):
        assert paging_params_v2({'cursor': ' abc123 '})['cursor'] == 'abc123'

    def test_paging_params_v2_omits_a_blank_cursor(self):
        assert 'cursor' not in paging_params_v2({'cursor': '   '})
        assert 'cursor' not in paging_params_v2({})

    def test_paging_params_v2_clamps_limit(self):
        assert paging_params_v2({'limit': MAX_LIMIT + 1})['limit'] == MAX_LIMIT
        assert paging_params_v2({'limit': 0})['limit'] == 1

    def test_paginated_v2_surfaces_next_cursor(self):
        out = paginated_v2({'additional_data': {'next_cursor': 'abc'}}, [1, 2])
        assert out['next_cursor'] == 'abc'
        assert out['count'] == 2
        assert out['more_items_in_collection'] is True
        assert 'next_start' not in out

    def test_paginated_v2_reports_the_last_page(self):
        out = paginated_v2({'additional_data': {'next_cursor': None}}, [1])
        assert out['next_cursor'] is None
        assert out['more_items_in_collection'] is False

    def test_paginated_v2_tolerates_a_missing_envelope(self):
        out = paginated_v2(None, [])
        assert out == {'items': [], 'count': 0, 'more_items_in_collection': False, 'next_cursor': None}

    def test_v2_schema_advertises_cursor_and_v1_still_advertises_start(self):
        """The schema is rendered verbatim into the agent prompt, so the wrong key invites dead calls."""
        assert 'cursor' in PAGING_V2()
        assert 'start' not in PAGING_V2()
        assert 'start' in PAGING()
        assert 'cursor' not in PAGING()

    @patch.object(requests.Session, 'request')
    def test_a_search_round_trips_the_cursor(self, mock_request):
        mock_request.return_value = _ok({'items': []}, additional={'next_cursor': 'page2'})
        result = _instance().person_search({'term': 'ada', 'cursor': 'page1'})
        assert mock_request.call_args[1]['params']['cursor'] == 'page1'
        assert result['next_cursor'] == 'page2'


# ---------------------------------------------------------------------------
# Every field that carries a time of day names its zone
# ---------------------------------------------------------------------------
# The rule, the bug behind it and the audit's own tests live with the helper:
# nodes/test/zone_audit.py and nodes/test/test_zone_audit.py. What is this
# node's own is the verdict and its exemptions.


class TestEveryTimeFieldNamesItsZone:
    #: A LENGTH, not an instant. "A two-hour meeting" is 02:00 in every zone
    #: there is, and converting it would turn a duration into a wrong duration.
    #: Exempt by decision rather than by the matcher missing it, and scoped to
    #: the two tools that publish it.
    ALLOWED = ('activity_create.duration', 'activity_update.duration')

    def test_no_published_parameter_describes_a_time_without_saying_which_zone(self):
        assert audit_time_fields(IInstance, self.ALLOWED) == []


# ---------------------------------------------------------------------------
# The write gate, the tool groups and the raw-request switch are the node's settings
#
# A call of a published pipeline must not be able to turn writes or the raw request
# tool back on, or publish a group the node did not, with the builder's token, so
# all three are read once from the control's config at its start and never from a
# call's settings.
# ---------------------------------------------------------------------------

#: The three settings that decide what a call may do with the node's token.
_SURFACE_KEYS = ('readOnly', 'toolGroups', 'allowRawRequest')


def _started(config) -> IGlobal:
    """A control started on ``config``, its warnings captured on ``.warned``."""
    glb = IGlobal()
    glb.config = config
    with patch.object(sys.modules[IGlobal.__module__], 'warning') as warned:
        glb.beginGlobal()
    glb.warned = warned
    return glb


def _call_on(glb, **settings):
    """One call of the control ``glb`` whose own settings say ``settings`` (the old parameters)."""
    inst = IInstance.__new__(IInstance)
    inst.IGlobal = glb
    inst.settings = types.SimpleNamespace(**settings)
    return inst


class TestTheSurfaceIsTheNodesSetting:
    def test_the_settings_come_from_the_configuration(self):
        glb = _started(_config(readOnly=True, toolGroups=['deals'], allowRawRequest=False))
        try:
            assert (glb.read_only, glb.tool_groups, glb.allow_raw_request) == (True, frozenset({'deals'}), False)
        finally:
            glb.endGlobal()

        glb = _started(_config(readOnly=False, toolGroups=['all'], allowRawRequest=True))
        try:
            assert (glb.read_only, glb.tool_groups, glb.allow_raw_request) == (False, ALL_GROUPS, True)
        finally:
            glb.endGlobal()

    @pytest.mark.parametrize(
        ('stored', 'expected'),
        [
            # Absent and None take the schema's defaults: writes on, the raw tool published
            ({}, (False, True)),
            ({'readOnly': None, 'allowRawRequest': None}, (False, True)),
            ({'readOnly': False, 'allowRawRequest': False}, (False, False)),
            ({'readOnly': True, 'allowRawRequest': True}, (True, True)),
        ],
        ids=['absent', 'none', 'false', 'true'],
    )
    def test_each_switch_reads_through_the_resolved_view(self, stored, expected):
        """``(read_only, allow_raw_request)`` as a control starts with them: its stored config, the real view."""
        from test.framework.controls import control_config

        glb = _started(control_config('rocketride.tool_pipedrive', {'connection': 'Pipedrive', **stored}))
        try:
            assert (glb.read_only, glb.allow_raw_request) == expected
        finally:
            glb.endGlobal()

    def test_they_are_no_longer_parameters_a_call_may_send(self):
        """The definition flags none of them as a parameter, so a call's params naming one are refused."""
        from rocketlib.config import ConfigError
        from test.framework.controls import resolved_config

        sent = {'readOnly': False, 'toolGroups': ['all'], 'allowRawRequest': True}
        for key in _SURFACE_KEYS:
            assert 'param' not in _MANIFEST['propertyDefinitions'][f'pipedrive.{key}']
            with pytest.raises(ConfigError):
                resolved_config('rocketride.tool_pipedrive', {'connection': 'Pipedrive'}).overlay({key: sent[key]})

    def test_the_server_refuses_a_call_that_sends_one_before_the_engine(self):
        """
        The server's own per-call filter refuses each of them by name, so no call carrying one reaches the node.

        The node reads none of them from a call; this is where such a call stops (``resolve_call_params``, which
        ``task_control.resolve_params`` runs for every submitted call).
        """
        from ai.common.parameters import resolve_call_params

        pipeline = {
            'schema': 2,
            'components': [
                {'id': 'pd_1', 'provider': 'rocketride.tool_pipedrive', 'config': {'connection': 'Pipedrive'}}
            ],
        }
        sent = {'readOnly': False, 'toolGroups': ['all'], 'allowRawRequest': True}
        for key in _SURFACE_KEYS:
            per_node, errors = resolve_call_params(pipeline, {'widen': f'pd_1.{key}'}, {'widen': sent[key]})
            assert per_node == {}, key
            assert [error['name'] for error in errors] == ['widen'], key
            assert 'is not a parameter of this node' in errors[0]['reason'], key

    @patch('requests.Session.request')
    def test_a_call_that_sends_the_old_parameters_cannot_widen_the_surface(self, mock_request):
        """The node reads none of them from a call: settings that carried them (the server refuses such a call first) change nothing."""
        glb = _started(_config(readOnly=True, toolGroups=['deals'], allowRawRequest=False))
        try:
            call = _call_on(glb, readOnly=False, toolGroups=['all'], allowRawRequest=True)
            published = set(call._collect_tool_methods())
            assert 'deal_list' in published
            assert 'request' not in published
            assert 'lead_list' not in published and 'webhook_create' not in published
            with pytest.raises(ValueError, match='read-only mode'):
                call._require_write()
            with pytest.raises(ValueError, match='read-only mode'):
                call.deal_delete_bulk({'ids': [1, 2]})
            with pytest.raises(ValueError, match='read-only mode'):
                call.request({'method': 'POST', 'path': '/goals', 'body': {}})
        finally:
            glb.endGlobal()
        mock_request.assert_not_called()

    @pytest.mark.parametrize(
        'config',
        [
            _Config(),
            _Config(readOnly=None, toolGroups=None, allowRawRequest=None),
        ],
        ids=['absent', 'none'],
    )
    def test_absent_or_none_keeps_the_narrower_choice(self, config):
        """Only an explicit false allows writes and only an explicit true publishes the request tool."""
        glb = _started(config)
        try:
            assert (glb.read_only, glb.tool_groups, glb.allow_raw_request) == (True, DEFAULT_GROUPS, False)
            assert 'request' not in _call_on(glb)._collect_tool_methods()
        finally:
            glb.endGlobal()

    @pytest.mark.parametrize(
        'groups',
        ['deals', 42, {'deals': True}, ['deals', 7], ['deals', 'nope'], ['nope'], [''], ['deals', '  ']],
        ids=['string', 'number', 'object', 'non-string-entry', 'one-unknown', 'all-unknown', 'blank', 'one-blank'],
    )
    def test_a_malformed_tool_groups_value_fails_the_start(self, groups):
        """The start fails with a sentence naming the setting, never its value, before any session is opened."""
        glb = IGlobal()
        glb.config = _config(toolGroups=groups)
        with pytest.raises(Exception, match='toolGroups must list tool groups') as raised:
            glb.beginGlobal()
        assert 'nope' not in str(raised.value)
        assert glb.session is None

    def test_an_oversized_selection_warns_once_at_start_and_still_publishes(self):
        glb = _started(_config(toolGroups=sorted(ALL_GROUPS)))
        try:
            glb.warned.assert_called_once()
            assert glb.tool_groups == ALL_GROUPS
            assert len(_call_on(glb)._collect_tool_methods()) > RECOMMENDED_TOOL_LIMIT
        finally:
            glb.endGlobal()

        # "all" is an explicit opt-in to the whole surface: no warning
        glb = _started(_config(toolGroups=['all']))
        try:
            assert not glb.warned.called
        finally:
            glb.endGlobal()


def test_a_cookie_set_on_a_redirect_does_not_reach_the_host_it_redirects_to():
    """The hop is the half a session's own policy never covered, and this reads the real hop.

    ``requests`` prepares every request with a cookie store of its own under the DEFAULT policy,
    so a 302's ``Set-Cookie`` was extracted into THAT store and sent on to the host the redirect
    named, while the session's own store stayed empty -- which is why the store being empty
    afterwards, asserted in the test below, never said anything about the hop. This session holds
    every store it makes to the refusing policy now.
    """
    glb = IGlobal()
    glb.config = _config()
    glb.beginGlobal()
    session = glb.session
    try:
        with redirect_server() as (base, seen):
            assert session.get(base + '/login', timeout=5).status_code == 200
        assert seen == [('/login', None), ('/home', None)]
        assert len(session.cookies) == 0
    finally:
        glb.endGlobal()


def test_session_is_built_once_at_start_and_closed_at_end():
    """The one session is opened at start; two tool calls send through it; endGlobal closes it."""
    glb = IGlobal()
    glb.config = _config()
    glb.beginGlobal()
    session = glb.session
    assert isinstance(session, requests.Session)
    assert session.trust_env is False
    # A cookie a response sets is not kept, so nothing of one call reaches the next
    sent = requests.Request('GET', 'https://api.pipedrive.com/v1/deals').prepare()
    cookie = requests.cookies.create_cookie('sid', 'one-caller', domain='api.pipedrive.com')
    session.cookies.set_cookie_if_ok(cookie, requests.cookies.MockRequest(sent))
    assert len(session.cookies) == 0

    inst = _instance()
    inst.IGlobal = glb
    with patch.object(session, 'request', return_value=_ok({'id': 1, 'title': 'Deal'})) as request:
        inst.deal_get({'deal_id': 1})
        inst.deal_get({'deal_id': 1})
    assert request.call_count == 2
    assert glb.session is session

    with patch.object(session, 'close') as close:
        glb.endGlobal()
    close.assert_called_once_with()
    assert glb.session is None
