# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for tool_crustdata (no network, no engine runtime).

Bootstrap mirrors test_pipedrive.py: inject lightweight stubs for the engine
runtime modules ONLY if absent, import the module under test, then drop the
stubs so they never leak into a shared pytest session. The node sends
through its control's client (``IGlobal.client``, an httpx client on its
connection at the egress proxy): a stand-in whose ``request`` is mocked per
test answers with real ``httpx.Response`` objects or raises real httpx
errors, so the retry/error-mapping logic runs against real exception types. `post_with_retry` is loaded directly from
its source file (bypassing the stubbed `ai`/`ai.common` packages) so the node
exercises the same tenacity-based retry policy production uses, rather than a
re-implementation of it.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src' / 'nodes'))

_REPO_ROOT = Path(__file__).resolve().parents[3]
_HTTP_RETRY_PATH = _REPO_ROOT / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils' / 'http_retry.py'
_TOOL_ARGS_PATH = _REPO_ROOT / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils' / 'tool_args.py'

_STUB_MODULE_NAMES = ('rocketlib', 'ai', 'ai.common', 'ai.common.utils', 'ai.egress', 'ai.egress.client')


def _load_real_post_with_retry():
    """Load the real ``post_with_retry`` straight from its source file.

    Independent of the ``ai``/``ai.common`` package stubs below — http_retry.py
    only imports ``httpx``, ``requests`` and ``tenacity``, all real — so retry/backoff
    behavior under test is the actual production implementation.
    """
    spec = importlib.util.spec_from_file_location('_real_ai_common_utils_http_retry', _HTTP_RETRY_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.post_with_retry


def _load_real_optional_str_list():
    """Load the production optional list validator without importing ai.common."""
    spec = importlib.util.spec_from_file_location('_real_ai_common_utils_tool_args', _TOOL_ARGS_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.optional_str_list


def _install_stubs() -> None:
    mod_rl = types.ModuleType('rocketlib')

    def mock_tool_function(*args, **kwargs):
        def decorator(fn):
            fn.__tool_meta__ = kwargs
            return fn

        return decorator

    mod_rl.tool_function = mock_tool_function

    class IInstanceBase:
        pass

    class IGlobalBase:
        pass

    mod_rl.IInstanceBase = IInstanceBase
    mod_rl.IGlobalBase = IGlobalBase
    mod_rl.OPEN_MODE = Mock()
    mod_rl.debug = Mock()
    mod_rl.warning = Mock()
    mod_rl.error = Mock()
    sys.modules['rocketlib'] = mod_rl

    sys.modules['ai'] = types.ModuleType('ai')
    sys.modules['ai.common'] = types.ModuleType('ai.common')

    mod_utils = types.ModuleType('ai.common.utils')

    def normalize_tool_input(value, **kwargs):
        return value if isinstance(value, dict) else {}

    mod_utils.normalize_tool_input = normalize_tool_input
    mod_utils.optional_str_list = _load_real_optional_str_list()
    mod_utils.post_with_retry = _load_real_post_with_retry()
    sys.modules['ai.common.utils'] = mod_utils

    # IGlobal builds its client with http_client; these tests hand the instance a stand-in instead
    sys.modules['ai.egress'] = types.ModuleType('ai.egress')
    mod_client = types.ModuleType('ai.egress.client')
    mod_client.http_client = Mock()
    # No answer here is the proxy's refusal: test_crustdata_egress reads one with the real helper
    mod_client.proxy_refusal = lambda response: None
    sys.modules['ai.egress.client'] = mod_client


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
    from tool_crustdata.IInstance import (
        COMPANY_SEARCH_PATH,
        CRUSTDATA_API_VERSION,
        PERSON_SEARCH_PATH,
        IInstance,
        _coerce_limit,
        _crustdata_headers,
        _extract_records,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _StandInClient:
    """
    The control's client as the node sees it through ``http_retry``: a request built, then sent.

    Each test patches ``request``, which receives each send exactly as
    ``client.request(method, url, **kwargs)`` would.
    """

    def request(self, method, url, **kwargs):
        raise AssertionError('each test patches request')

    def build_request(self, method, url, **kwargs):
        return method, url, kwargs

    def send(self, built, **options):
        method, url, kwargs = built
        return self.request(method, url, **kwargs)


#: The control's client as the node sees it: each test patches its ``request``.
_CLIENT = _StandInClient()


def _resp(status=200, *, json_data=None):
    """A real httpx response (a body that is not JSON when ``json_data`` is None)."""
    request = httpx.Request('POST', 'http://127.0.0.1:7480/h/crustdata/company/search')
    if json_data is None:
        return httpx.Response(status, text='no json', request=request)
    return httpx.Response(status, json=json_data, request=request)


def _instance(default_limit=10):
    """Build an IInstance without running the engine lifecycle, on the stand-in client."""
    inst = IInstance.__new__(IInstance)
    glob = Mock()
    glob.client = _CLIENT
    # The default page size is this call's setting (the stubbed base has no settings door of its own)
    inst.settings = types.SimpleNamespace(defaultLimit=default_limit)
    inst.IGlobal = glob
    return inst


_A_CONDITION = {'field': 'basic_info.primary_domain', 'type': '=', 'value': 'acme.com'}


# ---------------------------------------------------------------------------
# _extract_records — response-envelope parsing
# ---------------------------------------------------------------------------


class TestExtractRecords:
    def test_finds_the_verified_key_for_the_endpoint_that_was_called(self):
        assert _extract_records({'companies': [{'name': 'Acme'}]}, 'companies') == [{'name': 'Acme'}]
        assert _extract_records({'profiles': [{'name': 'Jane'}]}, 'profiles') == [{'name': 'Jane'}]

    @pytest.mark.parametrize('key', ['results', 'data'])
    def test_falls_back_to_other_plausible_keys(self, key):
        body = {key: [{'name': 'Acme'}]}
        assert _extract_records(body, 'companies') == [{'name': 'Acme'}]

    def test_verified_key_wins_over_fallback_keys(self):
        body = {'results': [{'name': 'wrong'}], 'companies': [{'name': 'right'}]}
        assert _extract_records(body, 'companies') == [{'name': 'right'}]

    def test_accepts_a_bare_top_level_list(self):
        assert _extract_records([{'name': 'Acme'}], 'companies') == [{'name': 'Acme'}]

    def test_drops_non_dict_items_rather_than_raising(self):
        body = {'companies': ['oops', None, 42, {'name': 'Acme'}]}
        assert _extract_records(body, 'companies') == [{'name': 'Acme'}]

    def test_unrecognized_shape_returns_empty_not_an_error(self):
        assert _extract_records({'totally_unexpected_key': [{'name': 'Acme'}]}, 'companies') == []
        assert _extract_records('not even a dict or list', 'companies') == []
        assert _extract_records(None, 'companies') == []


# ---------------------------------------------------------------------------
# _coerce_limit - the agent's per-call limit must degrade gracefully, not raise out of a tool call
# ---------------------------------------------------------------------------


class TestCoerceLimit:
    def test_valid_int_within_range_passes_through(self):
        assert _coerce_limit(50) == 50

    def test_none_falls_back_to_the_default(self):
        assert _coerce_limit(None) == 10
        assert _coerce_limit(None, default=25) == 25

    def test_empty_string_falls_back_to_the_default(self):
        assert _coerce_limit('') == 10

    def test_non_numeric_string_falls_back_to_the_default(self):
        assert _coerce_limit('not-a-number') == 10

    def test_bool_does_not_become_1_or_0(self):
        assert _coerce_limit(True) == 10
        assert _coerce_limit(False) == 10

    def test_numeric_string_is_coerced(self):
        assert _coerce_limit('42') == 42

    def test_out_of_range_values_are_clamped(self):
        assert _coerce_limit(5000) == 1000
        assert _coerce_limit(0) == 1
        assert _coerce_limit(-5) == 1


# ---------------------------------------------------------------------------
# _crustdata_headers
# ---------------------------------------------------------------------------


def test_headers_carry_the_pinned_api_version_and_no_key():
    headers = _crustdata_headers()
    # The proxy writes the connection's key: the node sends none
    assert 'authorization' not in headers
    assert headers['x-api-version'] == CRUSTDATA_API_VERSION
    assert headers['content-type'] == 'application/json'


# ---------------------------------------------------------------------------
# company_search / person_search — request construction and error handling
# ---------------------------------------------------------------------------


class TestSearchValidation:
    def test_missing_filters_is_rejected_before_any_request(self):
        inst = _instance()
        out = inst.company_search({})
        assert out['success'] is False
        assert out['results'] == []
        assert 'filters' in out['error']

    def test_empty_filters_list_is_rejected(self):
        inst = _instance()
        out = inst.person_search({'filters': []})
        assert out['success'] is False
        assert 'filters' in out['error']

    def test_non_list_filters_is_rejected(self):
        inst = _instance()
        out = inst.company_search({'filters': 'not-a-list'})
        assert out['success'] is False

    @pytest.mark.parametrize(
        'fields',
        ['name', {}, [], ['name', 42], ['name', '   ']],
    )
    @pytest.mark.parametrize('method_name', ['company_search', 'person_search'])
    def test_invalid_fields_are_rejected_before_any_request(self, fields, method_name):
        inst = _instance()

        with patch.object(_CLIENT, 'request') as mock_post:
            out = getattr(inst, method_name)({'filters': [_A_CONDITION], 'fields': fields})

        assert out['success'] is False
        assert 'fields' in out['error']
        mock_post.assert_not_called()


class TestToolSchemas:
    def test_operator_sets_are_endpoint_specific(self):
        company_filters = IInstance.company_search.__tool_meta__['input_schema']['properties']['filters']
        person_filters = IInstance.person_search.__tool_meta__['input_schema']['properties']['filters']

        company_operators = company_filters['items']['properties']['type']['enum']
        person_condition = person_filters['items']['oneOf'][0]
        person_operators = person_condition['properties']['type']['enum']

        assert 'has_all' not in company_operators
        assert '(!)' not in company_operators
        assert 'has_all' in person_operators
        assert '(!)' in person_operators

    def test_person_schema_advertises_bounded_all_of_groups(self):
        person_filters = IInstance.person_search.__tool_meta__['input_schema']['properties']['filters']
        all_of = person_filters['items']['oneOf'][1]

        assert all_of['properties']['op']['enum'] == ['all_of']
        children = all_of['properties']['conditions']
        assert children['minItems'] == 1

        direct_condition, subgroup = children['items']['oneOf']
        direct_operators = direct_condition['properties']['type']['enum']
        assert subgroup['properties']['op']['enum'] == ['and', 'or']
        assert subgroup['properties']['conditions']['items'] == direct_condition
        for unsupported in ('!=', 'not_in', 'is_null', 'geo_exclude', 'has_all', '(!)'):
            assert unsupported not in direct_operators

    @pytest.mark.parametrize('method_name', ['company_search', 'person_search'])
    def test_fields_are_advertised_as_nonempty_strings(self, method_name):
        schema = getattr(IInstance, method_name).__tool_meta__['input_schema']
        fields = schema['properties']['fields']

        assert fields['type'] == ['array', 'null']
        assert fields['minItems'] == 1
        assert fields['items']['type'] == 'string'
        assert fields['items']['pattern'] == r'.*\S.*'


class TestSearchFields:
    @pytest.mark.parametrize(
        ('method_name', 'response_key'),
        [('company_search', 'companies'), ('person_search', 'profiles')],
    )
    def test_fields_are_forwarded_unchanged(self, method_name, response_key):
        fields = ['basic_info.name', 'basic_info.primary_domain', 'basic_info.name']
        expected_fields = fields.copy()
        inst = _instance()

        with patch.object(_CLIENT, 'request') as mock_post:
            mock_post.return_value = _resp(200, json_data={response_key: []})
            out = getattr(inst, method_name)({'filters': [_A_CONDITION], 'fields': fields})

        assert out['success'] is True
        assert mock_post.call_args.kwargs['json']['fields'] == expected_fields

    @pytest.mark.parametrize(
        ('method_name', 'response_key'),
        [('company_search', 'companies'), ('person_search', 'profiles')],
    )
    @pytest.mark.parametrize('optional_args', [{}, {'fields': None}])
    def test_fields_are_omitted_when_absent_or_null(self, method_name, response_key, optional_args):
        inst = _instance()

        with patch.object(_CLIENT, 'request') as mock_post:
            mock_post.return_value = _resp(200, json_data={response_key: []})
            out = getattr(inst, method_name)({'filters': [_A_CONDITION], **optional_args})

        assert out['success'] is True
        assert 'fields' not in mock_post.call_args.kwargs['json']

    def test_person_all_of_group_is_forwarded_unchanged(self):
        nested_group = {
            'op': 'all_of',
            'conditions': [
                {
                    'op': 'and',
                    'conditions': [
                        {
                            'field': 'experience.employment_details.current.title',
                            'type': '=',
                            'value': 'Engineer',
                        },
                        {
                            'field': 'experience.employment_details.current.company_name',
                            'type': '=',
                            'value': 'Acme',
                        },
                    ],
                }
            ],
        }
        filters = [_A_CONDITION, nested_group]
        expected_filters = deepcopy(filters)
        inst = _instance()

        with patch.object(_CLIENT, 'request') as mock_post:
            mock_post.return_value = _resp(200, json_data={'profiles': []})
            out = inst.person_search({'filters': filters})

        assert out['success'] is True
        assert out['filters'] == expected_filters
        assert mock_post.call_args.kwargs['json']['filters'] == {
            'op': 'and',
            'conditions': expected_filters,
        }


class TestSearchRequests:
    @patch.object(_CLIENT, 'request')
    def test_company_search_hits_the_company_endpoint_and_wraps_filters_in_the_op_group(self, mock_post):
        mock_post.return_value = _resp(200, json_data={'companies': [{'name': 'Acme'}], 'total_count': 1})
        inst = _instance()

        out = inst.company_search({'filters': [_A_CONDITION]})

        assert out == {
            'success': True,
            'filters': [_A_CONDITION],
            'count': 1,
            'results': [{'name': 'Acme'}],
            'total_count': 1,
        }
        call_kwargs = mock_post.call_args
        assert call_kwargs.args == ('POST', COMPANY_SEARCH_PATH)
        assert call_kwargs.kwargs['timeout'] == 30
        assert call_kwargs.kwargs['json'] == {
            'filters': {'op': 'and', 'conditions': [_A_CONDITION]},
            'limit': 10,
        }
        assert 'authorization' not in call_kwargs.kwargs['headers']
        assert call_kwargs.kwargs['headers']['x-api-version'] == CRUSTDATA_API_VERSION

    @patch.object(_CLIENT, 'request')
    def test_person_search_hits_the_person_endpoint(self, mock_post):
        mock_post.return_value = _resp(200, json_data={'profiles': []})
        inst = _instance()

        out = inst.person_search({'filters': [_A_CONDITION]})

        assert out['success'] is True
        assert mock_post.call_args.args == ('POST', PERSON_SEARCH_PATH)

    @patch.object(_CLIENT, 'request')
    def test_match_selects_the_op_and_defaults_to_and(self, mock_post):
        mock_post.return_value = _resp(200, json_data={'companies': []})
        inst = _instance()

        inst.company_search({'filters': [_A_CONDITION], 'match': 'or'})
        assert mock_post.call_args.kwargs['json']['filters']['op'] == 'or'

        inst.company_search({'filters': [_A_CONDITION], 'match': 'not-a-real-op'})
        assert mock_post.call_args.kwargs['json']['filters']['op'] == 'and'

    @patch.object(_CLIENT, 'request')
    def test_all_of_is_never_sent_as_the_top_level_op(self, mock_post):
        """all_of is a person-search-only nested-array operator (constrained to one
        employment/education field path, no negation, no further nesting) -- not a
        generic combinator. Company search's op enum doesn't have it at all. Treat
        it like any other invalid match value: fall back to 'and'.
        """
        mock_post.return_value = _resp(200, json_data={'companies': []})
        inst = _instance()

        inst.company_search({'filters': [_A_CONDITION], 'match': 'all_of'})

        assert mock_post.call_args.kwargs['json']['filters']['op'] == 'and'

    @patch.object(_CLIENT, 'request')
    def test_sorts_and_cursor_are_forwarded_when_provided(self, mock_post):
        mock_post.return_value = _resp(200, json_data={'companies': []})
        inst = _instance()

        inst.company_search(
            {
                'filters': [_A_CONDITION],
                'sorts': [{'field': 'crustdata_company_id', 'order': 'asc'}],
                'cursor': 'abc123',
            }
        )

        sent = mock_post.call_args.kwargs['json']
        assert sent['sorts'] == [{'field': 'crustdata_company_id', 'order': 'asc'}]
        assert sent['cursor'] == 'abc123'

    @patch.object(_CLIENT, 'request')
    def test_cursor_and_sorts_are_omitted_when_not_provided(self, mock_post):
        mock_post.return_value = _resp(200, json_data={'companies': []})
        inst = _instance()

        inst.company_search({'filters': [_A_CONDITION]})

        sent = mock_post.call_args.kwargs['json']
        assert 'cursor' not in sent
        assert 'sorts' not in sent

    @patch.object(_CLIENT, 'request')
    def test_next_cursor_is_surfaced_when_the_response_has_more_pages(self, mock_post):
        mock_post.return_value = _resp(200, json_data={'companies': [], 'next_cursor': 'xyz789', 'total_count': 500})
        inst = _instance()

        out = inst.company_search({'filters': [_A_CONDITION]})

        assert out['next_cursor'] == 'xyz789'
        assert out['total_count'] == 500

    @patch.object(_CLIENT, 'request')
    def test_limit_is_clamped_to_the_documented_range(self, mock_post):
        mock_post.return_value = _resp(200, json_data={'companies': []})
        inst = _instance()

        inst.company_search({'filters': [_A_CONDITION], 'limit': 5000})
        assert mock_post.call_args.kwargs['json']['limit'] == 1000

        inst.company_search({'filters': [_A_CONDITION], 'limit': 0})
        assert mock_post.call_args.kwargs['json']['limit'] == 1

    @patch.object(_CLIENT, 'request')
    def test_bool_limit_does_not_become_1_or_0(self, mock_post):
        """Bool is a subclass of int in Python; {'limit': True} must not silently become 1."""
        mock_post.return_value = _resp(200, json_data={'companies': []})
        inst = _instance(default_limit=25)

        inst.company_search({'filters': [_A_CONDITION], 'limit': True})
        assert mock_post.call_args.kwargs['json']['limit'] == 25

    @patch('tenacity.nap.time.sleep', return_value=None)
    @patch.object(_CLIENT, 'request')
    def test_retries_on_429_then_succeeds(self, mock_post, _sleep):
        mock_post.side_effect = [_resp(429), _resp(200, json_data={'companies': [{'name': 'Acme'}]})]
        inst = _instance()

        out = inst.company_search({'filters': [_A_CONDITION]})

        assert out['success'] is True
        assert mock_post.call_count == 2

    @patch('tenacity.nap.time.sleep', return_value=None)
    @patch.object(_CLIENT, 'request')
    def test_retries_on_5xx_then_gives_up_after_max_retries(self, mock_post, _sleep):
        mock_post.return_value = _resp(503)
        inst = _instance()

        out = inst.company_search({'filters': [_A_CONDITION]})

        assert out['success'] is False
        assert mock_post.call_count == 4  # initial attempt + 3 retries (post_with_retry's max_attempts=4)

    @patch('tenacity.nap.time.sleep', return_value=None)
    @patch.object(_CLIENT, 'request')
    def test_timeout_is_reported_as_a_structured_error_not_raised(self, mock_post, _sleep):
        mock_post.side_effect = httpx.ReadTimeout('timed out')
        inst = _instance()

        out = inst.company_search({'filters': [_A_CONDITION]})

        assert out['success'] is False
        assert 'Timeout' in out['error']
        assert mock_post.call_count == 4

    @patch('tenacity.nap.time.sleep', return_value=None)
    @patch.object(_CLIENT, 'request')
    def test_connection_error_is_reported_as_a_structured_error(self, mock_post, _sleep):
        """A connection error is transient transport failure, not a hard fail on the
        first attempt — post_with_retry must retry it like it retries Timeout, so this
        asserts the retry actually happened rather than asserting immediate failure.
        """
        mock_post.side_effect = httpx.ConnectError('dns failure')
        inst = _instance()

        out = inst.person_search({'filters': [_A_CONDITION]})

        assert out['success'] is False
        assert out['results'] == []
        assert mock_post.call_count == 4
