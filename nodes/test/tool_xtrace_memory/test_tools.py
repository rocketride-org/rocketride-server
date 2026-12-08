# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the xtrace_memory node.

Pure-Python: no server, no engine, no real HTTP. The node module is imported
under composable stubs for ``rocketlib`` and ``ai.common.*`` so the relative
``from .IGlobal import IGlobal`` resolves without the engine runtime, and the
``requests`` call is replaced by patching the module's ``_request_with_retry``.

Covers:
* ``_split_group_ids`` — comma-string / list / empty parsing.
* ``_coerce_messages`` — messages array, ``content`` fallback, role default.
* ``remember`` — payload shape, scope/conv defaults, terminal vs missing user.
* ``recall`` — payload shape, scope requirement, response shaping.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

_NODE_DIR = Path(__file__).resolve().parent.parent.parent / 'src' / 'nodes' / 'tool_xtrace_memory'


# ---------------------------------------------------------------------------
# Import scaffolding: build FRESH stubs unconditionally. Never read the object
# already in sys.modules — the _saved_core save/restore below restores the real
# one, so a fresh stub can't leak even without the engine loaded.
# ---------------------------------------------------------------------------


def _tool_function(**_meta):
    def wrap(fn):
        fn.__tool_meta__ = _meta
        return fn

    return wrap


def _ensure_rocketlib() -> None:
    mod = types.ModuleType('rocketlib')
    mod.IInstanceBase = type('IInstanceBase', (), {})
    mod.IGlobalBase = type('IGlobalBase', (), {})
    mod.tool_function = _tool_function
    mod.OPEN_MODE = type('OPEN_MODE', (), {'CONFIG': 'config'})
    for name in ('debug', 'error', 'warning'):
        setattr(mod, name, lambda *a, **k: None)
    sys.modules['rocketlib'] = mod


def _passthrough(args, tool_name=None):
    return args if isinstance(args, dict) else {}


def _ensure_ai_common() -> None:
    """Install fresh ``ai.common.*`` stubs so the node imports without the engine.

    Deterministic behavior for THIS node is pinned locally after import (see
    below); the fresh stubs never leak thanks to the _saved_core restore.
    """
    for name in ('ai', 'ai.common', 'ai.common.utils', 'ai.common.config'):
        sys.modules[name] = types.ModuleType(name)
    # Mark containers as packages so sub-imports resolve even if not pre-inserted.
    sys.modules['ai'].__path__ = []
    sys.modules['ai.common'].__path__ = []
    sys.modules['ai.common.utils'].normalize_tool_input = _passthrough

    class _Config:
        @staticmethod
        def getNodeConfig(*_a, **_k):
            return {}

    sys.modules['ai.common.config'].Config = _Config


def _ensure_requests() -> None:
    """Install a fresh ``requests`` stub — the HTTP layer is patched out anyway."""
    mod = types.ModuleType('requests')
    mod.RequestException = type('RequestException', (Exception,), {})
    exc = types.ModuleType('requests.exceptions')
    exc.Timeout = type('Timeout', (mod.RequestException,), {})
    exc.HTTPError = type('HTTPError', (mod.RequestException,), {})
    mod.exceptions = exc
    mod.request = lambda *a, **k: None
    sys.modules['requests'] = mod
    sys.modules['requests.exceptions'] = exc


def _ensure_tenacity() -> None:
    """Install a fresh ``tenacity`` stub — the retry layer is patched out in tests."""
    mod = types.ModuleType('tenacity')
    # Retrying(...)(fn) just calls fn once; tests patch _request_with_retry anyway.
    mod.Retrying = lambda **_kw: lambda fn, *a, **k: fn(*a, **k)
    mod.stop_after_attempt = lambda *a, **k: None
    mod.wait_exponential = lambda *a, **k: None
    mod.retry_if_exception = lambda *a, **k: None
    sys.modules['tenacity'] = mod


def _ensure_pkg() -> None:
    if 'tool_xtrace_memory' not in sys.modules:
        pkg = types.ModuleType('tool_xtrace_memory')
        pkg.__path__ = [str(_NODE_DIR)]
        sys.modules['tool_xtrace_memory'] = pkg


# Stub engine-only deps just long enough to import the node, then restore
# sys.modules so these stubs never leak to sibling tests.
_CORE_STUBS = (
    'rocketlib',
    'ai',
    'ai.common',
    'ai.common.utils',
    'ai.common.config',
    'requests',
    'requests.exceptions',
    'tenacity',
)
_saved_core = {_name: sys.modules.get(_name) for _name in _CORE_STUBS}

