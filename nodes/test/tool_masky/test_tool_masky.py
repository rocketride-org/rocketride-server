# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Offline unit tests for the tool_masky node.

No engine, no network. ``rocketlib`` / ``ai.common.*`` / ``depends`` /
``requests`` are replaced by stubs just long enough to import the node, then
sys.modules is restored. ``depends`` and ``requests`` (imported lazily by the
node at call time) are re-installed per test by the ``stubs`` fixture.
"""

from __future__ import annotations

import json
import sys
import types
from email.utils import format_datetime
from datetime import datetime, timedelta, timezone

import pytest

from ._stubs import NODE_DIR, make_depends, make_requests, rocketlib_package, scoped_stubs

with scoped_stubs():
    from tool_masky import IGlobal as IGlobalMod  # noqa: E402
    from tool_masky import IInstance as IInstanceMod  # noqa: E402,F401
    from tool_masky import masky_core as core  # noqa: E402
    from tool_masky.masky_client import MaskyClient  # noqa: E402
    from tool_masky.masky_core import MaskyCancelled, MaskyError  # noqa: E402
    from tool_masky.masky_driver import MaskyDriver  # noqa: E402

KEY = 'mky_SECRET_KEY_123'  # gitleaks:allow -- fake key; tests assert it never appears in errors


def _resolved(partial: dict):
    """Resolve a partial stored config through the engine's schema for tool_masky, as ``IGlobal.config`` does."""
    # From the engine module, not the package: the ``stubs`` fixture puts an empty ``rocketlib`` package in
    # sys.modules, whose submodules still load from the real package directory
    from rocketlib.config import resolveConfig
    from rocketlib.engine import getServiceSchema

    schema = getServiceSchema('tool_masky')
    assert schema is not None, 'tool_masky is not registered with the engine'
    return resolveConfig(schema, {'apikey': KEY, **partial})


def _read_settings(partial: dict):
    return IGlobalMod.read_settings(_resolved(partial))


def _config_warnings(partial: dict):
    return IGlobalMod.config_warnings(_resolved(partial))


# ---------------------------------------------------------------------------
# Fakes and fixtures
# ---------------------------------------------------------------------------


class FakeClient:
    """Fake MaskyClient that counts calls."""

    def __init__(self, voices=None, avatars=None, public=None):
        self.voices = voices or []
        self.avatars = avatars if avatars is not None else {'avatars': [], 'owner': {}}
        self.public = public or []
        self.calls = []
        self.closed = False

    def list_voices(self):
        self.calls.append('voices')
        return self.voices

    def list_avatars(self):
        self.calls.append('avatars')
        return self.avatars

    def list_public_avatars(self):
        self.calls.append('public')
        return self.public

    def close(self):
        self.closed = True


class FakeResp:
    """Minimal response object."""

    def __init__(self, status=200, body=None, text='', headers=None):
        self.status_code = status
        self._body = body
        self.text = text
        self.headers = headers or {}
        self.content = b'x' if (body is not None or text) else b''

    def json(self):
        if self._body is None:
            raise ValueError('no json')
        return self._body


def _driver(client=None, **kw):
    return MaskyDriver(server_name=kw.pop('server_name', 'masky'), client=client or FakeClient(), **kw)


@pytest.fixture
def stubs(monkeypatch):
    """Install per-test depends/requests stubs (the node imports them lazily)."""
    dep = make_depends()
    req = make_requests()
    monkeypatch.setitem(sys.modules, 'depends', dep)
    monkeypatch.setitem(sys.modules, 'requests', req)
    # IGlobal.beginGlobal imports rocketlib lazily (for isCancelled).
    monkeypatch.setitem(sys.modules, 'rocketlib', rocketlib_package())
    return types.SimpleNamespace(depends=dep, requests=req)


@pytest.fixture
def http(stubs, monkeypatch):
    """Control requests.request; returns state with a queue of responses."""
    state = {'calls': [], 'resp': FakeResp(200, {}), 'queue': [], 'exc': None, 'sleeps': [], 'requests': stubs.requests}

    def fake(method, url, **kw):
        state['calls'].append({'method': method, 'url': url, **kw})
        if state['exc']:
            raise state['exc']
        if state['queue']:
            return state['queue'].pop(0)
        return state['resp']

    stubs.requests.session_request = fake
    # No real sleeping in retries.
    # The default `sleep` is bound at def time, so patch the keyword default.
    monkeypatch.setitem(core.with_retries.__kwdefaults__, 'sleep', lambda s: state['sleeps'].append(s))
    return state


# ---------------------------------------------------------------------------
# 1. _tool_query
# ---------------------------------------------------------------------------


ALL_TOOLS = [
    'list_avatars',
    'get_avatar',
    'create_avatar',
    'train_avatar',
    'rename_avatar',
    'set_avatar_public',
    'get_stream_identity',
    'set_stream_identity',
    'list_voices',
    'set_avatar_voice',
    'list_looks',
    'add_look',
    'speak',
    'generate_video',
    'generate_image',
    'edit_image',
    'get_generation',
    'estimate_cost',
    'create_conversation',
    'set_conversation_visibility',
    'send_turn',
    'get_turns',
    'set_conversation_look',
    'delete_conversation',
    'delete_turn',
    'restore_turn',
    'bind_agent',
    'get_binding',
    'unbind_agent',
]


def test_tool_query_lists_all_29_tools():
    tools = _driver(settings={'allow_delete': True})._tool_query()
    assert [t['name'] for t in tools] == [f'masky.{n}' for n in ALL_TOOLS]
    assert len(tools) == 29
    for t in tools:
        assert t['description']
        assert t['inputSchema']['type'] == 'object'


def test_tool_query_default_hides_the_delete_tools():
    tools = _driver()._tool_query()
    hidden = {'unbind_agent', 'delete_conversation', 'delete_turn'}
    assert [t['name'] for t in tools] == [f'masky.{n}' for n in ALL_TOOLS if n not in hidden]
    assert len(tools) == 26


def test_tool_query_custom_server_name():
    tools = _driver(server_name='avatars', settings={'allow_delete': True})._tool_query()
    assert [t['name'] for t in tools] == [f'avatars.{n}' for n in ALL_TOOLS]


# ---------------------------------------------------------------------------
# 2. Validation (no HTTP)
# ---------------------------------------------------------------------------


