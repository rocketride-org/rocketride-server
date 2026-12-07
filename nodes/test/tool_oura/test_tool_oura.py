# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Unit tests for tool_oura (no network).

The node's token is its Oura connection's, fetched inside a request with
``self.server.credentials('oura')`` and kept, as the client built from it, in
the binding's store (``self.binding``). Both of those are the engine half of
the credential call, not landed yet: the tests of that path are written
against their fixed names and skipped with the reason below. Everything else
(the client built from the fields, the calls on it, the tools) runs today.
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

#: Why the tests of the fetch-and-keep path are skipped until the engine half lands
NEEDS_SURFACE = 'needs rocketlib credentials()/FakeBinding (credential call engine half, not landed)'

# ---------------------------------------------------------------------------
# Bootstrap: when run under a bare interpreter that lacks the engine runtime,
# inject lightweight stubs ONLY for modules that are not already present,
# import the module under test, then REMOVE the stubs we added. Restoring is
# essential: under the full `builder nodes:test-full` run these modules are
# real and shared across the whole pytest session, so a leaked MagicMock stub
# would break unrelated nodes' tests. The pure helpers under test hold no
# runtime dependency on the stubbed modules, so dropping the stubs after
# import is safe.
# ---------------------------------------------------------------------------

import importlib

# Add nodes/src to sys.path so `nodes.tool_oura.oura_client` is resolvable.
_NODES_SRC = Path(__file__).resolve().parents[2] / 'src'
if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))


def _build_import_stubs():
    """Return {module_name: stub} for the deps needed only to import the module.

    Importing ``nodes.tool_oura.oura_client`` first imports the ``nodes`` and
    ``nodes.tool_oura`` packages, whose __init__ modules pull in the engine
    runtime (depends, rocketlib, ai.common) — stub all of it. httpx is real:
    the client is built and its errors are raised as httpx's own.
    """
    # The real base: its ``config`` property resolves self.glb.connConfig against the engine's
    # schema for tool_oura (rocketlib.filters is never stubbed); the stub stands in for the rest.
    from rocketlib.filters import IGlobalBase

    rocketlib = MagicMock()
    rocketlib.IInstanceBase = object  # must be a real class for inheritance
    rocketlib.IGlobalBase = IGlobalBase
    rocketlib.engine = importlib.import_module('rocketlib.engine')
    rocketlib.config = importlib.import_module('rocketlib.config')
    rocketlib.tool_function = lambda **kwargs: lambda f: f  # pass-through decorator
    rocketlib.debug = lambda *a, **kw: None
    rocketlib.error = lambda *a, **kw: None
    rocketlib.warning = lambda *a, **kw: None
    rocketlib.OPEN_MODE = MagicMock()

    depends = MagicMock()
    depends.load_depends = lambda *a, **kw: None

    ai_common_utils = MagicMock()
    ai_common_utils.normalize_tool_input = lambda args, **kw: args if isinstance(args, dict) else {}
    ai_common_utils.require_str = lambda args, key, **kw: str(args[key])
    # Fail loudly rather than silently returning a MagicMock if a test reaches
    # the network layer without patching it.
    ai_common_utils.get_with_retry = MagicMock(side_effect=AssertionError('get_with_retry must be patched in tests'))

    return {
        'rocketlib': rocketlib,
        'depends': depends,
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.utils': ai_common_utils,
    }


_added_stubs = []
for _name, _stub in _build_import_stubs().items():
    if _name not in sys.modules:
        sys.modules[_name] = _stub
        _added_stubs.append(_name)

mod = importlib.import_module('nodes.tool_oura.oura_client')
glb_mod = importlib.import_module('nodes.tool_oura.IGlobal')
inst_mod = importlib.import_module('nodes.tool_oura.IInstance')

# Drop the stubs we injected so they never leak into the shared pytest session.
for _name in _added_stubs:
    sys.modules.pop(_name, None)


# ---------------------------------------------------------------------------
# resolve_date_range
# ---------------------------------------------------------------------------


def test_resolve_date_range_explicit():
    start, end = mod.resolve_date_range({'start_date': '2026-07-01', 'end_date': '2026-07-08'})
    assert start == '2026-07-01'
    assert end == '2026-07-08'