_ensure_rocketlib()
_ensure_ai_common()
_ensure_requests()
_ensure_tenacity()
_ensure_pkg()

try:
    from tool_xtrace_memory import IInstance as IInstanceMod  # noqa: E402
    from tool_xtrace_memory.IInstance import IInstance, _coerce_messages  # noqa: E402
    from tool_xtrace_memory.IGlobal import IGlobal, _split_group_ids  # noqa: E402
finally:
    for _name, _mod in _saved_core.items():
        if _mod is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _mod

# Pin the input normalizer locally so behavior is deterministic regardless of
# whatever ``ai.common.utils`` resolved to in this session (real or MagicMock).
IInstanceMod.normalize_tool_input = _passthrough


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_global(**overrides):
    glb = IGlobal()
    glb.api_key = 'xtk_test'
    glb.org_id = 'org_test'
    glb.base_url = 'https://api.production.xtrace.ai'
    glb.user_id = 'alice'
    glb.agent_id = ''
    glb.app_id = ''
    glb.group_ids = []
    glb.wait = True
    glb.ingest_timeout = 30
    glb.extract_artifacts = False
    glb.search_mode = 'compose'
    glb.search_limit = 10
    for k, v in overrides.items():
        setattr(glb, k, v)
    return glb


@pytest.fixture
def captured(monkeypatch):
    """Patch the HTTP layer; record the last call and return a canned body."""
    state = {'calls': [], 'response': {}}

    def fake_request(method, url, headers, *, payload=None, params=None, **kw):
        state['calls'].append(
            {
                'method': method,
                'url': url,
                'headers': headers,
                'payload': payload,
                'params': params,
                'idempotent': kw.get('idempotent', True),
            }
        )
        return state['response']

    monkeypatch.setattr(IInstanceMod, '_request_with_retry', fake_request)
    return state


def _instance(glb):
    inst = IInstance()
    inst.IGlobal = glb
    inst._conv_id = 'conv_fixed'
    return inst


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_split_group_ids_variants():
    assert _split_group_ids('grp_a, grp_b ,grp_c') == ['grp_a', 'grp_b', 'grp_c']
    assert _split_group_ids(['grp_a', ' grp_b ']) == ['grp_a', 'grp_b']
    assert _split_group_ids('') == []
    assert _split_group_ids(None) == []


def test_coerce_messages_variants():
    assert _coerce_messages([{'role': 'user', 'content': 'hi'}], None, None) == [{'role': 'user', 'content': 'hi'}]
    # content fallback with default role
    assert _coerce_messages(None, 'I am vegetarian', None) == [{'role': 'user', 'content': 'I am vegetarian'}]
    # explicit role honored
    assert _coerce_messages(None, 'noted', 'assistant') == [{'role': 'assistant', 'content': 'noted'}]
    # blank / empty drops
    assert _coerce_messages(None, '   ', None) == []
    assert _coerce_messages([{'role': 'user', 'content': ''}], None, None) == []


# ---------------------------------------------------------------------------
# remember
# ---------------------------------------------------------------------------


def test_remember_builds_payload_and_returns_terminal(captured):
    captured['response'] = {
        'id': 'job_1',
        'status': 'succeeded',
        'result': {'memories_created': [{'id': 'm1', 'type': 'fact', 'text': 'User is vegetarian'}]},
    }
    inst = _instance(_make_global(extract_artifacts=True, group_ids=['grp_x']))

    out = inst.remember({'content': 'I am vegetarian'})

    assert out['success'] is True
    assert out['status'] == 'succeeded'
    assert out['job_id'] == 'job_1'
    assert out['memories_created'] == [{'id': 'm1', 'type': 'fact', 'text': 'User is vegetarian'}]

    call = captured['calls'][-1]
    assert call['method'] == 'POST'
    assert call['url'].endswith('/v1/memories')
    assert call['params'] == {'wait': 'true'}
    assert call['headers']['x-api-key'] == 'xtk_test'
    assert call['headers']['X-Org-Id'] == 'org_test'
    p = call['payload']
    assert p['messages'] == [{'role': 'user', 'content': 'I am vegetarian'}]
    assert p['user_id'] == 'alice'
    assert p['conv_id'] == 'conv_fixed'
    assert p['extract_artifacts'] is True
    assert p['group_ids'] == ['grp_x']
    # ingest is a non-idempotent write — must not auto-retry on 5xx/timeout
    assert call['idempotent'] is False