def test_unknown_tool_names_available(http):
    d = _driver(MaskyClient(KEY))
    with pytest.raises(ValueError) as ei:
        d._tool_invoke(tool_name='masky.nope', input_obj={})
    assert all(f'masky.{n}' in str(ei.value) for n in ALL_TOOLS)
    assert http['calls'] == []


@pytest.mark.parametrize('bad', [['x'], 5, 'not json'])
def test_non_dict_input_is_refused(http, bad):
    d = _driver(MaskyClient(KEY))
    with pytest.raises(ValueError, match='Tool input must be a JSON object'):
        d._tool_invoke(tool_name='masky.speak', input_obj=bad)
    assert http['calls'] == []


def test_non_dict_input_is_refused_for_a_tool_with_no_required_args(http):
    d = _driver(MaskyClient(KEY))
    with pytest.raises(ValueError, match='Tool input must be a JSON object'):
        d._tool_invoke(tool_name='masky.list_voices', input_obj=['x'])
    assert http['calls'] == []


@pytest.mark.parametrize('empty', [None, '', {}])
def test_empty_input_still_fails_on_required_arg(http, empty):
    d = _driver(MaskyClient(KEY))
    with pytest.raises(ValueError, match='"text" is required'):
        d._tool_invoke(tool_name='masky.speak', input_obj=empty)
    assert http['calls'] == []


def test_list_voices_non_string_query(http):
    d = _driver(MaskyClient(KEY))
    with pytest.raises(ValueError):
        d._tool_invoke(tool_name='masky.list_voices', input_obj={'query': 5})
    assert http['calls'] == []


# ---------------------------------------------------------------------------
# 3. list_voices
# ---------------------------------------------------------------------------

VOICES = [
    {'id': 'v1', 'name': 'Alice British', 'source': 'preset'},
    {'id': 'v2', 'name': 'My Clone', 'source': 'custom'},
    {'voiceId': 'v3', 'name': 'Bob'},
    {'name': 'No Id'},
]


def _voices(**args):
    return _driver(FakeClient(voices=VOICES))._tool_invoke(tool_name='masky.list_voices', input_obj=args)


def test_list_voices_shaping_and_skip_missing_id():
    out = _voices()
    assert out['count'] == 3
    assert out['voices'] == [
        {'voice_id': 'v1', 'name': 'Alice British', 'kind': 'preset'},
        {'voice_id': 'v2', 'name': 'My Clone', 'kind': 'custom'},
        {'voice_id': 'v3', 'name': 'Bob', 'kind': 'preset'},
    ]


def test_list_voices_include_custom_false():
    assert [v['voice_id'] for v in _voices(include_custom=False)['voices']] == ['v1', 'v3']


def test_list_voices_include_custom_refuses_string_false():
    client = FakeClient(voices=VOICES)
    with pytest.raises(ValueError, match='"include_custom" must be a boolean'):
        _driver(client)._tool_invoke(tool_name='masky.list_voices', input_obj={'include_custom': 'false'})
    assert client.calls == []


def test_list_voices_query_case_insensitive():
    assert [v['voice_id'] for v in _voices(query='BRIT')['voices']] == ['v1']


# ---------------------------------------------------------------------------
# 4. list_avatars
# ---------------------------------------------------------------------------

OWN = {
    'avatars': [
        {
            'avatarId': 'a1',
            'displayName': 'Ava',
            'voiceId': 'v1',
            'publiclyRenderable': True,
            'avatarImageUrl': 'https://cdn.example/a1.png',
            'avatarOwnerTwitchUsername': 'ava_t',
        },
        {'avatarId': 'a2', 'avatarImageUrl': 'https://cdn.example/a2.png'},
        {'displayName': 'no id'},
    ],
    'owner': {'username': 'me'},
}
PUBLIC = [
    {'avatarId': 'a2', 'displayName': 'dup', 'avatarImageUrl': 'https://cdn.example/dup.png'},
    {
        'avatarId': 'p1',
        'displayName': 'Pub',
        'publiclyRenderable': True,
        'avatarImageUrl': 'https://cdn.example/p1.png',
    },
]


def _avatars(client=None, **kw):
    args = kw.pop('args', {})
    d = _driver(client or FakeClient(avatars=OWN, public=PUBLIC), **kw)
    return d._tool_invoke(tool_name='masky.list_avatars', input_obj=args)


def test_list_avatars_shaping():
    out = _avatars()
    assert out['count'] == 2
    a1, a2 = out['avatars']
    assert a1 == {
        'avatar_id': 'a1',
        'name': 'Ava',
        'handle': 'ava_t',
        'voice_id': 'v1',
        'public': True,
        'own': True,
        'image_url': 'https://cdn.example/a1.png',
    }
    assert a2['name'] == 'a2' and a2['handle'] == 'me' and a2['voice_id'] is None and a2['public'] is False


def test_list_avatars_include_public_merges_without_duplicates():
    client = FakeClient(avatars=OWN, public=PUBLIC)
    out = _avatars(client, args={'include_public': True})
    assert [a['avatar_id'] for a in out['avatars']] == ['a1', 'a2', 'p1']
    assert out['avatars'][2]['own'] is False
    assert 'public' in client.calls


def test_list_avatars_public_not_fetched_by_default():
    client = FakeClient(avatars=OWN, public=PUBLIC)
    _avatars(client)
    assert 'public' not in client.calls


def test_list_avatars_no_media_urls():
    out = _avatars(args={'include_public': True}, include_media_urls=False)

    def keys(o):
        if isinstance(o, dict):
            for k, v in o.items():
                yield k
                yield from keys(v)
        elif isinstance(o, list):
            for v in o:
                yield from keys(v)

    assert 'image_url' not in set(keys(out))
    assert 'http' not in json.dumps(out)


# ---------------------------------------------------------------------------
# 5. error_for_status and client error mapping
# ---------------------------------------------------------------------------


def _call(http, resp=None, exc=None):
    http['resp'] = resp
    http['exc'] = exc
    with pytest.raises(MaskyError) as ei:
        MaskyClient(KEY).list_voices()
    return ei.value


def test_auth_errors_401(http):
    e = _call(http, FakeResp(401, {'error': 'nope'}))
    assert "the node's API Key" in str(e) and 'ROCKETRIDE_' not in str(e)
    assert e.status == 401
    assert KEY not in str(e)