def test_resolve_date_range_defaults_to_last_week():
    start, end = mod.resolve_date_range({}, default_days=7)
    # Default end is UTC tomorrow so wearers ahead of UTC never lose their
    # current local day (Oura `day` fields are in the wearer's timezone).
    default_end = datetime.now(timezone.utc).date() + timedelta(days=1)
    assert end == default_end.isoformat()
    assert start == (default_end - timedelta(days=7)).isoformat()


def test_resolve_date_range_default_start_follows_explicit_end():
    start, end = mod.resolve_date_range({'end_date': '2026-03-10'}, default_days=3)
    assert end == '2026-03-10'
    assert start == '2026-03-07'


def test_resolve_date_range_rejects_inverted_range():
    with pytest.raises(ValueError, match='after end_date'):
        mod.resolve_date_range({'start_date': '2026-07-08', 'end_date': '2026-07-01'})


def test_resolve_date_range_rejects_malformed_date():
    with pytest.raises(ValueError, match='ISO date'):
        mod.resolve_date_range({'start_date': 'last tuesday'})


# ---------------------------------------------------------------------------
# resolve_datetime_range
# ---------------------------------------------------------------------------


def test_resolve_datetime_range_explicit_and_z_suffix():
    start, end = mod.resolve_datetime_range(
        {'start_datetime': '2026-07-01T00:00:00Z', 'end_datetime': '2026-07-01T12:00:00+02:00'}
    )
    assert datetime.fromisoformat(start) == datetime(2026, 7, 1, tzinfo=timezone.utc)
    assert datetime.fromisoformat(end).utcoffset() == timedelta(hours=2)


def test_resolve_datetime_range_naive_treated_as_utc():
    start, _ = mod.resolve_datetime_range(
        {'start_datetime': '2026-07-01T06:30:00', 'end_datetime': '2026-07-02T00:00:00'}
    )
    assert datetime.fromisoformat(start).utcoffset() == timedelta(0)


def test_resolve_datetime_range_rejects_inverted_range():
    with pytest.raises(ValueError, match='after end_datetime'):
        mod.resolve_datetime_range({'start_datetime': '2026-07-02T00:00:00Z', 'end_datetime': '2026-07-01T00:00:00Z'})


# ---------------------------------------------------------------------------
# compact_document / compact_result
# ---------------------------------------------------------------------------


def test_compact_document_strips_time_series():
    doc = {
        'id': 'abc',
        'score': 82,
        'class_5_min': '111222333',
        'heart_rate': {'interval': 300, 'items': [55, 56], 'timestamp': 't'},
        'readiness': {'score': 80, 'hrv': {'items': [40, 41]}},
    }
    compacted = mod.compact_document(doc)
    assert compacted == {'id': 'abc', 'score': 82, 'readiness': {'score': 80}}


def test_compact_document_include_detail_passthrough():
    doc = {'id': 'abc', 'class_5_min': '111'}
    assert mod.compact_document(doc, include_detail=True) is doc


def test_compact_document_non_dict_passthrough():
    assert mod.compact_document([1, 2, 3]) == [1, 2, 3]
    assert mod.compact_document(None) is None


def test_compact_document_recurses_into_lists():
    doc = {'sessions': [{'score': 1, 'heart_rate': {'items': [50]}}, {'score': 2}]}
    assert mod.compact_document(doc) == {'sessions': [{'score': 1}, {'score': 2}]}


def test_compact_result_wraps_data_and_token():
    result = {'data': [{'id': '1', 'met': {'items': []}}], 'next_token': 'tok'}
    compacted = mod.compact_result(result)
    assert compacted == {'data': [{'id': '1'}], 'next_token': 'tok'}


# ---------------------------------------------------------------------------
# merge_daily_summary
# ---------------------------------------------------------------------------