def test_remember_requires_user_id(captured):
    inst = _instance(_make_global(user_id=''))
    out = inst.remember({'content': 'hello'})
    assert out['success'] is False
    assert "the node's User id" in out['error']
    assert captured['calls'] == []  # never hit the network


def test_remember_requires_content(captured):
    inst = _instance(_make_global())
    out = inst.remember({})
    assert out['success'] is False
    assert captured['calls'] == []


# ---------------------------------------------------------------------------
# recall
# ---------------------------------------------------------------------------


def test_recall_builds_payload_and_shapes_results(captured):
    captured['response'] = {
        'mode': 'compose',
        'context': '## What we know\n- User is vegetarian',
        'data': [
            {'id': 'm1', 'type': 'fact', 'text': 'User is vegetarian', 'score': 0.91},
            {'id': 'm2', 'type': 'episode', 'text': 'Tokyo trip', 'score': 0.62},
        ],
    }
    inst = _instance(_make_global())

    out = inst.recall({'query': 'what does the user eat?'})

    assert out['success'] is True
    assert out['context'].startswith('## What we know')
    assert out['count'] == 2
    assert out['results'][0] == {'id': 'm1', 'type': 'fact', 'text': 'User is vegetarian', 'score': 0.91}

    call = captured['calls'][-1]
    assert call['url'].endswith('/v1/memories/search')
    p = call['payload']
    assert p['query'] == 'what does the user eat?'
    assert p['mode'] == 'compose'
    assert p['limit'] == 10
    assert p['user_id'] == 'alice'


def test_recall_requires_query(captured):
    inst = _instance(_make_global())
    out = inst.recall({'query': '   '})
    assert out['success'] is False
    assert captured['calls'] == []


def test_recall_requires_scope(captured):
    inst = _instance(_make_global(user_id='', group_ids=[], agent_id='', app_id=''))
    out = inst.recall({'query': 'anything'})
    assert out['success'] is False
    assert 'scope' in out['error']
    assert captured['calls'] == []


def test_recall_group_scope_from_the_node(captured):
    captured['response'] = {'mode': 'retrieve', 'context': None, 'data': []}
    inst = _instance(_make_global(user_id='', group_ids=['grp_tokyo']))
    out = inst.recall({'query': 'trip', 'mode': 'retrieve'})
    assert out['success'] is True
    assert out['context'] == ''
    p = captured['calls'][-1]['payload']
    assert p['group_ids'] == ['grp_tokyo']
    assert p['mode'] == 'retrieve'
    assert 'user_id' not in p


# ---------------------------------------------------------------------------
# The memory scope is the node's: the model cannot name it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('tool', 'args'),
    [
        ('remember', {'content': 'note', 'user_id': 'bob'}),
        ('remember', {'content': 'note', 'group_ids': ['grp_other']}),
        ('recall', {'query': 'q', 'user_id': 'bob'}),
        ('recall', {'query': 'q', 'group_ids': ['grp_other']}),
        ('recall', {'query': 'q', 'user_id': 'alice'}),
    ],
)
def test_a_tool_call_that_names_the_scope_is_refused_and_sends_nothing(captured, tool, args):
    """A user id or group ids in a tool call are refused, even the node's own value: no request goes out."""
    inst = _instance(_make_global(group_ids=['grp_mine']))

    out = getattr(inst, tool)(args)

    assert out['success'] is False
    assert 'set on the node, not by a call' in out['error']
    assert captured['calls'] == []


def test_neither_tool_offers_the_scope_and_neither_takes_other_arguments():
    """The tool schemas list no user id or group ids, and allow no argument they do not list."""
    for name in ('remember', 'recall'):
        schema = getattr(IInstance, name).__tool_meta__['input_schema']
        assert not {'user_id', 'group_ids'} & set(schema['properties']), name
        assert schema['additionalProperties'] is False, name


def test_both_tools_send_only_the_nodes_scope(captured):
    """Both tools (remember, recall) send the configured user id and group ids, whatever else the call carries."""
    captured['response'] = {'id': 'job_1', 'status': 'succeeded', 'result': {}}
    inst = _instance(_make_global(group_ids=['grp_a']))
    inst.remember({'content': 'note'})
    captured['response'] = {'mode': 'compose', 'context': '', 'data': []}
    inst.recall({'query': 'q'})

    bodies = [call['payload'] for call in captured['calls']]
    assert [(p['user_id'], p['group_ids']) for p in bodies] == [('alice', ['grp_a'])] * 2
