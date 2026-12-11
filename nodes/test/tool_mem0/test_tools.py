# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the tool_mem0 node.

Pure-Python: no server, no engine, no real HTTP. The node module is imported
under composable stubs for ``rocketlib`` and ``ai.common.*`` so the relative
``from .IGlobal import IGlobal`` resolves without the engine runtime, and the
``requests`` call is replaced by patching the module's ``_request_with_retry``
(routed by URL: add vs event-poll vs search). ``time.sleep`` is patched so the
event-poll loop runs instantly.

Covers:
* ``_coerce_messages`` — messages array, ``content`` fallback, role default.
* ``_event_id_of`` — top-level vs results-wrapped event id.
* ``_shape_add`` — terminal SUCCEEDED/FAILED, queued (PENDING / receipt), sync.
* ``_shape_results`` — row shaping incl. memory/text fallback and bare list.
* ``remember`` — POST body, scope, async wait/poll to a terminal event.
* ``recall`` — POST body (top-level ids + top_k), scope requirement, shaping.
"""

from __future__ import annotations

import runpy
import sys
import types
from pathlib import Path

import pytest

_NODE_DIR = Path(__file__).resolve().parent.parent.parent / 'src' / 'nodes' / 'tool_mem0'

#: The clear-text rule's own file: the node's start refuses the key on plain http:// to another machine with it
_CLEARTEXT_PATH = _NODE_DIR.parents[3] / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils' / 'cleartext.py'


# ---------------------------------------------------------------------------
# Import scaffolding: build FRESH stubs unconditionally. Never read the object
# already in sys.modules — the _saved_core save/restore below restores the real
# one, so a fresh stub can't leak even without the engine loaded.
# ---------------------------------------------------------------------------


def _tool_function(**_meta):
    """Stub @tool_function decorator that records metadata and returns the function."""

    def wrap(fn):
        """Attach tool metadata to the wrapped function and return it."""
        fn.__tool_meta__ = _meta
        return fn

    return wrap


def _ensure_rocketlib() -> None:
    """Install a fresh rocketlib stub so the node imports without the engine."""
    mod = types.ModuleType('rocketlib')
    mod.IInstanceBase = type('IInstanceBase', (), {})
    mod.IGlobalBase = type('IGlobalBase', (), {})
    mod.tool_function = _tool_function
    mod.OPEN_MODE = type('OPEN_MODE', (), {'CONFIG': 'config'})
    for name in ('debug', 'error', 'warning'):
        setattr(mod, name, lambda *a, **k: None)
    sys.modules['rocketlib'] = mod


def _passthrough(args, tool_name=None):
    """Identity stand-in for normalize_tool_input (returns dict args unchanged)."""
    return args if isinstance(args, dict) else {}


def _ensure_ai_common() -> None:
    """Install fresh ``ai.common.*`` stubs so the node imports without the engine."""
    for name in ('ai', 'ai.common', 'ai.common.utils'):
        sys.modules[name] = types.ModuleType(name)
    # Mark containers as packages so sub-imports resolve even if not pre-inserted.
    sys.modules['ai'].__path__ = []
    sys.modules['ai.common'].__path__ = []
    sys.modules['ai.common.utils'].normalize_tool_input = _passthrough
    sys.modules['ai.common.utils'].no_cookie_session = _stand_in_session
    sys.modules['ai.common.utils'].refuse_key_in_clear = runpy.run_path(str(_CLEARTEXT_PATH))['refuse_key_in_clear']
    sys.modules['ai.common.utils'].refuse_url_userinfo = runpy.run_path(str(_CLEARTEXT_PATH))['refuse_url_userinfo']


def _stand_in_session():
    """Build the stand-in ``requests`` session this module's tests read, with the refusing policy.

    A stand-in for the helper, NOT a stand-in for what the helper promises: it cannot show what a
    redirect carries, because that is decided inside the real library. What it keeps is this
    module's own arrangement, where ``requests`` is a stand-in whose session records what was sent
    through it. The redirect itself is read with the real library in
    ``test_tool_mem0_redirect.py``, and that is the test to change if this one ever looks like
    proof of the policy.

    The session comes from the module object the NODE holds, not from ``sys.modules``: this module
    restores ``sys.modules`` after importing the node, so the real library is the one installed by
    the time a test runs, while the node -- and the test that patches ``Session`` on it -- is still
    working with the stand-in.
    """
    from http.cookiejar import DefaultCookiePolicy

    session = IGlobalMod.requests.Session()
    session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
    # As the real helper does (ai.common.utils.no_env_http.no_cookie_session): the node no longer sets it twice
    session.trust_env = False
    return session


def _ensure_requests() -> None:
    """Install a fresh ``requests`` stub — the HTTP layer is patched out anyway."""
    mod = types.ModuleType('requests')
    mod.RequestException = type('RequestException', (Exception,), {})
    exc = types.ModuleType('requests.exceptions')
    exc.Timeout = type('Timeout', (mod.RequestException,), {})
    exc.HTTPError = type('HTTPError', (mod.RequestException,), {})
    mod.exceptions = exc
    mod.request = lambda *a, **k: None

    class HTTPAdapter:
        """Stand-in for requests' adapter: builds its pool manager at construction and points pools at a CA bundle."""

        def __init__(self):
            self.init_poolmanager(10, 10)

        def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
            self.pool_kwargs = pool_kwargs

        def cert_verify(self, conn, url, verify, cert):
            conn.cert_reqs = 'CERT_REQUIRED'
            conn.ca_certs = 'bundled-roots.pem'

    adapters = types.ModuleType('requests.adapters')
    adapters.HTTPAdapter = HTTPAdapter
    mod.adapters = adapters
    sys.modules['requests'] = mod
    sys.modules['requests.exceptions'] = exc
    sys.modules['requests.adapters'] = adapters