def test_merge_daily_summary_merges_and_sorts_by_day():
    merged = mod.merge_daily_summary(
        {
            'daily_sleep': [
                {'day': '2026-07-02', 'score': 88, 'contributors': {'deep_sleep': 90}, 'id': 'x'},
                {'day': '2026-07-01', 'score': 70, 'contributors': {'deep_sleep': 60}, 'id': 'y'},
            ],
            'daily_readiness': [{'day': '2026-07-01', 'score': 75, 'temperature_deviation': -0.1}],
            'daily_activity': [{'day': '2026-07-01', 'score': 92, 'steps': 10450, 'active_calories': 500}],
            'daily_stress': [
                {'day': '2026-07-01', 'stress_high': 3600, 'recovery_high': 7200, 'day_summary': 'normal'}
            ],
        }
    )
    assert [d['day'] for d in merged] == ['2026-07-01', '2026-07-02']
    day1 = merged[0]
    assert day1['daily_sleep'] == {'score': 70, 'contributors': {'deep_sleep': 60}}
    assert day1['daily_readiness']['score'] == 75
    assert day1['daily_activity']['steps'] == 10450
    assert day1['daily_stress']['day_summary'] == 'normal'
    # id (not a headline key) must not leak into the summary
    assert 'id' not in day1['daily_sleep']
    # day 2 only has sleep data
    assert set(merged[1]) == {'day', 'daily_sleep'}


def test_merge_daily_summary_skips_docs_without_day():
    merged = mod.merge_daily_summary({'daily_sleep': [{'score': 1}, 'oops', None]})
    assert merged == []


# ---------------------------------------------------------------------------
# fetch_collection pagination (call() mocked — no network)
# ---------------------------------------------------------------------------


def test_fetch_collection_rejects_unknown_collection():
    with pytest.raises(ValueError, match='Unknown Oura collection'):
        mod.fetch_collection('tok', 'not_a_collection')


def test_fetch_collection_follows_next_token():
    pages = [
        {'data': [{'id': '1'}], 'next_token': 'page2'},
        {'data': [{'id': '2'}], 'next_token': None},
    ]
    calls = []

    def fake_call(token, path, *, params=None):
        calls.append(params)
        return pages[len(calls) - 1]

    with patch.object(mod, 'call', side_effect=fake_call):
        result = mod.fetch_collection('tok', 'daily_sleep', params={'start_date': '2026-07-01'})

    assert [d['id'] for d in result['data']] == ['1', '2']
    assert result['next_token'] is None
    # First page carries the date filter; the follow-up page sends ONLY the
    # next_token (Oura 422s when both are present).
    assert calls[0] == {'start_date': '2026-07-01'}
    assert calls[1] == {'next_token': 'page2'}


def test_fetch_collection_respects_page_cap():
    def fake_call(token, path, *, params=None):
        return {'data': [{'id': 'x'}], 'next_token': 'more'}

    with patch.object(mod, 'call', side_effect=fake_call):
        result = mod.fetch_collection('tok', 'daily_sleep', max_pages=3)

    assert len(result['data']) == 3
    assert result['next_token'] == 'more'  # truncated — caller can continue


# ---------------------------------------------------------------------------
# error mapping
# ---------------------------------------------------------------------------


def _resp(status, payload=None, text='', headers=None):
    resp = MagicMock()
    resp.status_code = status
    resp.text = text
    resp.reason_phrase = 'reason'
    resp.headers = headers or {}
    if payload is None:
        resp.json.side_effect = ValueError('no json')
    else:
        resp.json.return_value = payload
    return resp


def test_map_error_401_mentions_token():
    err = mod._map_error(_resp(401, {'detail': 'invalid token'}))
    assert 'authentication failed' in str(err)
    assert 'invalid token' in str(err)


def test_map_error_426_mentions_subscription():
    err = mod._map_error(_resp(426, {'detail': 'subscription expired'}))
    assert 'subscription required' in str(err)


def test_map_error_429_mentions_rate_limit():
    err = mod._map_error(_resp(429, {'detail': 'slow down'}))
    assert 'rate limit' in str(err)


def test_map_error_429_surfaces_retry_after():
    err = mod._map_error(_resp(429, {'detail': 'slow down'}, headers={'Retry-After': '30'}))
    assert 'Retry after 30 seconds' in str(err)