def test_auth_errors_403_is_a_refusal_not_a_bad_key(http):
    e = _call(http, FakeResp(403, {'error': 'nope'}))
    assert 'Masky refused access to /voices' in str(e) and 'nope' in str(e)
    assert 'rejected the API key' not in str(e)
    assert e.status == 403
    assert KEY not in str(e)


def test_error_for_status_401_names_the_nodes_field_not_a_variable():
    e = core.error_for_status(401, {}, method='GET', path='/voices')
    assert "the node's API Key" in str(e) and 'ROCKETRIDE_' not in str(e) and e.status == 401


def test_error_for_status_403_names_path_and_masky_text_not_the_key():
    e = core.error_for_status(403, {'error': 'not your avatar'}, method='GET', path='/avatars/A')
    assert 'Masky refused access to /avatars/A' in str(e) and 'not your avatar' in str(e)
    assert 'rejected' not in str(e) and e.status == 403


def test_402_insufficient_credits(http):
    e = _call(http, FakeResp(402, {}))
    assert 'insufficient credits' in str(e)
    assert KEY not in str(e)


def test_error_for_status_402_includes_credit_numbers():
    e = core.error_for_status(402, {'requiredCredits': 12.5, 'availableCredits': 3}, method='POST', path='/x')
    assert '12.5' in str(e) and '3' in str(e) and e.status == 402


def test_500_includes_detail_and_status(http):
    e = _call(http, FakeResp(500, {'error': 'boom'}))
    assert 'boom' in str(e) and '500' in str(e)
    assert KEY not in str(e)


def test_timeout_maps_to_masky_error(http):
    e = _call(http, exc=http['requests'].Timeout('slow'))
    assert isinstance(e, MaskyError)
    assert KEY not in str(e)


def test_request_exception_maps_and_hides_key(http):
    e = _call(http, exc=http['requests'].RequestException(f'failed with {KEY}'))
    assert KEY not in str(e)


def test_authorization_header_and_public_without_auth(http):
    http['resp'] = FakeResp(200, {'voices': []})
    MaskyClient(KEY).list_voices()
    assert http['calls'][-1]['headers']['Authorization'] == f'Bearer {KEY}'
    assert http['calls'][-1]['url'] == 'https://masky.ai/api/voices'

    http['resp'] = FakeResp(200, {'avatars': []})
    MaskyClient(KEY).list_public_avatars()
    assert 'Authorization' not in http['calls'][-1]['headers']
    assert http['calls'][-1]['url'].endswith('/avatars/public')


# ---------------------------------------------------------------------------
# 6. Retry policy
# ---------------------------------------------------------------------------


def test_retry_after_integer_seconds():
    assert core.retry_after_seconds('7') == 7.0
    assert core.retry_after_seconds(' 2 ') == 2.0


def test_retry_after_http_date():
    now = 1_000_000.0
    when = format_datetime(datetime.fromtimestamp(now + 10, tz=timezone.utc), usegmt=True)
    assert core.retry_after_seconds(when, now=now) == pytest.approx(10.0)
    past = format_datetime(datetime.fromtimestamp(now - 50, tz=timezone.utc), usegmt=True)
    assert core.retry_after_seconds(past, now=now) == 0.0


@pytest.mark.parametrize('value', [None, '', 'soon', 'not a date'])
def test_retry_after_garbage_is_none(value):
    assert core.retry_after_seconds(value) is None


def test_retry_after_capped_and_negative_clamped():
    assert core.retry_after_seconds('9999') == core.MAX_RETRY_AFTER_SEC
    assert core.retry_after_seconds('-5') == 0.0
    far = format_datetime(datetime.now(timezone.utc) + timedelta(days=1), usegmt=True)
    assert core.retry_after_seconds(far) == core.MAX_RETRY_AFTER_SEC


def _retry(responses, sleeps):
    seq = list(responses)
    calls = []

    def send():
        calls.append(1)
        return seq.pop(0)

    out = core.with_retries(
        send,
        status_of=lambda r: r.status_code,
        retry_after_of=lambda r: r.headers.get('Retry-After'),
        sleep=sleeps.append,
    )
    return out, len(calls)


def test_with_retries_429_then_200_honors_retry_after():
    sleeps = []
    out, n = _retry([FakeResp(429, {}, headers={'Retry-After': '4'}), FakeResp(200, {})], sleeps)
    assert out.status_code == 200 and n == 2
    assert sleeps == [4.0]


def test_with_retries_503_exhausts_with_backoff():
    sleeps = []
    out, n = _retry([FakeResp(503, {}), FakeResp(503, {}), FakeResp(503, {})], sleeps)
    assert out.status_code == 503 and n == 3
    assert sleeps == [1.0, 2.0]


def test_with_retries_400_not_retried():
    sleeps = []
    out, n = _retry([FakeResp(400, {})], sleeps)
    assert out.status_code == 400 and n == 1 and sleeps == []


def test_client_429_with_retry_after_then_200(http):
    http['queue'] = [FakeResp(429, {}, headers={'Retry-After': '2'}), FakeResp(200, {'voices': [{'id': 'v1'}]})]
    assert MaskyClient(KEY).list_voices() == [{'id': 'v1'}]
    assert len(http['calls']) == 2
    assert http['sleeps'] == [2.0]


def test_client_persistent_429_maps_to_rate_limit_error(http):
    http['resp'] = FakeResp(429, {})
    with pytest.raises(MaskyError) as ei:
        MaskyClient(KEY).list_voices()
    assert ei.value.status == 429 and len(http['calls']) == 3
    assert http['sleeps'] == [1.0, 2.0]


class ClosableResp(FakeResp):
    """FakeResp that records whether the retry loop released it."""

    closed = False

    def close(self):
        self.closed = True


@pytest.mark.parametrize(
    ('status', 'method', 'expected'),
    [
        (429, 'GET', True),
        (503, 'GET', True),
        (500, 'get', True),
        (404, 'GET', False),
        (200, 'GET', False),
        (429, 'POST', True),
        (429, 'PUT', True),
        (429, 'DELETE', True),
        (500, 'POST', False),
        (502, 'POST', False),
        (503, 'PUT', False),
        (504, 'DELETE', False),
    ],
)
def test_should_retry_by_method(status, method, expected):
    assert core.should_retry(status, method) is expected


def test_should_retry_defaults_to_get():
    assert core.should_retry(503) is True and core.should_retry(429) is True