def _ensure_tenacity() -> None:
    """Install a fresh ``tenacity`` stub — the retry layer is patched out in tests."""
    mod = types.ModuleType('tenacity')
    mod.Retrying = lambda **_kw: lambda fn, *a, **k: fn(*a, **k)
    # Stop conditions combine with |, as tenacity's do
    mod.stop_after_attempt = lambda *a, **k: 0
    mod.stop_after_delay = lambda *a, **k: 0
    mod.wait_exponential = lambda *a, **k: None
    mod.retry_if_exception = lambda *a, **k: None
    sys.modules['tenacity'] = mod


def _ensure_pkg() -> None:
    """Register a tool_mem0 package pointing at the node source directory."""
    if 'tool_mem0' not in sys.modules:
        pkg = types.ModuleType('tool_mem0')
        pkg.__path__ = [str(_NODE_DIR)]
        sys.modules['tool_mem0'] = pkg


# Stub engine-only deps just long enough to import the node, then restore
# sys.modules so these stubs never leak to sibling tests.
_CORE_STUBS = (
    'rocketlib',
    'ai',
    'ai.common',
    'ai.common.utils',
    'requests',
    'requests.exceptions',
    'requests.adapters',
    'tenacity',
)
_saved_core = {_name: sys.modules.get(_name) for _name in _CORE_STUBS}
# The node package alias and the modules built under it, against the stubs: put back too
_saved_core.update({_n: _m for _n, _m in sys.modules.items() if _n == 'tool_mem0' or _n.startswith('tool_mem0.')})

_ensure_rocketlib()
_ensure_ai_common()
_ensure_requests()
_ensure_tenacity()
_ensure_pkg()

try:
    from tool_mem0 import IInstance as IInstanceMod  # noqa: E402
    from tool_mem0.IInstance import (  # noqa: E402
        IInstance,
        _coerce_messages,
        _event_id_of,
        _shape_add,
        _shape_results,
    )
    from tool_mem0 import IGlobal as IGlobalMod  # noqa: E402
    from tool_mem0.IGlobal import IGlobal  # noqa: E402
finally:
    for _name in [_n for _n in sys.modules if _n == 'tool_mem0' or _n.startswith('tool_mem0.')]:
        _saved_core.setdefault(_name, None)
    for _name, _mod in _saved_core.items():
        if _mod is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _mod


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _pin_normalizer(monkeypatch):
    """Pin the input normalizer to a passthrough per test (scoped + auto-restored).

    Keeps ``remember`` / ``recall`` deterministic regardless of whatever
    ``ai.common.utils`` resolved to, without leaking the patch across tests.
    """
    monkeypatch.setattr(IInstanceMod, 'normalize_tool_input', _passthrough)


def _make_global(**overrides):
    """Build an IGlobal preset with test credentials, carrying the scope and wait settings its calls bind."""
    glb = IGlobal()
    glb.api_key = overrides.pop('api_key', 'm0_test')
    glb.base_url = overrides.pop('base_url', 'https://api.mem0.ai')
    glb.session = overrides.pop('session', 'the-session')
    glb.call_settings = {
        'user_id': 'alice',
        'agent_id': '',
        'run_id': '',
        'app_id': '',
        'infer': True,
        'wait': True,
        'ingest_timeout': 30,
        'search_limit': 10,
        **overrides,
    }
    return glb


