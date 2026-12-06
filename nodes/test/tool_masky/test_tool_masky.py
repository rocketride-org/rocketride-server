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

import dataclasses
import hashlib
import json
import sys
import types
from email.utils import format_datetime
from datetime import datetime, timedelta, timezone

import pytest

# Imported before the stubs replace "ai": the connection mode imports these where it uses them
import ai.egress.client  # noqa: F401
import ai.egress.sdk

from ._stubs import NODE_DIR, PROXY_URL, StubSession, make_depends, make_requests, rocketlib_package, scoped_stubs

with scoped_stubs():
    from tool_masky import IGlobal as IGlobalMod  # noqa: E402
    from tool_masky import IInstance as IInstanceMod  # noqa: E402,F401
    from tool_masky import masky_core as core  # noqa: E402
    from tool_masky.masky_client import MaskyClient  # noqa: E402
    from tool_masky.masky_core import MaskyCancelled, MaskyError  # noqa: E402
    from tool_masky.masky_driver import MaskyDriver  # noqa: E402

KEY = 'mky_SECRET_KEY_123'  # gitleaks:allow -- fake key; tests assert it never appears in errors

#: The connection the server names the node's in connection mode (R377): a stable id, no secret.
CONNECTION = '0f1e2d3c4b5a69788796a5b4c3d2e1f0'


def _resolved(partial: dict):
    """Resolve a partial stored config through the engine's schema for tool_masky, as ``IGlobal.config`` does."""
    import rocketlib
    from rocketlib.config import resolveConfig

    schema = rocketlib.getServiceSchema('tool_masky')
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

    stubs.requests.request = fake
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
    assert 'ROCKETRIDE_MASKY_KEY' in str(e) and 'ROCKETRIDE_MASKY_API_KEY' not in str(e)
    assert e.status == 401
    assert KEY not in str(e)


def test_auth_errors_403_is_a_refusal_not_a_bad_key(http):
    e = _call(http, FakeResp(403, {'error': 'nope'}))
    assert 'Masky refused access to /voices' in str(e) and 'nope' in str(e)
    assert 'rejected the API key' not in str(e)
    assert e.status == 403
    assert KEY not in str(e)


def test_error_for_status_401_mentions_env():
    e = core.error_for_status(401, {}, method='GET', path='/voices')
    assert 'ROCKETRIDE_MASKY_KEY' in str(e) and e.status == 401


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
    """The key arrives through the node config only (a ${ROCKETRIDE_MASKY_KEY} reference resolved per call)."""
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


def test_config_warnings_unfilled_key_placeholder():
    msgs = _config_warnings({'apikey': '${ROCKETRIDE_MASKY_KEY}'})
    assert any('unfilled placeholder' in m for m in msgs)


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


# ---------------------------------------------------------------------------
# The API key chooses the mode: set, the node's own key as before; empty, its connection
# ---------------------------------------------------------------------------


@pytest.fixture
def connection(monkeypatch):
    """``self.server`` hands out the node's connection at the stand-in proxy; its session hands requests to the stub.

    ``server`` is a property of the engine's base class: the node's own class shadows it.
    """
    from test._egress import egress_credential

    state = types.SimpleNamespace(credentials=[], sessions=[])

    def credential():
        found = dataclasses.replace(egress_credential(PROXY_URL), connection=CONNECTION)
        state.credentials.append(found)
        return found

    def session_for(found):
        session = StubSession(found)
        state.sessions.append(session)
        return session

    monkeypatch.setattr(IGlobalMod.IGlobal, 'server', types.SimpleNamespace(credential=credential))
    monkeypatch.setattr(ai.egress.sdk, 'sdk_requests_session', session_for)
    return state


def test_a_key_set_runs_the_own_key_path_and_asks_for_no_connection(stubs, http, connection, monkeypatch):
    """The key set: the request Masky receives is the one it received before the connection existed."""
    ig = _iglobal({'apikey': KEY})
    ig.beginGlobal()
    assert connection.credentials == [] and connection.sessions == []
    client = ig.driver._client
    assert client._session is None and client._api_key == KEY and client._base_url == 'https://masky.ai/api'
    # The account is the key and endpoint's digest, as before, so a caller's live conversation continues
    assert ig.account == hashlib.sha256(json.dumps(['https://masky.ai/api', KEY]).encode('utf-8')).hexdigest()[:16]
    http['resp'] = FakeResp(200, {'voices': []})
    client.list_voices()
    call = http['calls'][-1]
    assert call['url'] == 'https://masky.ai/api/voices'
    assert call['headers'] == {'Accept': 'application/json', 'Authorization': f'Bearer {KEY}'}


def test_a_variable_reference_is_a_set_key_and_asks_for_no_connection(stubs, connection):
    """A ${ROCKETRIDE_MASKY_KEY} reference is set (the server's when reads it so): own-key mode, its checks as before."""
    ig = _iglobal({'apikey': '${ROCKETRIDE_MASKY_KEY}'})
    with pytest.raises(ValueError, match='unfilled placeholder'):
        ig.beginGlobal()
    assert connection.credentials == []