def test_map_error_404_mentions_document_id():
    err = mod._map_error(_resp(404, {'detail': 'not found'}))
    assert 'resource not found' in str(err)
    assert 'document ID' in str(err)


def test_map_error_429_retry_after_http_date_gets_no_seconds_suffix():
    err = mod._map_error(_resp(429, {'detail': 'slow down'}, headers={'Retry-After': 'Wed, 21 Oct 2026 07:28:00 GMT'}))
    assert 'Retry after Wed, 21 Oct 2026 07:28:00 GMT.' in str(err)
    assert 'GMT seconds' not in str(err)


def test_map_error_401_scope_detected_past_truncation_cap():
    """Scope classification must use the full body, not the truncated excerpt."""
    detail = 'x' * 600 + ' missing scope: daily'
    err = mod._map_error(_resp(401, {'detail': detail}))
    assert 'scope not granted' in str(err)
    assert '(truncated)' in str(err)


def test_map_error_truncates_huge_non_json_body():
    err = mod._map_error(_resp(502, text='<html>' + 'x' * 5000 + '</html>'))
    assert len(str(err)) < 600
    assert '(truncated)' in str(err)


def test_map_error_422_joins_validation_list():
    err = mod._map_error(_resp(422, {'detail': [{'msg': 'bad start_date'}, {'msg': 'bad end_date'}]}))
    assert 'bad start_date; bad end_date' in str(err)


def test_map_error_non_json_body_falls_back_to_text():
    err = mod._map_error(_resp(500, None, text='internal error'))
    assert 'Oura API 500' in str(err)
    assert 'internal error' in str(err)


# ---------------------------------------------------------------------------
# collection whitelist sanity
# ---------------------------------------------------------------------------


def test_collections_whitelist_contains_core_endpoints():
    for name in ('daily_sleep', 'daily_readiness', 'daily_activity', 'sleep', 'heartrate', 'workout'):
        assert name in mod.COLLECTIONS


def test_date_helpers_reject_non_iso_types():
    with pytest.raises(ValueError):
        mod._parse_date('07/01/2026', 'start_date')
    assert mod._parse_date('2026-07-01', 'start_date') == date(2026, 7, 1)


# ---------------------------------------------------------------------------
# The declaration: the connection is the only way; the token field is dropped
# ---------------------------------------------------------------------------

_SERVICES = _NODES_SRC / 'nodes' / 'tool_oura' / 'services.json'


def _service() -> dict:
    """The node's services.json, its JSONC comments dropped as the engine drops them."""
    import importlib.util as _util

    spec = _util.spec_from_file_location('_lint_for_oura', _NODES_SRC.parents[1] / 'scripts' / 'lint-node-code.py')
    lint = _util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    return json.loads(lint.strip_jsonc(_SERVICES.read_text(encoding='utf-8')))


def test_the_node_declares_an_oura_connection_with_no_when_and_holds_no_token():
    service = _service()

    assert service['credentials'] == {'type': 'oura'}
    assert service['properties'] == ['type']
    assert 'token' not in json.dumps(service.get('propertyDefinitions', {}))
    # No env default anywhere in the definition (its comments may still name the retired variable)
    assert 'ROCKETRIDE_OURA_TOKEN' not in json.dumps(service)


def test_an_old_pipes_token_is_dropped_with_one_secret_notice():
    legacy = _service()['legacy']

    assert legacy['dropped'] == ['token']
    assert legacy['warn'] == [
        {
            'key': 'token',
            'secret': True,
            'message': "this component's Access Token is no longer kept in the pipeline: "
            'choose a connection in its credentials',
        }
    ]
    assert 'token' not in legacy['profiles']['default']


# ---------------------------------------------------------------------------
# IGlobal: nothing credentialed
# ---------------------------------------------------------------------------


def test_begin_global_loads_dependencies_and_holds_no_token():
    calls = []
    glb = glb_mod.IGlobal.__new__(glb_mod.IGlobal)
    depends_stub = MagicMock()
    depends_stub.load_depends = lambda *a, **kw: calls.append(a)

    with patch.dict(sys.modules, {'depends': depends_stub}):
        glb.beginGlobal()

    assert len(calls) == 1
    assert 'token' not in vars(glb) and not hasattr(glb_mod.IGlobal, 'token')