@pytest.fixture
def captured(monkeypatch):
    """Patch the HTTP layer (routed by URL) and make event polling instant."""
    state = {'calls': [], 'add': {}, 'event': {}, 'search': []}

    def fake_request(session, method, url, headers, *, payload=None, params=None, **kw):
        """Record the request and return the canned response routed by URL."""
        state['calls'].append(
            {
                'session': session,
                'method': method,
                'url': url,
                'headers': headers,
                'payload': payload,
                'idempotent': kw.get('idempotent', True),
            }
        )
        if '/v1/event/' in url:
            return state['event']
        if '/v1/memories/search/' in url:
            return state['search']
        return state['add']

    monkeypatch.setattr(IInstanceMod, '_request_with_retry', fake_request)
    monkeypatch.setattr(IInstanceMod.time, 'sleep', lambda *a, **k: None)
    return state


def _instance(glb):
    """Construct an IInstance bound to the given IGlobal and the call settings it carries."""
    inst = IInstance()
    inst.IGlobal = glb
    # The scope and the ingest/search options are the call's settings
    inst.settings = types.SimpleNamespace(**glb.call_settings)
    return inst


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_coerce_messages_variants():
    """Messages array, content fallback, and role-default normalization."""
    assert _coerce_messages([{'role': 'user', 'content': 'hi'}], None, None) == [{'role': 'user', 'content': 'hi'}]
    assert _coerce_messages(None, 'I am vegetarian', None) == [{'role': 'user', 'content': 'I am vegetarian'}]
    assert _coerce_messages(None, 'noted', 'assistant') == [{'role': 'assistant', 'content': 'noted'}]
    assert _coerce_messages(None, '   ', None) == []
    assert _coerce_messages([{'role': 'user', 'content': ''}], None, None) == []


def test_event_id_of_variants():
    """Event id parsed from top-level or results-wrapped responses."""
    assert _event_id_of({'event_id': 'e2'}) == 'e2'
    assert _event_id_of({'results': [{'event_id': 'e1', 'status': 'PENDING'}]}) == 'e1'
    assert _event_id_of({'results': []}) == ''
    assert _event_id_of([]) == ''


def test_shape_add_variants():
    """Terminal SUCCEEDED/FAILED, queued, and synchronous add shapes."""
    # Terminal event payload from _await_event -> succeeded with created memories.
    done = _shape_add({'status': 'SUCCEEDED', 'results': [{'id': 'm1', 'memory': 'x'}]}, 'evt_1')
    assert done == {
        'success': True,
        'status': 'succeeded',
        'event_id': 'evt_1',
        'memories_created': [{'id': 'm1', 'memory': 'x'}],
    }
    # Terminal failure.
    failed = _shape_add({'status': 'FAILED'}, 'evt_1')
    assert failed['success'] is False and failed['status'] == 'failed'
    # Non-terminal event -> queued.
    pending = _shape_add({'status': 'PENDING', 'event_id': 'evt_2'})
    assert pending == {'success': True, 'status': 'queued', 'event_id': 'evt_2', 'memories_created': []}
    # Async receipt wrapped in results -> queued, event id lifted out.
    receipt = _shape_add({'results': [{'event_id': 'evt_3', 'status': 'PENDING', 'message': 'queued'}]})
    assert receipt['status'] == 'queued' and receipt['event_id'] == 'evt_3' and receipt['memories_created'] == []
    # Synchronous create (results are real memories) and bare list.
    assert _shape_add({'results': [{'id': 'm1', 'memory': 'x'}]})['status'] == 'succeeded'
    assert _shape_add([{'id': 'm1', 'memory': 'x'}])['memories_created'] == [{'id': 'm1', 'memory': 'x'}]


def test_shape_results_variants():
    """Row shaping incl. memory/text fallback and a bare list."""
    rows = _shape_results(
        [
            {'id': 'm1', 'memory': 'User is vegetarian', 'score': 0.91, 'categories': ['food']},
            {'id': 'm2', 'text': 'Tokyo trip', 'score': 0.6},
        ]
    )
    assert rows[0] == {
        'id': 'm1',
        'memory': 'User is vegetarian',
        'score': 0.91,
        'metadata': {},
        'categories': ['food'],
    }
    assert rows[1]['memory'] == 'Tokyo trip'  # `text` fallback
    assert _shape_results({'results': [{'id': 'm3', 'memory': 'x'}]})[0]['id'] == 'm3'
    assert _shape_results(None) == []


# ---------------------------------------------------------------------------
# remember
# ---------------------------------------------------------------------------