def test_with_retries_post_5xx_not_retried_but_429_is():
    sleeps = []
    seq = [ClosableResp(502, {}), ClosableResp(202, {})]
    calls = []

    def send():
        calls.append(1)
        return seq.pop(0)

    out = core.with_retries(
        send, status_of=lambda r: r.status_code, retry_after_of=lambda r: None, sleep=sleeps.append, method='POST'
    )
    assert out.status_code == 502 and len(calls) == 1 and sleeps == []


def test_with_retries_closes_discarded_responses_only():
    sleeps = []
    first, second, last = ClosableResp(429, {}), ClosableResp(503, {}), ClosableResp(200, {})
    seq = [first, second, last]
    out = core.with_retries(
        lambda: seq.pop(0), status_of=lambda r: r.status_code, retry_after_of=lambda r: None, sleep=sleeps.append
    )
    assert out is last
    assert first.closed and second.closed
    assert not last.closed  # the returned response is the caller's to read


def test_client_post_5xx_is_sent_once_and_raises(http):
    first = ClosableResp(502, {'error': 'bad gateway'})
    http['queue'] = [first, ClosableResp(202, {'ok': True})]
    with pytest.raises(MaskyError) as ei:
        MaskyClient(KEY).train_avatar('A')
    assert len(http['calls']) == 1 and http['calls'][0]['method'] == 'POST'
    assert http['sleeps'] == []
    assert ei.value.status == 502
    assert 'may still have been accepted' in str(ei.value) and 'was not resent' in str(ei.value)
    assert KEY not in str(ei.value)


@pytest.mark.parametrize('method_call', ['train_avatar', 'delete_binding'])
def test_client_write_5xx_never_retried(http, method_call):
    http['resp'] = FakeResp(503, {})
    with pytest.raises(MaskyError) as ei:
        getattr(MaskyClient(KEY), method_call)('A')
    assert len(http['calls']) == 1 and ei.value.status == 503


def test_client_post_429_is_retried_then_succeeds(http):
    limited = ClosableResp(429, {}, headers={'Retry-After': '2'})
    http['queue'] = [limited, FakeResp(200, {'ok': True})]
    assert MaskyClient(KEY).train_avatar('A') == {'ok': True}
    assert [c['method'] for c in http['calls']] == ['POST', 'POST']
    assert http['sleeps'] == [2.0]
    assert limited.closed


def test_client_get_503_still_retried_and_discarded_responses_closed(http):
    first, second = ClosableResp(503, {}), ClosableResp(503, {})
    http['queue'] = [first, second, FakeResp(200, {'voices': [{'id': 'v1'}]})]
    assert MaskyClient(KEY).list_voices() == [{'id': 'v1'}]
    assert len(http['calls']) == 3 and http['sleeps'] == [1.0, 2.0]
    assert first.closed and second.closed


def test_client_get_persistent_5xx_surfaces_http_error(http):
    http['resp'] = FakeResp(503, {'error': 'down'})
    e = _call(http, http['resp'])
    assert e.status == 503 and 'down' in str(e) and len(http['calls']) == 3
    assert 'may still have been accepted' not in str(e)


def test_client_post_timeout_warns_request_may_have_been_accepted(http):
    http['exc'] = http['requests'].Timeout('slow')
    with pytest.raises(MaskyError) as ei:
        MaskyClient(KEY).train_avatar('A')
    assert 'may still have been accepted' in str(ei.value)
    assert 'Try again shortly' not in str(ei.value)
    assert len(http['calls']) == 1 and KEY not in str(ei.value)


def test_client_get_timeout_keeps_try_again_wording(http):
    e = _call(http, exc=http['requests'].Timeout('slow'))
    assert 'Try again shortly' in str(e) and 'may still have been accepted' not in str(e)


# ---------------------------------------------------------------------------
# 7. resolve_api_key
# ---------------------------------------------------------------------------


def test_resolve_api_key_strips_the_configured_key(monkeypatch):
    monkeypatch.setenv('ROCKETRIDE_MASKY_KEY', 'envkey')
    assert core.resolve_api_key(' cfgkey ') == 'cfgkey'


def test_resolve_api_key_has_no_process_env_fallback(monkeypatch):
    """The key arrives through the node config (its API Key setting) or its connection, never the process env."""
    monkeypatch.setenv('ROCKETRIDE_MASKY_KEY', ' envkey ')
    assert core.resolve_api_key('') == ''
    assert core.resolve_api_key('   ') == ''
    assert core.resolve_api_key(None) == ''


# ---------------------------------------------------------------------------
# 8. read_settings
# ---------------------------------------------------------------------------


def test_read_settings_defaults():
    s = _read_settings({})
    assert s['action'] == 'talking_head'
    assert s['output'] == 'video'
    assert s['quality'] == '720p-draft'
    assert s['share'] == 'private'
    assert s['fps'] == 24
    assert s['duration_sec'] == 5
    assert s['seed'] is None
    assert s['server_name'] == 'masky'
    assert s['base_url'] == 'https://masky.ai/api'
    assert s['text_mode'] == 'literal'
    assert s['timeout_sec'] == 300
    assert s['poll_interval_sec'] == 3
    assert s['max_credits_per_call'] == 1.0
    assert s['include_media_urls'] is True


@pytest.mark.parametrize(
    'cfg',
    [
        {'action': 'dance'},
        {'share': 'none'},
        {'fps': 30},
        {'durationSec': 0},
        {'durationSec': 21},
        {'timeoutSec': 5},
        {'pollIntervalSec': 0},
        {'maxCreditsPerCall': -1},
    ],
)
def test_read_settings_rejects_bad_values(cfg):
    with pytest.raises(ValueError):
        _read_settings(cfg)


@pytest.mark.parametrize('raw', [float('nan'), float('inf')])
def test_read_settings_rejects_non_finite_cap(raw):
    """A float the schema's number type admits but no JSON can carry: the node's own check."""
    with pytest.raises(ValueError, match='finite'):
        _read_settings({'maxCreditsPerCall': raw})


@pytest.mark.parametrize('raw', [True, False, 'abc', 'nan', 'inf', [1]])
def test_read_settings_rejects_non_numeric_cap(raw):
    """The schema types the cap as a number; the resolver refuses every other spelling."""
    from rocketlib.config import ConfigError

    with pytest.raises(ConfigError, match='"maxCreditsPerCall"'):
        _read_settings({'maxCreditsPerCall': raw})