# ---------------------------------------------------------------------------
# build_client: the request's client from the connection's fields
# ---------------------------------------------------------------------------


def test_build_client_carries_the_token_as_bearer_on_the_v2_base():
    client = mod.build_client({'token': '  tok-1  '})
    try:
        assert isinstance(client, httpx.Client)
        assert client.headers['Authorization'] == 'Bearer tok-1'
        assert client.headers['Accept'] == 'application/json'
        assert str(client.base_url) == 'https://api.ouraring.com/v2/'
        assert client.timeout.read == mod.DEFAULT_TIMEOUT
        # A path joins under /v2, never replaces it
        assert str(client.build_request('GET', '/usercollection/daily_sleep').url) == (
            'https://api.ouraring.com/v2/usercollection/daily_sleep'
        )
    finally:
        client.close()


@pytest.mark.parametrize('fields', [{}, {'token': ''}, {'token': '   '}, {'token': None}])
def test_build_client_refuses_a_connection_with_no_token(fields):
    with pytest.raises(ValueError, match='The Oura connection has no access token'):
        mod.build_client(fields)


# ---------------------------------------------------------------------------
# IInstance: the fetch-and-keep path (the engine half's surface)
# ---------------------------------------------------------------------------


def _bound_instance():
    """An instance on a FakeBinding, with FakeCredentials answering its fetch: ``(instance, binding, fake)``."""
    from rocketlib.testing import FakeBinding

    from ai.modules.task.credential_testing import FakeCredentials

    inst = inst_mod.IInstance.__new__(inst_mod.IInstance)
    binding = FakeBinding.attach(inst)
    fake = FakeCredentials({'oura': {'token': 'tok-1'}})
    return inst, binding, fake


@pytest.mark.skip(reason=NEEDS_SURFACE)
def test_a_request_fetches_once_and_keeps_only_the_client_in_its_binding():
    inst, binding, fake = _bound_instance()
    with fake:
        first = inst._client()
        second = inst._client()

    assert first is second and binding.get('client') is first
    assert first.headers['Authorization'] == 'Bearer tok-1'
    assert [call['type'] for call in fake.calls] == ['oura']
    # Nothing on the instance holds the client or the credential: only the binding's store does
    assert all(value is not first for value in vars(inst).values())
    assert 'tok-1' not in repr(vars(inst))


@pytest.mark.skip(reason=NEEDS_SURFACE)
def test_the_binding_closes_the_client_at_its_end_and_refuses_use_after():
    inst, binding, fake = _bound_instance()
    with fake:
        client = inst._client()

    binding.end()

    assert client.is_closed
    with pytest.raises(Exception):
        inst._client()


@pytest.mark.skip(reason=NEEDS_SURFACE)
def test_a_refused_fetch_fails_the_tool_call_with_its_code():
    from rocketlib.testing import FakeBinding

    from ai.modules.task.credential_testing import FakeCredentials

    inst = inst_mod.IInstance.__new__(inst_mod.IInstance)
    FakeBinding.attach(inst)
    with FakeCredentials(refusals={'oura': 'keyring_unavailable'}):
        with pytest.raises(Exception) as refused:
            inst.personal_info({})
    assert refused.value.code == 'keyring_unavailable'


# ---------------------------------------------------------------------------
# IInstance next_token short-circuit
# ---------------------------------------------------------------------------

#: The client a tool call's helpers receive; the fetch-and-keep path that builds it is tested above
_CLIENT = object()


def _make_instance():
    """An instance whose request client is given: the tools' own logic, without the binding path."""
    inst = inst_mod.IInstance.__new__(inst_mod.IInstance)
    inst._client = lambda: _CLIENT
    return inst


def _fake_fetch(calls):
    def fetch(token, collection, *, params=None, next_token=None, max_pages=None):
        calls['params'] = params
        calls['next_token'] = next_token
        return {'data': [], 'next_token': None}

    return fetch