def test_remember_waits_for_event_then_returns_created(captured):
    """Remember polls the event to terminal and returns the created memories."""
    # add() returns a queued receipt; the node polls the event to a terminal state.
    captured['add'] = {'results': [{'event_id': 'evt_1', 'status': 'PENDING', 'message': 'queued'}]}
    captured['event'] = {'status': 'SUCCEEDED', 'results': [{'id': 'm1', 'memory': 'User is vegetarian'}]}
    inst = _instance(_make_global(agent_id='agt_1'))

    out = inst.remember({'content': 'I am vegetarian', 'metadata': {'source': 'onboarding'}})

    assert out['success'] is True
    assert out['status'] == 'succeeded'
    assert out['event_id'] == 'evt_1'
    assert out['memories_created'] == [{'id': 'm1', 'memory': 'User is vegetarian'}]

    add_call = captured['calls'][0]
    assert add_call['method'] == 'POST'
    assert add_call['url'].endswith('/v1/memories/')
    assert add_call['headers']['Authorization'] == 'Token m0_test'
    assert add_call['idempotent'] is False  # non-idempotent write
    p = add_call['payload']
    assert p['messages'] == [{'role': 'user', 'content': 'I am vegetarian'}]
    # Entity ids TOP-LEVEL in the body (never a `filters` dict).
    assert p['user_id'] == 'alice'
    assert p['agent_id'] == 'agt_1'
    assert 'filters' not in p
    assert p['output_format'] == 'v1.1'
    assert p['version'] == 'v2'
    assert p['infer'] is True
    assert p['metadata'] == {'source': 'onboarding'}

    # It polled the documented event endpoint with the add's event id.
    poll_call = captured['calls'][-1]
    assert poll_call['method'] == 'GET'
    assert poll_call['url'].endswith('/v1/event/evt_1/')


def test_remember_wait_off_returns_queued(captured):
    """With wait off, remember returns the queued receipt without polling."""
    captured['add'] = {'results': [{'event_id': 'evt_9', 'status': 'PENDING', 'message': 'queued'}]}
    inst = _instance(_make_global(wait=False))

    out = inst.remember({'content': 'hi'})

    assert out['success'] is True
    assert out['status'] == 'queued'
    assert out['event_id'] == 'evt_9'
    assert out['memories_created'] == []
    # No event poll when wait is off.
    assert [c['url'] for c in captured['calls'] if '/v1/event/' in c['url']] == []


def test_remember_requires_scope(captured):
    """Remember errors (no HTTP call) when no scope is set."""
    inst = _instance(_make_global(user_id=''))
    out = inst.remember({'content': 'hello'})
    assert out['success'] is False
    assert 'scope' in out['error']
    assert captured['calls'] == []


def test_remember_requires_content(captured):
    """Remember errors (no HTTP call) when no messages/content given."""
    inst = _instance(_make_global())
    out = inst.remember({})
    assert out['success'] is False
    assert captured['calls'] == []


# ---------------------------------------------------------------------------
# recall
# ---------------------------------------------------------------------------


def test_recall_builds_body_and_shapes_bare_list(captured):
    """Recall posts top-level ids + top_k and shapes a bare-list response."""
    # mem0 search returns a bare list — _shape_results must tolerate it.
    captured['search'] = [
        {'id': 'm1', 'memory': 'User is vegetarian', 'score': 0.91, 'categories': ['food']},
        {'id': 'm2', 'memory': 'Tokyo trip', 'score': 0.62},
    ]
    inst = _instance(_make_global())

    out = inst.recall({'query': 'what does the user eat?'})

    assert out['success'] is True
    assert out['count'] == 2
    assert out['results'][0]['memory'] == 'User is vegetarian'

    call = captured['calls'][-1]
    assert call['url'].endswith('/v1/memories/search/')
    p = call['payload']
    assert p['query'] == 'what does the user eat?'
    assert p['top_k'] == 10
    # Entity ids TOP-LEVEL in the body (same as add()); never `filters`.
    assert p['user_id'] == 'alice'
    assert 'filters' not in p


def test_recall_run_id_from_args_passed_top_level(captured):
    """per-call run_id is added top-level to the search body."""
    captured['search'] = []
    inst = _instance(_make_global())
    out = inst.recall({'query': 'trip', 'run_id': 'run_x'})
    assert out['success'] is True
    p = captured['calls'][-1]['payload']
    assert p['user_id'] == 'alice'
    assert p['run_id'] == 'run_x'
    assert 'filters' not in p