@pytest.mark.parametrize('stored', [{}, {'apikey': ''}, {'apikey': '   '}])
def test_an_empty_key_runs_on_the_connection_and_holds_no_key(stubs, http, connection, monkeypatch, stored):
    """The key empty: the client is the connection's, its requests carry no key, and the host's variable is not read."""
    monkeypatch.setenv('ROCKETRIDE_MASKY_KEY', KEY)
    ig = _iglobal(stored)
    ig.beginGlobal()
    ([credential], [session]) = (connection.credentials, connection.sessions)
    client = ig.driver._client
    assert session.credential is credential and client._session is session
    assert client._base_url == PROXY_URL and client._api_key == ''
    # The account is the connection's id: a new mode, so no own-key conversation is affected
    assert ig.account == IGlobalMod.account_of(CONNECTION)
    http['resp'] = FakeResp(200, {'voices': []})
    client.list_voices()
    call = http['calls'][-1]
    assert call['url'] == f'{PROXY_URL}/voices'
    assert call['headers'] == {'Accept': 'application/json'}
    assert KEY not in json.dumps(http['calls'], default=str) and KEY not in json.dumps(vars(client), default=str)


def test_the_connection_account_never_equals_an_own_key_account(stubs, connection):
    own = hashlib.sha256(json.dumps(['https://masky.ai/api', KEY]).encode('utf-8')).hexdigest()[:16]
    assert IGlobalMod.account_of(CONNECTION) != own
    assert IGlobalMod.account_of(CONNECTION) != IGlobalMod.account_of('ffffffffffffffffffffffffffffffff')
    assert IGlobalMod.account_of('') == IGlobalMod.account_of('')


def test_an_empty_key_with_no_connection_names_both_remedies(stubs, monkeypatch):
    """The server gave no connection (the key read as set where it decided): the node says what to do."""
    from rocketlib.gateway import NoConnectionError

    def refuse():
        raise NoConnectionError('this node has no connection')

    monkeypatch.setattr(IGlobalMod.IGlobal, 'server', types.SimpleNamespace(credential=refuse))
    ig = _iglobal({})
    with pytest.raises(NoConnectionError, match='apikey is saved empty'):
        ig.beginGlobal()
    assert ig.driver is None


def test_a_changed_base_url_is_not_read_on_a_connection_and_says_so(stubs, http, connection):
    from ._stubs import WARNINGS

    WARNINGS.clear()
    ig = _iglobal({'baseUrl': 'https://staging.example.com/api'})
    ig.beginGlobal()
    assert ig.driver._client._base_url == PROXY_URL
    assert any("connection's Custom endpoint" in message for message in WARNINGS)


def test_a_connection_401_names_the_connection_and_an_own_key_401_the_field(http):
    http['resp'] = FakeResp(401, {'error': 'nope'})
    with pytest.raises(MaskyError) as on_connection:
        MaskyClient('', base_url=PROXY_URL, session=StubSession()).list_voices()
    assert "the node's Masky connection" in str(on_connection.value) and 'ROCKETRIDE_' not in str(on_connection.value)
    with pytest.raises(MaskyError) as own:
        MaskyClient(KEY).list_voices()
    assert str(own.value) == 'Masky rejected the API key. Set it on the node or in ROCKETRIDE_MASKY_KEY.'


def test_end_global_on_a_connection_closes_its_session(stubs, connection):
    ig = _iglobal({})
    ig.beginGlobal()
    [session] = connection.sessions
    ig.endGlobal()
    assert session.closed is True and ig.driver is None


def test_services_declare_the_connection_only_when_the_key_is_empty():
    svc = _load_services()
    assert svc['credentials'] == {'type': 'masky', 'when': {'apikey': [None]}}
    # Nothing is dropped: every field a pipe had stays
    assert svc['legacy']['dropped'] == [] and 'warn' not in svc['legacy']
    assert 'tool_masky.apikey' in svc['properties'] and 'tool_masky.baseUrl' in svc['properties']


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
    """The agent tools read every render setting whatever the pipeline action, so none hides behind a branch."""
    svc = _load_services()
    shown = set(_shape_props(svc))
    for name in svc['propertyDefinitions']:
        assert name in shown, name


def test_services_every_setting_read_settings_reads_has_a_default_or_is_optional():
    svc = _load_services()
    for name, field in svc['propertyDefinitions'].items():
        if name == 'tool_masky.apikey':
            # Optional: empty means the node's connection; its account variable is kept
            assert field.get('optional') is True and 'required' not in field
            assert field['secret'] is True and field['env'] == 'ROCKETRIDE_MASKY_KEY'
            continue
        assert 'default' in field or field.get('optional'), name


def test_begin_global_rejects_unfilled_key_placeholder(stubs, http, monkeypatch):
    """A ${ROCKETRIDE_MASKY_KEY} placeholder with no saved value must stop the node, not reach Masky as the key."""
    ig = _iglobal({'apikey': '${ROCKETRIDE_MASKY_KEY}'})
    with pytest.raises(ValueError, match='unfilled placeholder'):
        ig.beginGlobal()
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