@pytest.mark.parametrize(('raw', 'expected'), [(0, 0.0), (0.07, 0.07), (2, 2.0), (None, 1.0)])
def test_read_settings_accepts_finite_cap(raw, expected):
    assert _read_settings({'maxCreditsPerCall': raw})['max_credits_per_call'] == expected


# ---------------------------------------------------------------------------
# 9. config_warnings
# ---------------------------------------------------------------------------


def test_config_warnings_clean_config_is_silent():
    assert _config_warnings({'apikey': KEY}) == []


def test_config_warnings_say_nothing_of_a_key_holding_dollar_brace():
    # Nothing fills a ${...} and nothing refuses one: Masky's own reply is what the author sees
    assert _config_warnings({'apikey': '${ROCKETRIDE_MASKY_KEY}'}) == []


def test_config_warnings_name_a_redacted_key():
    msgs = _config_warnings({'apikey': '<REDACTED>'})
    assert any("the node's API Key setting holds <REDACTED> in place of a key" in m for m in msgs)


@pytest.mark.parametrize(
    'action, warns', [('scene_video', True), ('image', True), ('talking_head', False), ('live', False)]
)
def test_config_warnings_source_image_url_by_action(action, warns):
    msgs = _config_warnings({'apikey': KEY, 'action': action, 'sourceImageUrl': 'file:///tmp/a.png'})
    assert any('Source image URL' in m for m in msgs) is warns


def test_config_warnings_http_source_image_ok():
    cfg = {'apikey': KEY, 'action': 'image', 'sourceImageUrl': 'https://x.example/a.png'}
    assert _config_warnings(cfg) == []


def test_config_warnings_long_speech_line():
    msgs = _config_warnings({'apikey': KEY, 'speechLine': 'x' * 301})
    assert any('301' in m for m in msgs)
    assert _config_warnings({'apikey': KEY, 'speechLine': 'x' * 300}) == []


@pytest.mark.parametrize('cfg', [{'fps': 30}, {'durationSec': 'abc'}])
def test_bad_values_are_schema_errors_before_config_warnings_runs(cfg):
    """The resolver refuses a value outside the schema; config_warnings only sees valid configs."""
    from rocketlib.config import ConfigError

    with pytest.raises(ConfigError):
        _config_warnings(cfg)


def test_config_warnings_never_raises_on_a_bad_base_url():
    msgs = _config_warnings({'baseUrl': 'http://masky.ai/api'})
    assert msgs and 'https://' in msgs[0]


# ---------------------------------------------------------------------------
# 10. IGlobal lifecycle
# ---------------------------------------------------------------------------


def _iglobal(cfg):
    """An IGlobal on the stored config ``cfg``; ``self.config`` resolves it through the engine's schema."""
    ig = IGlobalMod.IGlobal()
    ig.glb = types.SimpleNamespace(logicalType='tool_masky', connConfig=cfg)
    return ig


def test_begin_global_loads_depends_and_builds_driver(stubs, http):
    ig = _iglobal({'apikey': KEY})
    ig.beginGlobal()
    assert len(stubs.depends.calls) == 1
    assert isinstance(ig.driver, MaskyDriver)
    assert [t['name'] for t in ig.driver._tool_query()][0] == 'masky.list_avatars'
    # The action is a call's setting: a call with no params reads the stored default
    assert IGlobalMod.read_settings(ig._resolved())['action'] == 'talking_head'
    assert http['calls'] == []


def test_begin_global_fetches_pricing_once(stubs, http, monkeypatch):
    fetched = []
    monkeypatch.setattr(MaskyDriver, 'load_pricing', lambda self: fetched.append('pricing'))
    ig = _iglobal({'apikey': KEY})
    ig.beginGlobal()
    assert fetched == ['pricing']


def test_begin_global_without_key_asks_for_a_connection_never_the_environment(stubs, monkeypatch):
    """No key in the node: it asks for its Masky connection; there is no process-env fallback."""

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        raise RuntimeError('this node has no connection chosen')

    monkeypatch.setattr(IGlobalMod.IGlobal, 'server', types.SimpleNamespace(credentials=credentials), raising=False)
    monkeypatch.setenv('ROCKETRIDE_MASKY_KEY', KEY)
    ig = _iglobal({})
    with pytest.raises(ValueError, match='no Masky connection could be had') as refused:
        ig.beginGlobal()
    assert KEY not in str(refused.value)
    assert ig.driver is None


def test_begin_global_rejects_a_value_outside_the_schema(stubs):
    from rocketlib.config import ConfigError

    with pytest.raises(ConfigError, match='"fps"'):
        _iglobal({'apikey': KEY, 'fps': 30}).beginGlobal()


def test_a_trailing_slash_names_the_same_masky_account(stubs, http):
    """Two spellings of one endpoint name one account, so a caller keeps one saved conversation for both."""
    # Step 1: one key, the base URL written with and without its trailing slash
    plain = _iglobal({'apikey': KEY, 'baseUrl': 'https://masky.example/api'})
    slashed = _iglobal({'apikey': KEY, 'baseUrl': 'https://masky.example/api/'})
    plain.beginGlobal()
    slashed.beginGlobal()

    # Step 2: the client calls one endpoint for both, and the account digest is one
    assert plain.driver._client._base_url == slashed.driver._client._base_url
    assert plain.account == slashed.account


def test_end_global_clears_client_key_and_driver(stubs):
    ig = _iglobal({'apikey': KEY})
    ig.beginGlobal()
    client = ig.driver._client
    assert client._api_key == KEY
    ig.endGlobal()
    assert client._api_key == ''
    assert ig.driver is None


def test_client_session_is_built_once_at_start_and_closed_at_end(stubs, http):
    """The client's one session is opened at start, reused by two calls and closed at the end."""
    ig = _iglobal({'apikey': KEY})
    ig.beginGlobal()
    client = ig.driver._client
    session = client._session
    assert isinstance(session, stubs.requests.Session)
    assert session.trust_env is False
    assert session.cookies.policy.allowed_domains() == ()

    http['resp'] = FakeResp(200, {'voices': [{'id': 'v1'}]})
    client.list_voices()
    client.list_voices()
    assert len(http['calls']) == 2
    assert client._session is session

    ig.endGlobal()
    assert session.closed is True


# ---------------------------------------------------------------------------
# 11. services.json
# ---------------------------------------------------------------------------