def test_fetch_range_next_token_skips_date_validation():
    """A malformed date range must not block a pagination continuation."""
    inst = _make_instance()
    calls = {}
    with patch.object(inst_mod, 'fetch_collection', _fake_fetch(calls)):
        out = inst._fetch_range('daily_sleep', {'next_token': 'abc', 'start_date': 'not-a-date'})
    assert calls['next_token'] == 'abc'
    assert calls['params'] is None
    assert out['query'] == {'collection': 'daily_sleep', 'continued_from_next_token': True}


def test_fetch_range_without_next_token_still_validates_dates():
    inst = _make_instance()
    with patch.object(inst_mod, 'fetch_collection', _fake_fetch({})):
        with pytest.raises(ValueError, match='ISO date'):
            inst._fetch_range('daily_sleep', {'start_date': 'not-a-date'})


def test_heartrate_next_token_skips_datetime_validation():
    inst = _make_instance()
    calls = {}
    with patch.object(inst_mod, 'fetch_collection', _fake_fetch(calls)):
        out = inst.heartrate({'next_token': 'abc', 'start_datetime': 'garbage'})
    assert calls['next_token'] == 'abc'
    assert calls['params'] is None
    assert out['query'] == {'collection': 'heartrate', 'continued_from_next_token': True}


# ---------------------------------------------------------------------------
# IInstance response contracts
# ---------------------------------------------------------------------------


def test_daily_summary_reports_truncated_collections():
    """A page-cap hit must be surfaced — silent truncation misleads the agent."""
    inst = _make_instance()

    def fetch(token, collection, *, params=None, next_token=None, max_pages=None):
        if collection == 'daily_sleep':
            return {'data': [{'day': '2026-07-01', 'score': 80}], 'next_token': 'more'}
        return {'data': [], 'next_token': None}

    with patch.object(inst_mod, 'fetch_collection', fetch):
        out = inst.daily_summary({'start_date': '2026-01-01', 'end_date': '2026-07-01'})

    assert out['truncated']['collections'] == ['daily_sleep']
    assert 'narrower' in out['truncated']['note']
    assert out['query']['collections'] == ['daily_sleep', 'daily_readiness', 'daily_activity', 'daily_stress']


def test_daily_summary_complete_response_has_no_truncated_key():
    inst = _make_instance()
    with patch.object(inst_mod, 'fetch_collection', _fake_fetch({})):
        out = inst.daily_summary({'start_date': '2026-07-01', 'end_date': '2026-07-08'})
    assert 'truncated' not in out
    assert 'skipped_collections' not in out


def test_daily_summary_skips_scope_missing_collections():
    """A token without one collection's scope must yield a partial summary, not a failure."""
    inst = _make_instance()

    def fetch(token, collection, *, params=None, next_token=None, max_pages=None):
        if collection == 'daily_stress':
            raise ValueError('Oura scope not granted (401) — re-authorize the app with this scope: daily_stress')
        return {'data': [{'day': '2026-07-01', 'score': 80}], 'next_token': None}

    with patch.object(inst_mod, 'fetch_collection', fetch):
        out = inst.daily_summary({'start_date': '2026-07-01', 'end_date': '2026-07-08'})

    assert out['skipped_collections']['collections'] == ['daily_stress']
    assert out['days']  # the other three collections still produced data


def test_daily_summary_raises_when_every_collection_lacks_scope():
    inst = _make_instance()

    def fetch(token, collection, *, params=None, next_token=None, max_pages=None):
        raise ValueError('Oura scope not granted (401)')

    with patch.object(inst_mod, 'fetch_collection', fetch):
        with pytest.raises(ValueError, match='scope not granted'):
            inst.daily_summary({'start_date': '2026-07-01', 'end_date': '2026-07-08'})


def test_daily_summary_non_scope_error_still_fails_the_call():
    """Only scope errors are recoverable — auth/rate-limit failures must propagate."""
    inst = _make_instance()

    def fetch(token, collection, *, params=None, next_token=None, max_pages=None):
        raise ValueError('Oura rate limit exceeded (429) — back off and retry later.')

    with patch.object(inst_mod, 'fetch_collection', fetch):
        with pytest.raises(ValueError, match='rate limit'):
            inst.daily_summary({'start_date': '2026-07-01', 'end_date': '2026-07-08'})