def test_recall_requires_query(captured):
    """Recall errors (no HTTP call) on an empty query."""
    inst = _instance(_make_global())
    out = inst.recall({'query': '   '})
    assert out['success'] is False
    assert captured['calls'] == []


def test_recall_requires_scope(captured):
    """Recall errors (no HTTP call) when no scope is set."""
    inst = _instance(_make_global(user_id='', agent_id='', run_id='', app_id=''))
    out = inst.recall({'query': 'anything'})
    assert out['success'] is False
    assert 'scope' in out['error']
    assert captured['calls'] == []


def test_one_control_serves_two_calls_with_their_own_scope_and_limit(captured):
    """The default scope and the search limit are each call's: one control, two calls, two bodies."""
    captured['search'] = []
    glb = _make_global()
    first = _instance(glb)
    second = _instance(glb)
    second.settings = types.SimpleNamespace(**{**glb.call_settings, 'user_id': ' bob ', 'search_limit': 3})

    first.recall({'query': 'q'})
    second.recall({'query': 'q'})

    bodies = [call['payload'] for call in captured['calls']]
    assert [(p['user_id'], p['top_k']) for p in bodies] == [('alice', 10), ('bob', 3)]


class _Response:
    """A Mem0 answer with a JSON body and a success status."""

    content = b'{}'

    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        """A success: nothing to raise."""

    def json(self):
        """The answer's body."""
        return self._body


def test_every_request_goes_through_the_session_opened_at_start(monkeypatch):
    """The node's own request path: remember and recall send through the IGlobal's session, which endGlobal closes."""
    sent = []

    class _Cookies:
        policy = None

        def set_policy(self, policy):
            self.policy = policy

    class _Session:
        """Stands in for requests.Session: answers by URL and records what was sent through it."""

        trust_env = True
        closed = False

        def __init__(self):
            self.cookies = _Cookies()
            self.adapters = {}

        def mount(self, prefix, adapter):
            self.adapters[prefix] = adapter

        def request(self, method, url, **kwargs):
            sent.append((self, method, url))
            return _Response([] if '/search/' in url else {'status': 'SUCCEEDED', 'results': []})

        def close(self):
            self.closed = True

    def bypass(*_args, **_kwargs):
        raise AssertionError('a request went around the session')

    monkeypatch.setattr(IInstanceMod.requests, 'Session', _Session, raising=False)
    monkeypatch.setattr(IInstanceMod.requests, 'request', bypass)
    monkeypatch.setattr(IInstanceMod.time, 'sleep', lambda *a, **k: None)
    glb = _make_global()
    glb.config = types.SimpleNamespace(api_key=' m0_test ', base_url='https://api.mem0.ai/')
    glb.beginGlobal()
    session = glb.session
    assert session.trust_env is False
    assert session.cookies.policy.allowed_domains() == ()
    assert isinstance(session.adapters['https://'], IGlobalMod._SystemTrustAdapter)

    inst = _instance(glb)
    inst.remember({'content': 'likes tea'})
    inst.recall({'query': 'tea'})

    assert [(owner, method, url) for owner, method, url in sent] == [
        (session, 'POST', 'https://api.mem0.ai/v1/memories/'),
        (session, 'POST', 'https://api.mem0.ai/v1/memories/search/'),
    ]

    glb.endGlobal()
    assert session.closed is True
    assert glb.session is None


def test_a_blank_key_names_the_setting_never_a_variable():
    """A whitespace-only key with no connection to be had fails the start naming the API key setting, not a variable.

    A whitespace-only key is the connection mode, as the server's "when" reads it; this stand-in has no server, so
    the start fails as a missing connection does.
    """
    glb = _make_global()
    glb.config = types.SimpleNamespace(api_key='   ', base_url='https://api.mem0.ai/')
    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()
    message = str(refused.value)
    assert 'set its API key' in message and 'Settings > Agent Connections' in message
    assert 'ROCKETRIDE_' not in message and '${' not in message


def test_a_self_hosted_server_is_checked_against_the_system_trust_store():
    """Every HTTPS pool gets the system's default context, checking stays on, and no CA bundle is loaded into it."""
    import ssl

    adapter = IGlobalMod._SystemTrustAdapter()
    context = adapter.pool_kwargs['ssl_context']
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True

    conn = types.SimpleNamespace(cert_reqs=None, ca_certs=None, ca_cert_dir=None)
    adapter.cert_verify(conn, 'https://mem0.internal.example/v1/memories/', True, None)
    assert (conn.cert_reqs, conn.ca_certs, conn.ca_cert_dir) == ('CERT_REQUIRED', None, None)