def _load_services():
    lines = []
    for line in (NODE_DIR / 'services.json').read_text(encoding='utf-8').split('\n'):
        if line.strip().startswith('//'):
            continue
        lines.append(line)
    return json.loads('\n'.join(lines))


def _shape_props(svc):
    return [p for p in svc['properties'] if p != 'type']


def test_services_properties_exist_in_definitions():
    svc = _load_services()
    for prop in _shape_props(svc):
        assert prop in svc['propertyDefinitions'], prop


def test_services_every_definition_is_shown():
    """The agent tools read every render setting whatever the pipeline action, so none hides behind a branch.

    The Masky connection's own fields are its form's (the credentials block), never the node's settings.
    """
    svc = _load_services()
    shown = set(_shape_props(svc))
    connection = set(svc['credentials']['properties'])
    for name in svc['propertyDefinitions']:
        if name in connection:
            assert name not in shown, name
            continue
        assert name in shown, name


def test_services_every_setting_read_settings_reads_has_a_default_or_is_optional():
    svc = _load_services()
    connection = set(svc['credentials']['properties'])
    for name, field in svc['propertyDefinitions'].items():
        if name in connection:
            continue
        if name == 'tool_masky.apikey':
            # Optional: left empty, the node runs on its Masky connection; still a secret, filled from no variable
            assert field['secret'] is True and 'env' not in field
            assert field.get('optional') is True and 'required' not in field
            continue
        assert 'default' in field or field.get('optional'), name


def test_begin_global_takes_a_key_holding_dollar_brace_as_written(stubs, http, monkeypatch):
    """A ${...} in the key is its text: the node starts, and Masky's own reply is what the author sees."""
    ig = _iglobal({'apikey': '${ROCKETRIDE_MASKY_KEY}'})
    try:
        ig.beginGlobal()
    except ValueError as refused:
        pytest.fail(f'the key was refused: {refused}')
    assert isinstance(ig.driver, MaskyDriver)


def test_a_redacted_key_names_the_setting_never_the_key(stubs, http, monkeypatch):
    """The refusal says where the key is written (the API Key setting, or a connection)."""
    ig = _iglobal({'apikey': '<REDACTED>'})
    with pytest.raises(ValueError) as refused:
        ig.beginGlobal()
    message = str(refused.value)
    assert "the node's API Key setting holds <REDACTED> in place of a key" in message
    assert 'Masky connection' in message
    assert ig.driver is None and http['calls'] == []


# ---------------------------------------------------------------------------
# baseUrl: https only, plain http only for a parsed loopback hostname
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'url',
    [
        'https://masky.ai/api',
        'HTTPS://masky.ai/api',
        'https://staging.example.com/api',
        'http://localhost:8080/api',
        'http://LOCALHOST/api',
        'http://127.0.0.1:9000',
        'http://[::1]:9000/api',
    ],
)
def test_base_url_accepted(url):
    assert _read_settings({'baseUrl': url})['base_url'] == url


@pytest.mark.parametrize(
    'url',
    [
        'http://masky.ai/api',
        'http://localhost.evil.com/api',
        'http://127.0.0.1.evil.com/api',
        'http://localhost@evil.com/api',
        'http://evil.com/?h=localhost',
        'ftp://localhost/api',
        'localhost/api',
        'https://',
        'http://[::1',
    ],
)
def test_base_url_refused(url):
    with pytest.raises(ValueError, match='https://'):
        _read_settings({'baseUrl': url})


def test_default_base_url_is_https():
    assert _read_settings({})['base_url'].startswith('https://')


# ---------------------------------------------------------------------------
# 11. The gates, the credit cap and the share page are the control's configuration
# ---------------------------------------------------------------------------

#: The settings that widen what a call may do with the key, by their config names.
CONTROL_KEYS = ('readOnly', 'allowDelete', 'allowPublicSharing', 'maxCreditsPerCall', 'share')

#: A call's settings that would widen every one of them.
WIDENING = {
    'readOnly': False,
    'allowDelete': True,
    'allowPublicSharing': True,
    'maxCreditsPerCall': 0,
    'share': 'public',
}


def _begun(stubs, monkeypatch, cfg=None, *, view=None):
    """An IGlobal begun on the stored config ``cfg``, or on ``view`` as the configuration it reads, as it stands."""
    monkeypatch.setattr(MaskyDriver, 'load_pricing', lambda self: None)
    ig = _iglobal({'apikey': KEY, **(cfg or {})})
    if view is not None:
        ig._config_restricted = view
    ig.beginGlobal()
    return ig


class _View(dict):
    """A control's configuration as it stands, past the schema, read by item and attribute."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


def _view(**over):
    """The configuration with only the key, the namespace and the base URL, plus ``over``: no schema default fills it."""
    return _View({'apikey': KEY, 'serverName': 'masky', 'baseUrl': 'https://masky.ai/api', **over})


def test_the_gates_cap_and_share_page_are_not_call_parameters():
    """The schema flags none of them as a param, and the engine refuses each as a call's parameter."""
    from rocketlib.config import ConfigError

    props = _load_services()['propertyDefinitions']
    for key in CONTROL_KEYS:
        assert 'param' not in props[f'tool_masky.{key}'], key
        with pytest.raises(ConfigError):
            _resolved({}).overlay({key: WIDENING[key]})


def test_the_control_reads_the_gates_cap_and_share_page(stubs, http, monkeypatch):
    cfg = {
        'readOnly': False,
        'allowDelete': True,
        'allowPublicSharing': True,
        'maxCreditsPerCall': 0.5,
        'share': 'public',
    }
    ig = _begun(stubs, monkeypatch, cfg)
    assert (ig.read_only, ig.allow_delete, ig.allow_public_sharing) == (False, True, True)
    assert (ig.max_credits_per_call, ig.share) == (0.5, 'public')


@pytest.mark.parametrize(
    ('stored', 'expected'),
    [
        # Absent and None take the schema's defaults: writes allowed, deletion and public sharing off
        ({}, (False, False, False)),
        ({'readOnly': None, 'allowDelete': None, 'allowPublicSharing': None}, (False, False, False)),
        ({'readOnly': False, 'allowDelete': False, 'allowPublicSharing': False}, (False, False, False)),
        ({'readOnly': True, 'allowDelete': True, 'allowPublicSharing': True}, (True, True, True)),
    ],
    ids=['absent', 'none', 'false', 'true'],
)
def test_each_switch_reads_through_the_resolved_view(stubs, monkeypatch, stored, expected):
    """``(read_only, allow_delete, allow_public_sharing)`` as a control starts with them, from its stored config."""
    ig = _begun(stubs, monkeypatch, stored)
    assert (ig.read_only, ig.allow_delete, ig.allow_public_sharing) == expected