def test_ring_configuration_returns_query_envelope():
    inst = _make_instance()
    with patch.object(inst_mod, 'fetch_collection', _fake_fetch({})):
        out = inst.ring_configuration({})
    assert out['query'] == {'collection': 'ring_configuration'}


def test_ring_configuration_next_token_flags_continuation():
    inst = _make_instance()
    calls = {}
    with patch.object(inst_mod, 'fetch_collection', _fake_fetch(calls)):
        out = inst.ring_configuration({'next_token': 'abc'})
    assert calls['next_token'] == 'abc'
    assert out['query'] == {'collection': 'ring_configuration', 'continued_from_next_token': True}


def test_document_get_url_escapes_document_id():
    """A document_id containing path metacharacters must stay in the path segment."""
    inst = _make_instance()
    paths = []

    def fake_call(token, path, *, params=None):
        paths.append(path)
        return {'id': 'x'}

    with patch.object(inst_mod, 'call', fake_call):
        inst.document_get({'collection': 'sleep', 'document_id': '../personal_info?x=1'})

    assert paths == ['/usercollection/sleep/..%2Fpersonal_info%3Fx%3D1']


def test_collection_get_rejects_heartrate():
    """The date-range escape hatch must refuse heartrate (it filters on datetimes)."""
    inst = _make_instance()
    with pytest.raises(ValueError, match='dedicated tools'):
        inst.collection_get({'collection': 'heartrate'})


def test_collection_get_rejects_ring_configuration():
    inst = _make_instance()
    with pytest.raises(ValueError, match='not a date-filtered collection'):
        inst.collection_get({'collection': 'ring_configuration'})


def test_document_get_rejects_heartrate():
    """Reject heartrate locally — it has no per-document endpoint, so Oura would 404."""
    inst = _make_instance()
    with pytest.raises(ValueError, match='no per-document endpoint'):
        inst.document_get({'collection': 'heartrate', 'document_id': 'abc'})


def test_collection_get_unknown_name_says_unknown():
    """A typo must be reported as unknown, not as a known-but-excluded collection."""
    inst = _make_instance()
    with pytest.raises(ValueError, match='unknown collection'):
        inst.collection_get({'collection': 'daily_slep'})


def test_document_get_unknown_name_says_unknown():
    inst = _make_instance()
    with pytest.raises(ValueError, match='unknown collection'):
        inst.document_get({'collection': 'nope', 'document_id': 'abc'})


def test_date_range_props_advertise_the_real_default_window():
    """The schema must not claim a 7-day default for tools that fetch 30 or 90 days."""
    assert 'minus 30 days' in inst_mod._date_range_props(30)['start_date']['description']
    assert 'minus 90 days' in inst_mod._date_range_props(90)['start_date']['description']


def test_heartrate_query_echoes_collection():
    inst = _make_instance()
    with patch.object(inst_mod, 'fetch_collection', _fake_fetch({})):
        out = inst.heartrate({'start_datetime': '2026-07-01T00:00:00Z', 'end_datetime': '2026-07-01T06:00:00Z'})
    assert out['query']['collection'] == 'heartrate'
    assert out['query']['start_datetime'] == '2026-07-01T00:00:00+00:00'


def test_ring_battery_level_uses_datetime_window():
    inst = _make_instance()
    calls = {}
    with patch.object(inst_mod, 'fetch_collection', _fake_fetch(calls)):
        out = inst.ring_battery_level(
            {'start_datetime': '2026-07-01T00:00:00Z', 'end_datetime': '2026-07-02T00:00:00Z'}
        )
    assert calls['params'] == {
        'start_datetime': '2026-07-01T00:00:00+00:00',
        'end_datetime': '2026-07-02T00:00:00+00:00',
    }
    assert out['query']['collection'] == 'ring_battery_level'


def test_ring_battery_level_next_token_skips_datetime_validation():
    inst = _make_instance()
    calls = {}
    with patch.object(inst_mod, 'fetch_collection', _fake_fetch(calls)):
        out = inst.ring_battery_level({'next_token': 'abc', 'start_datetime': 'garbage'})
    assert calls['next_token'] == 'abc'
    assert out['query'] == {'collection': 'ring_battery_level', 'continued_from_next_token': True}