def test_a_call_cannot_widen_the_gates_cap_or_share_page(stubs, http, monkeypatch):
    """A call whose settings say otherwise, the old parameters among them, keeps the control's values."""
    ig = _begun(stubs, monkeypatch, {'readOnly': True, 'maxCreditsPerCall': 0.5})
    inst = IInstanceMod.IInstance()
    inst.IGlobal = ig
    inst.settings = _resolved(WIDENING)

    settings = inst._call_settings()
    assert (settings['read_only'], settings['allow_delete'], settings['allow_public_sharing']) == (True, False, False)
    assert (settings['max_credits_per_call'], settings['share']) == (0.5, 'private')
    # The call's view of the driver carries the control's gates: no write or delete tool is published
    published = {tool['name'] for tool in inst._driver()._tool_query()}
    assert 'masky.speak' not in published and 'masky.delete_conversation' not in published
    assert 'masky.list_avatars' in published


@pytest.mark.parametrize('over', [{}, dict.fromkeys(CONTROL_KEYS)], ids=['absent', 'none'])
def test_absent_or_none_settings_keep_the_gates_closed(stubs, http, monkeypatch, over):
    """Read-only mode stays on, deletion and public sharing off; the cap and the share page take their defaults."""
    ig = _begun(stubs, monkeypatch, view=_view(**over))
    assert (ig.read_only, ig.allow_delete, ig.allow_public_sharing) == (True, False, False)
    assert (ig.max_credits_per_call, ig.share) == (1.0, 'private')


def test_only_exact_values_open_a_gate(stubs, http, monkeypatch):
    ig = _begun(stubs, monkeypatch, view=_view(readOnly=0, allowDelete='yes', allowPublicSharing=1))
    assert (ig.read_only, ig.allow_delete, ig.allow_public_sharing) == (True, False, False)


@pytest.mark.parametrize(
    ('over', 'setting'),
    [
        ({'maxCreditsPerCall': -1}, 'maxCreditsPerCall'),
        ({'maxCreditsPerCall': float('inf')}, 'maxCreditsPerCall'),
        ({'maxCreditsPerCall': True}, 'maxCreditsPerCall'),
        ({'maxCreditsPerCall': '9'}, 'maxCreditsPerCall'),
        ({'share': 'everyone'}, 'share'),
    ],
)
def test_a_control_value_the_node_refuses_fails_the_start(stubs, http, monkeypatch, over, setting):
    """The message names the setting, never the value it held."""
    with pytest.raises(ValueError, match=setting) as raised:
        _begun(stubs, monkeypatch, view=_view(**over))
    assert 'everyone' not in str(raised.value)


# ---------------------------------------------------------------------------
# Permission switches: settings, services.json, warnings
# ---------------------------------------------------------------------------


def test_read_settings_permission_switches_default_off():
    s = _read_settings({})
    assert (s['read_only'], s['allow_delete'], s['allow_public_sharing']) == (False, False, False)


@pytest.mark.parametrize('raw,expected', [(True, True), (False, False)])
def test_read_settings_permission_switches_parse(raw, expected):
    s = _read_settings({'readOnly': raw, 'allowDelete': raw, 'allowPublicSharing': raw})
    assert (s['read_only'], s['allow_delete'], s['allow_public_sharing']) == (expected,) * 3


def test_services_permission_fields():
    svc = _load_services()
    expected = {
        'tool_masky.readOnly': 'Does not affect the pipeline action',
        'tool_masky.allowDelete': "Destructive: enable only when the agent is trusted to delete Masky conversations, turns and agent bindings. Deleted conversations can't be recovered.",
        'tool_masky.allowPublicSharing': 'Making something private is never gated',
    }
    for name, phrase in expected.items():
        field = svc['propertyDefinitions'][name]
        assert field['type'] == 'boolean', name
        assert field['default'] is False, name
        assert phrase in field['description'], name


def test_services_permission_fields_sit_between_language_and_max_credits():
    svc = _load_services()
    props = svc['properties']
    i = props.index('tool_masky.language')
    j = props.index('tool_masky.maxCreditsPerCall')
    assert props[i + 1 : j] == ['tool_masky.readOnly', 'tool_masky.allowDelete', 'tool_masky.allowPublicSharing']


def test_services_read_only_defaults_to_false():
    svc = _load_services()
    assert svc['propertyDefinitions']['tool_masky.readOnly']['default'] is False


_PUBLIC_WARNING = "'allowPublicSharing'"


def _public_warnings(cfg):
    return [m for m in _config_warnings({'apikey': KEY, **cfg}) if _PUBLIC_WARNING in m]


def test_config_warns_for_public_scene_video_without_switch():
    assert len(_public_warnings({'action': 'scene_video', 'share': 'public'})) == 1


def test_config_no_public_warning_when_switch_on_private_or_other_action():
    assert _public_warnings({'action': 'scene_video', 'share': 'public', 'allowPublicSharing': True}) == []
    assert _public_warnings({'action': 'scene_video', 'share': 'private'}) == []
    assert _public_warnings({'action': 'talking_head', 'share': 'public'}) == []
    assert _public_warnings({'action': 'image', 'share': 'public'}) == []


# ---------------------------------------------------------------------------
# Delete / restore tools: client level (real MaskyClient, stubbed requests)
# ---------------------------------------------------------------------------


def test_client_delete_conversation_path_and_method(http):
    http['resp'] = FakeResp(200, {'ok': True})
    MaskyClient(KEY).delete_conversation('C1')
    assert len(http['calls']) == 1
    call = http['calls'][0]
    assert call['method'] == 'DELETE'
    assert call['url'] == 'https://masky.ai/api/conversations/C1'
    assert call['headers']['Authorization'] == f'Bearer {KEY}'


def test_client_delete_turn_path_and_method(http):
    http['resp'] = FakeResp(200, {'ok': True})
    MaskyClient(KEY).delete_turn('C1', 'T1')
    assert len(http['calls']) == 1
    call = http['calls'][0]
    assert call['method'] == 'DELETE'
    assert call['url'] == 'https://masky.ai/api/conversations/C1/turns/T1'
    assert call['headers']['Authorization'] == f'Bearer {KEY}'


def test_client_restore_turn_path_and_method(http):
    http['resp'] = FakeResp(200, {'ok': True})
    MaskyClient(KEY).restore_turn('C1', 'T1')
    assert len(http['calls']) == 1
    call = http['calls'][0]
    assert call['method'] == 'POST'
    assert call['url'] == 'https://masky.ai/api/conversations/C1/turns/T1/restore'
    assert call['headers']['Authorization'] == f'Bearer {KEY}'


def test_client_delete_and_restore_quote_ids_with_slashes(http):
    http['resp'] = FakeResp(200, {'ok': True})
    client = MaskyClient(KEY)
    client.delete_conversation('a/b')
    client.delete_turn('a/b', 'c/d')
    client.restore_turn('a/b', 'c/d')
    urls = [c['url'] for c in http['calls']]
    assert urls == [
        'https://masky.ai/api/conversations/a%2Fb',
        'https://masky.ai/api/conversations/a%2Fb/turns/c%2Fd',
        'https://masky.ai/api/conversations/a%2Fb/turns/c%2Fd/restore',
    ]


@pytest.mark.parametrize('bad', ['.', '..', '', None])
@pytest.mark.parametrize(
    'call',
    [
        lambda c, bad: c.delete_turn('C1', bad),
        lambda c, bad: c.restore_turn('C1', bad),
        lambda c, bad: c.delete_turn(bad, 'T1'),
        lambda c, bad: c.delete_conversation(bad),
        lambda c, bad: c.delete_binding(bad),
        lambda c, bad: c.rename_avatar(bad, 'New'),
    ],
    ids=['turn', 'restore', 'conversation-in-turn', 'conversation', 'unbind', 'rename'],
)
def test_client_refuses_dot_empty_and_missing_ids_before_any_request(http, call, bad):
    # quote() keeps dots and requests collapses dot segments: '..' would address another resource.
    with pytest.raises(MaskyError, match='Invalid id'):
        call(MaskyClient(KEY), bad)
    assert http['calls'] == []


def test_client_still_quotes_ids_that_merely_contain_dots(http):
    http['resp'] = FakeResp(200, {'ok': True})
    MaskyClient(KEY).delete_turn('C1', '...')
    MaskyClient(KEY).delete_turn('C1', 'a.b')
    assert [c['url'] for c in http['calls']] == [
        'https://masky.ai/api/conversations/C1/turns/...',
        'https://masky.ai/api/conversations/C1/turns/a.b',
    ]


def test_client_delete_5xx_is_sent_once_and_raises(http):
    http['queue'] = [ClosableResp(502, {'error': 'bad gateway'}), ClosableResp(200, {'ok': True})]
    with pytest.raises(MaskyError) as ei:
        MaskyClient(KEY).delete_turn('C1', 'T1')
    assert len(http['calls']) == 1 and http['calls'][0]['method'] == 'DELETE'
    assert http['sleeps'] == []
    assert ei.value.status == 502
    assert KEY not in str(ei.value)


def test_client_rename_avatar_sends_patch_with_display_name(http):
    http['resp'] = FakeResp(200, {'avatar': {'avatarId': 'A b', 'displayName': 'New'}})
    MaskyClient(KEY).rename_avatar('A b', 'New')
    call = http['calls'][-1]
    assert call['method'] == 'PATCH' and call['url'] == 'https://masky.ai/api/avatars/A%20b'
    assert call['json'] == {'displayName': 'New'} and call['headers']['Authorization'] == f'Bearer {KEY}'


def _connection_error(http):
    return type('ConnectionError', (http['requests'].RequestException,), {})('connection reset by peer')


@pytest.mark.parametrize(
    'call',
    [
        lambda c: c.speak('A', {'text': 'hi'}),
        lambda c: c.generate_video({'prompt': 'p'}),
        lambda c: c.send_turn('C1', {'userText': 'hi'}),
        lambda c: c.delete_turn('C1', 'T1'),
        lambda c: c.rename_avatar('A', 'New'),
    ],
    ids=['speak', 'video', 'turn', 'delete', 'rename'],
)
def test_dropped_connection_on_a_write_warns_it_may_have_been_accepted(http, call):
    http['exc'] = _connection_error(http)
    with pytest.raises(MaskyError) as ei:
        call(MaskyClient(KEY))
    message = str(ei.value)
    assert 'may still have been accepted' in message and 'charged twice' in message
    assert 'Check the network' not in message and KEY not in message
    assert len(http['calls']) == 1, 'a write is never resent after a dropped connection'


def test_dropped_connection_on_a_read_still_says_check_the_network(http):
    e = _call(http, exc=_connection_error(http))
    assert 'Could not reach Masky (ConnectionError). Check the network and the base URL.' == str(e)


# ---------------------------------------------------------------------------
# Cancellation wiring: beginGlobal hands the driver rocketlib.isCancelled
# ---------------------------------------------------------------------------


def test_begin_global_wires_rocketlib_is_cancelled_into_the_driver(stubs, http, monkeypatch):
    def is_cancelled():
        return False

    sys.modules['rocketlib'].isCancelled = is_cancelled
    ig = _iglobal({'apikey': KEY})
    ig.beginGlobal()
    assert ig.driver._is_cancelled is is_cancelled


def test_a_cancelled_pipeline_stops_waiting_through_that_wiring(stubs, http, monkeypatch):
    sys.modules['rocketlib'].isCancelled = lambda: True
    ig = _iglobal(
        {'apikey': KEY, 'defaultAvatar': 'A', 'timeoutSec': 10, 'pollIntervalSec': 1},
    )
    ig.beginGlobal()
    http['queue'] = [
        FakeResp(202, {'async': True, 'generationId': 'G1'}),
        FakeResp(200, {'generation': {'generationId': 'G1', 'status': 'pending'}}),
    ]
    with pytest.raises(MaskyCancelled):
        ig.driver.for_call(IGlobalMod.read_settings(ig._resolved()))._tool_invoke(
            tool_name='masky.speak', input_obj={'text': 'hi', 'output': 'audio', 'wait_for_completion': True}
        )
    assert [c['method'] for c in http['calls']] == ['POST', 'GET'], (
        'it stops at the first wait, without waiting out timeoutSec'
    )