def test_escape_hatches_exclude_ring_battery_level():
    """ring_battery_level is datetime-windowed and has no per-document endpoint."""
    inst = _make_instance()
    with pytest.raises(ValueError, match='dedicated tools'):
        inst.collection_get({'collection': 'ring_battery_level'})
    with pytest.raises(ValueError, match='no per-document endpoint'):
        inst.document_get({'collection': 'ring_battery_level', 'document_id': 'abc'})


# ---------------------------------------------------------------------------
# call() transport
# ---------------------------------------------------------------------------


def test_call_returns_parsed_json_on_success():
    """A successful response is parsed and handed back to the caller."""
    with patch.object(mod, 'get_with_retry', return_value=_resp(200, {'data': [{'id': '1'}]})):
        assert mod.call(_CLIENT, '/usercollection/daily_sleep') == {'data': [{'id': '1'}]}


def test_call_goes_through_the_requests_client_and_drops_none_params():
    """The request's client carries the bearer header; the call names no token and strips None params."""
    fake = MagicMock(return_value=_resp(200, {}))
    with patch.object(mod, 'get_with_retry', fake):
        mod.call(_CLIENT, '/usercollection/daily_sleep', params={'start_date': '2026-07-01', 'next_token': None})
    assert fake.call_args.args == ('/usercollection/daily_sleep',)
    kwargs = fake.call_args.kwargs
    assert kwargs['client'] is _CLIENT
    assert 'headers' not in kwargs
    assert kwargs['params'] == {'start_date': '2026-07-01'}


def test_call_maps_http_error_through_map_error():
    """A non-retryable status still yields the status-specific message."""
    err = httpx.HTTPStatusError('401', request=MagicMock(), response=_resp(401, {'detail': 'invalid token'}))
    with patch.object(mod, 'get_with_retry', side_effect=err):
        with pytest.raises(ValueError, match='authentication failed'):
            mod.call(_CLIENT, '/usercollection/daily_sleep')


def test_call_timeout_survives_retry_as_timeout_message():
    """A timeout that outlives the retry policy is reported as a timeout."""
    with patch.object(mod, 'get_with_retry', side_effect=httpx.ReadTimeout('slow')):
        with pytest.raises(ValueError, match='timed out'):
            mod.call(_CLIENT, '/usercollection/daily_sleep')


def test_call_connection_error_survives_retry_as_request_failed():
    """A connection error that outlives the retry policy is reported clearly."""
    with patch.object(mod, 'get_with_retry', side_effect=httpx.ConnectError('boom')):
        with pytest.raises(ValueError, match='request failed'):
            mod.call(_CLIENT, '/usercollection/daily_sleep')


def test_call_non_json_success_body_raises():
    """A 2xx with an unparseable body is reported instead of returned raw."""
    with patch.object(mod, 'get_with_retry', return_value=_resp(200)):
        with pytest.raises(ValueError, match='non-JSON'):
            mod.call(_CLIENT, '/usercollection/daily_sleep')


def test_a_call_reaches_oura_with_the_clients_bearer_header_through_the_shared_retry():
    """End to end on a stand-in transport: the request leaves on /v2 with the client's header and no other token."""
    utils = pytest.importorskip('ai.common.utils')
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={'data': []})

    client = httpx.Client(
        base_url=mod.BASE_URL,
        headers={'Authorization': 'Bearer tok-1', 'Accept': 'application/json'},
        transport=httpx.MockTransport(handler),
    )
    try:
        # The real shared retry (the module may have imported a stand-in under a bare interpreter)
        with patch.object(mod, 'get_with_retry', utils.get_with_retry):
            assert mod.call(client, '/usercollection/daily_sleep', params={'start_date': '2026-07-01'}) == {'data': []}
    finally:
        client.close()

    (request,) = seen
    assert str(request.url) == 'https://api.ouraring.com/v2/usercollection/daily_sleep?start_date=2026-07-01'
    assert request.headers['authorization'] == 'Bearer tok-1'
