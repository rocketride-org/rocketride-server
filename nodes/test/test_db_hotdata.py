# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the db_hotdata node (no network).

Covers the REST client's retry policy, the lock-guarded ephemeral-database
lifecycle, and the get_schema / execute tool surface. Every dependency on the
engine runtime or the network is stubbed into sys.modules before import and
popped afterwards, so nothing leaks into other nodes' tests under a full
`builder nodes:test-full` run. httpx is the real one: the REST client's two
httpx clients are stood in for by recorders that replay a queued list of
outcomes, and the IGlobal's connection comes from the test stand-in server.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

from ._operator_ca import built_contexts, certifi_names, common_names, no_operator_ca, operator_ca
from ._operator_ca import private_ca as _operator_private_ca

# ---------------------------------------------------------------------------
# Stubs
# ---------------------------------------------------------------------------

_WARNING_CALLS: list[str] = []
_DEBUG_CALLS: list[str] = []
_NORMALIZE_CALLS: list[str] = []


def _reset_logs() -> None:
    _WARNING_CALLS.clear()
    _DEBUG_CALLS.clear()
    _NORMALIZE_CALLS.clear()


def _stub_warning(msg, *_a, **_k) -> None:
    _WARNING_CALLS.append(str(msg))


def _stub_debug(msg, *_a, **_k) -> None:
    _DEBUG_CALLS.append(str(msg))


def _stub_normalize(args, **kw):
    _NORMALIZE_CALLS.append(kw.get('tool_name', 'tool'))
    return args if isinstance(args, dict) else {}


class _StubQuestion:
    """Records what the node puts in front of the LLM so prompts can be asserted."""

    def __init__(self, role=''):
        self.role = role
        self.instructions = []
        self.contexts = []
        self.examples = []
        self.goals = []
        self.questions = []

    def addInstruction(self, title, text):
        self.instructions.append((title, text))

    def addContext(self, text):
        self.contexts.append(text)

    def addExample(self, q, a):
        self.examples.append((q, a))

    def addGoal(self, text):
        self.goals.append(text)

    def addQuestion(self, text):
        self.questions.append(text)

    def all_text(self):
        parts = [t for _, t in self.instructions] + self.contexts + self.goals + self.questions
        return '\n'.join(parts)


class _StubAnswer:
    """Mirrors rocketride.schema.Answer: getJson is a bare json.loads that raises.

    Agents write their answer as text (``Answer(expectJson=False)``), so the
    stub must reproduce that path exactly - a stub that returned None for prose
    would hide the failure the answers lane exists to survive.
    """

    def __init__(self, payload=None):
        self._payload = payload
        self.answer = None

    def getJson(self):
        if self._payload is None:
            return None
        if isinstance(self._payload, (dict, list)):
            return self._payload
        try:
            return json.loads(self._payload)
        except json.JSONDecodeError:
            raise ValueError('Answer is not in JSON format.')

    def getText(self):
        if self._payload is None:
            return ''
        if isinstance(self._payload, (dict, list)):
            return json.dumps(self._payload)
        return str(self._payload)

    def setAnswer(self, text):
        self.answer = text


def _llm_reply(text):
    """The connected LLM's reply as an LLM node gives it: a real text Answer holding ``text``."""
    from ai.common.schema import Answer

    reply = Answer()
    reply.setAnswer(text)
    return reply


class _StubInstanceBase:
    """Stand-in for IInstanceBase: the call's ``settings`` and the node's ``state``, as a test sets them."""

    @property
    def settings(self):
        """The call's settings, as the real IInstanceBase serves them."""
        return self._settings

    @property
    def state(self):
        """The node's state door, as the real IInstanceBase serves it."""
        return self._state


class _FakeState:
    """The node's ``self.state`` (plan 5.7) in memory: one store every instance of a control shares.

    Values pass through JSON, as the server stores them, and ``lock`` serializes
    a read-modify-write the way the server's lease does.
    """

    def __init__(self):
        self.values = {}
        self.ttls = {}
        self._locks = {}
        self._guard = threading.Lock()

    def get(self, key):
        raw = self.values.get(key)
        return None if raw is None else json.loads(raw)

    def put(self, key, value, ttl=None):
        self.values[key] = json.dumps(value)
        self.ttls[key] = ttl

    def delete(self, key):
        self.values.pop(key, None)

    @contextlib.contextmanager
    def lock(self, key):
        with self._guard:
            held = self._locks.setdefault(key, threading.RLock())
        with held:
            yield


def _build_import_stubs() -> dict:
    rocketlib = types.ModuleType('rocketlib')
    rocketlib.IInstanceBase = _StubInstanceBase
    rocketlib.IGlobalBase = object
    rocketlib.tool_function = lambda *_a, **_k: lambda fn: fn
    rocketlib.warning = _stub_warning
    rocketlib.debug = _stub_debug
    rocketlib.error = lambda *_a, **_k: None
    rocketlib.OPEN_MODE = SimpleNamespace(CONFIG='config')

    rocketlib_types = types.ModuleType('rocketlib.types')
    rocketlib_types.IInvokeLLM = SimpleNamespace(Ask=lambda question=None: SimpleNamespace(question=question))
    rocketlib.types = rocketlib_types

    ai_pkg = types.ModuleType('ai')
    ai_pkg.__path__ = []
    ai_common = types.ModuleType('ai.common')
    ai_common.__path__ = []
    ai_utils = types.ModuleType('ai.common.utils')
    ai_utils.normalize_tool_input = _stub_normalize
    ai_config = types.ModuleType('ai.common.config')
    ai_config.Config = SimpleNamespace(getNodeConfig=lambda *_a, **_k: {})
    ai_schema = types.ModuleType('ai.common.schema')
    ai_schema.Question = _StubQuestion
    # The real Answer the node builds, so a test reads it as a caller does (its text, or its error);
    # imported before the stub packages go in, as the sanitizer below is
    real_schema = importlib.import_module('ai.common.schema')
    ai_schema.Answer = real_schema.Answer
    ai_schema.AnswerError = real_schema.AnswerError
    # The real sanitizer, not a stand-in: the client's error text is asserted as it sanitizes it.
    # Imported before the stub packages go in, so it comes from the real ``ai.common``.
    ai_egress_chat = importlib.import_module('ai.common.egress_chat')

    return {
        'rocketlib': rocketlib,
        'rocketlib.types': rocketlib_types,
        'ai': ai_pkg,
        'ai.common': ai_common,
        'ai.common.utils': ai_utils,
        'ai.common.config': ai_config,
        'ai.common.schema': ai_schema,
        'ai.common.egress_chat': ai_egress_chat,
    }


# ---------------------------------------------------------------------------
# Load the node modules as a synthetic package so relative imports resolve.
# ---------------------------------------------------------------------------

_NODE_DIR = Path(__file__).resolve().parent.parent / 'src' / 'nodes' / 'db_hotdata'
_PKG = 'db_hotdata_under_test'


def _load_modules():
    stubs = _build_import_stubs()
    # Force the stubs in, remembering whatever was there. Installing only when a
    # name is absent works in isolation but not under `builder nodes:test`, where
    # the real rocketlib/ai.common are already imported by other nodes'
    # tests - the module under test would then bind the real objects and every
    # assertion about captured warnings or normalize_tool_input would fail.
    saved = {name: sys.modules.get(name) for name in stubs}
    for name, module in stubs.items():
        sys.modules[name] = module

    pkg = types.ModuleType(_PKG)
    pkg.__path__ = [str(_NODE_DIR)]
    sys.modules[_PKG] = pkg
    loaded = [_PKG]

    try:
        mods = {}
        for short in ('hotdata_client', 'hotdata_schema', 'IGlobal', 'IInstance'):
            dotted = f'{_PKG}.{short}'
            spec = importlib.util.spec_from_file_location(dotted, _NODE_DIR / f'{short}.py')
            module = importlib.util.module_from_spec(spec)
            sys.modules[dotted] = module
            loaded.append(dotted)
            spec.loader.exec_module(module)
            mods[short] = module
        return mods
    finally:
        for name in loaded:
            sys.modules.pop(name, None)
        # Restore exactly what was there so nothing leaks into other nodes' tests.
        for name, original in saved.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original


_MODS = _load_modules()
client_mod = _MODS['hotdata_client']
schema_mod = _MODS['hotdata_schema']
iglobal_mod = _MODS['IGlobal']
iinstance_mod = _MODS['IInstance']


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _Resp:
    def __init__(self, status_code=200, body=None, headers=None, text=''):
        self.status_code = status_code
        self._body = body if body is not None else {}
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._body


class _Recorder:
    """Stands in for the node's two httpx clients' ``request``, replaying a queued list of outcomes.

    Each call records which client sent it (``via``: ``api`` or ``uploads``),
    so a test can tell a call to Hotdata's API from an upload's PUT.
    """

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(self, method, url, via='api', **kw):
        self.calls.append({'method': method, 'url': url, 'via': via, **kw})
        outcome = self.outcomes.pop(0) if self.outcomes else _Resp()
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def client(self, via):
        """A stand-in httpx client whose ``request`` records here as ``via``."""
        return SimpleNamespace(request=lambda method, url, **kw: self(method, url, via=via, **kw))


class _ArrivalLock:
    """A lock that counts the threads that have come to take it, so a test can hold one until the rest wait on it."""

    def __init__(self):
        """An unlocked lock no thread has come to yet."""
        self._lock = threading.Lock()
        self._arrived = 0
        self._changed = threading.Condition()

    def __enter__(self):
        """Count this thread as arrived, then take the lock."""
        # Step 1: count the arrival before blocking, so a holder waiting for it sees this thread at the lock
        with self._changed:
            self._arrived += 1
            self._changed.notify_all()

        # Step 2: take the lock, blocking while another thread holds it
        self._lock.acquire()
        return self

    def __exit__(self, *exc_info):
        """Release the lock; an exception raised in the block propagates."""
        self._lock.release()
        return False

    def wait_for_arrivals(self, count, timeout):
        """True once ``count`` threads have come to take the lock; False if ``timeout`` seconds pass first."""
        with self._changed:
            return self._changed.wait_for(lambda: self._arrived >= count, timeout=timeout)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    _reset_logs()
    monkeypatch.setattr(client_mod.time, 'sleep', lambda *_a: None)
    yield


def _client(outcomes):
    recorder = _Recorder(outcomes)
    c = client_mod.HotdataClient(http=recorder.client('api'), uploads=recorder.client('uploads'), retry_budget_s=30.0)
    return c, recorder


# The node's per-call params at the values these tests assume
_CALL_DEFAULTS = {
    'table': 'pipeline_data',
    'db_description': '',
    'max_attempts': 3,
    'max_execute_rows': 25000,
    'job_timeout_secs': 30,
    'async_after_ms': 5000,
}


def _global(**overrides):
    """An IGlobal as beginGlobal leaves it, plus the test's call settings and one caller's state beside it.

    The two gates are the control's (IGlobal state): execute on and destructive loads off unless a test says otherwise.
    """
    g = iglobal_mod.IGlobal()
    g.client = SimpleNamespace()
    g.database_id = ''
    g.attached = False
    g.ttl = '24h'
    g.area = 'area-1'
    g.allow_execute = True
    g.allow_destructive_load = False
    # Test input carried beside the global, NOT global state: the settings the
    # next call carries and the state store the server keeps for the caller
    g.call = dict(_CALL_DEFAULTS)
    g.node_state = _FakeState()
    for k, v in overrides.items():
        if k in _CALL_DEFAULTS:
            g.call[k] = v
        else:
            setattr(g, k, v)
    return g


def _database_key(g):
    """The caller's state key that holds ``g``'s scratch database."""
    return f'db_hotdata.database.{g.area}'


def _save_database(g, record):
    """Make ``record`` the caller's saved scratch database, as an earlier request leaves it.

    Stored directly, not through ``put``, so a store that counts its writes
    counts only the ones the call under test makes.
    """
    g.node_state.values[_database_key(g)] = json.dumps(record)


def _instance(glb, state=None):
    """One request's instance on ``glb``, with the caller's state (``glb.node_state`` unless another is given)."""
    inst = iinstance_mod.IInstance()
    inst.IGlobal = glb
    inst._settings = glb.call
    inst._state = glb.node_state if state is None else state
    # The call's client view; the fakes stand in for the whole client
    inst._client = lambda: glb.client
    inst.beginInstance()
    return inst


# ---------------------------------------------------------------------------
# Client: request building
# ---------------------------------------------------------------------------


def test_request_goes_to_the_connections_path_with_no_key_or_workspace_and_its_timeout():
    """The key and the workspace ride on the API client (see beginGlobal's test): a call adds neither."""
    c, rec = _client([_Resp(200, {'ok': True})])
    c.get_query_run('run-1')
    call = rec.calls[0]
    assert (call['method'], call['url'], call['via']) == ('GET', '/v1/query-runs/run-1', 'api')
    assert not {'authorization', 'x-workspace-id'} & {name.lower() for name in call['headers']}
    assert call['headers'] == {'Accept': 'application/json'}
    assert call['timeout'] == client_mod.DEFAULT_TIMEOUT_S


def test_a_view_with_its_own_budget_shares_the_controls_clients():
    c, _ = _client([])
    view = c.with_retry_budget(7.0)
    assert (view.http, view.uploads, view.timeout, view.retry_budget_s) == (c.http, c.uploads, c.timeout, 7.0)
    assert c.retry_budget_s == 30.0


# ---------------------------------------------------------------------------
# Client: retry policy
# ---------------------------------------------------------------------------


def test_429_is_retried_and_retry_after_is_honored(monkeypatch):
    slept = []
    monkeypatch.setattr(client_mod.time, 'sleep', lambda d: slept.append(d))
    c, rec = _client([_Resp(429, headers={'Retry-After': '7'}), _Resp(200, {'id': 'db-1'})])
    assert c.create_database('n', '24h') == {'id': 'db-1'}
    assert len(rec.calls) == 2
    assert slept == [7.0]


def test_retry_after_is_capped():
    assert client_mod._parse_retry_after({'Retry-After': '99999'}) == client_mod.MAX_RETRY_AFTER_S
    assert client_mod._parse_retry_after({}) is None
    assert client_mod._parse_retry_after({'Retry-After': 'Wed, 21 Oct 2026 07:28:00 GMT'}) is None


def test_429_budget_exhaustion_raises_overloaded(monkeypatch):
    monkeypatch.setattr(client_mod.time, 'sleep', lambda *_a: None)
    c, _ = _client([_Resp(429, headers={'Retry-After': '600'})])
    with pytest.raises(client_mod.HotdataOverloadedError):
        c.create_database('n', '24h')


def test_post_read_timeout_is_not_replayed():
    c, rec = _client([httpx.ReadTimeout('read timed out'), _Resp(200, {'id': 'db-1'})])
    with pytest.raises(client_mod.HotdataError):
        c.create_database('n', '24h')
    assert len(rec.calls) == 1, 'a POST that may have reached the server must not be replayed'


def test_get_read_timeout_is_retried():
    c, rec = _client([httpx.ReadTimeout('read timed out'), _Resp(200, {'status': 'succeeded'})])
    assert c.get_query_run('run-1') == {'status': 'succeeded'}
    assert len(rec.calls) == 2


@pytest.mark.parametrize(
    'failure', [httpx.ReadError('reset'), httpx.WriteTimeout('slow'), httpx.RemoteProtocolError('cut')]
)
def test_a_post_that_may_have_been_sent_is_not_replayed(failure):
    """A transport failure after bytes went out may have reached Hotdata: a POST is raised, never replayed."""
    c, rec = _client([failure, _Resp(200, {'id': 'db-1'})])
    with pytest.raises(client_mod.HotdataError, match=type(failure).__name__):
        c.create_database('n', '24h')
    assert len(rec.calls) == 1


def _locked(message='another operation is already running for conn:x:main:t; retry shortly'):
    return _Resp(409, {'error': {'message': message, 'code': 'RESOURCE_LOCKED'}})


def test_resource_locked_is_retried_on_post():
    """Hotdata serializes writes per table: concurrent publishers into one shared
    table get 409 RESOURCE_LOCKED. Measured live, 7 of 8 concurrent appends were
    rejected. The request is refused before doing anything, so replaying a POST
    here cannot double-load.
    """
    c, rec = _client([_locked(), _locked(), _Resp(200, {'load_id': 'ld-1'})])
    assert c.load_table(database_id='db-1', schema='main', table='t', upload_id='up-1') == {'load_id': 'ld-1'}
    assert len(rec.calls) == 3


def test_resource_locked_honors_retry_after(monkeypatch):
    slept = []
    monkeypatch.setattr(client_mod.time, 'sleep', lambda d: slept.append(d))
    locked = _locked()
    locked.headers = {'Retry-After': '2'}
    c, _ = _client([locked, _Resp(200, {})])
    c.load_table(database_id='db-1', schema='main', table='t', upload_id='up-1')
    assert slept == [2.0]


def test_plain_conflict_is_not_retried():
    """409 also means 'table already exists' and 'upload already consumed'. Those
    describe work that DID happen - replaying them is wrong, and _ensure_table
    depends on seeing the status.
    """
    c, rec = _client([_Resp(409, {'error': {'message': 'table exists', 'code': 'CONFLICT'}}), _Resp(200, {})])
    with pytest.raises(client_mod.HotdataError) as excinfo:
        c.create_table(database_id='db-1', schema='main', name='t')
    assert excinfo.value.status_code == 409
    assert len(rec.calls) == 1


def test_resource_locked_budget_exhaustion_names_the_writer_contention(monkeypatch):
    """Exhaustion must come from actually looping, not from one oversized
    Retry-After aborting on the first attempt. Backoff is capped at
    MAX_BACKOFF_S, so a short budget is spent over several real retries.
    """
    slept = []
    monkeypatch.setattr(client_mod.time, 'sleep', lambda d: slept.append(d))
    c, rec = _client([_locked() for _ in range(50)])
    c.retry_budget_s = 4.0
    err = None
    try:
        c.load_table(database_id='db-1', schema='main', table='t', upload_id='up-1')
    except client_mod.HotdataError as e:
        err = e
    assert err is not None and 'locked by another writer' in str(err)
    assert err.status_code == 409 and err.error_code == 'RESOURCE_LOCKED', (
        'callers branch on the code to tell contention from "already exists"'
    )
    assert len(rec.calls) > 1, f'must actually retry before giving up, made {len(rec.calls)} call(s)'
    assert slept, 'must back off between attempts'


def test_database_creation_is_never_replayed_on_a_lock():
    """The one request whose replay is not provably harmless: it mints a billable
    resource and returns the only copy of its id, so a replay after the server
    did create one would orphan it until its TTL fired.
    """
    c, rec = _client([_locked(), _Resp(200, {'id': 'db-1'})])
    with pytest.raises(client_mod.HotdataError):
        c.create_database('n', '24h')
    assert len(rec.calls) == 1


def test_lock_retry_still_applies_to_table_writes():
    c, rec = _client([_locked(), _Resp(200, {})])
    c.create_table(database_id='db-1', schema='main', name='t')
    assert len(rec.calls) == 2


def test_error_code_reads_both_body_shapes():
    assert client_mod._error_code(_Resp(409, {'error': {'code': 'RESOURCE_LOCKED'}})) == 'RESOURCE_LOCKED'
    assert client_mod._error_code(_Resp(409, {'code': 'CONFLICT'})) == 'CONFLICT'
    assert client_mod._error_code(_Resp(409, {})) == ''
    assert client_mod._error_code(_Resp(409, 'not json')) == ''


@pytest.mark.parametrize(
    'failure', [httpx.ConnectTimeout('never left'), httpx.ConnectError('refused'), httpx.PoolTimeout('no slot')]
)
def test_pre_response_connection_error_is_retried_on_post(failure):
    """A request that never left was never sent: any method is replayed."""
    c, rec = _client([failure, _Resp(200, {'id': 'db-1'})])
    assert c.create_database('n', '24h') == {'id': 'db-1'}
    assert len(rec.calls) == 2


def test_an_unreachable_hotdata_is_named_by_kind_never_by_address():
    c, _ = _client([httpx.ConnectError('[Errno 111] Connection refused to api.hotdata.dev:443')])
    # No budget: the first failure is the last
    c.retry_budget_s = 0.0
    with pytest.raises(client_mod.HotdataError) as raised:
        c.create_database('n', '24h')
    assert str(raised.value) == 'hotdata: POST /v1/databases: Hotdata could not be reached (ConnectError)'


def test_hotdatas_own_502_keeps_todays_behaviour():
    """Hotdata answered, so its 502 is replayed for GET and DELETE only, whatever its body says."""
    own = _Resp(502, {'error': 'upstream_unreachable'}, text='bad gateway')
    c, rec = _client([own, _Resp(200, {'id': 'db-1'})])
    with pytest.raises(client_mod.HotdataError, match='HTTP 502: bad gateway'):
        c.create_database('n', '24h')
    assert len(rec.calls) == 1

    c, rec = _client([own, _Resp(200, {'status': 'succeeded'})])
    assert c.get_query_run('run-1') == {'status': 'succeeded'}
    assert len(rec.calls) == 2


@pytest.mark.parametrize('status', [301, 302, 307])
def test_a_redirect_is_an_error_never_an_empty_answer(status):
    c, rec = _client([_Resp(status, headers={'location': 'https://elsewhere.example/x'})])
    with pytest.raises(client_mod.HotdataError, match=f'redirect \\(HTTP {status}\\)') as raised:
        c.get_query_run('run-1')
    assert raised.value.status_code == status and len(rec.calls) == 1


def test_post_5xx_is_not_retried():
    c, rec = _client([_Resp(503, text='upstream down'), _Resp(200, {})])
    with pytest.raises(client_mod.HotdataError):
        c.create_database('n', '24h')
    assert len(rec.calls) == 1


def test_get_5xx_is_retried():
    c, rec = _client([_Resp(503, text='blip'), _Resp(200, {'status': 'succeeded'})])
    assert c.get_query_run('run-1') == {'status': 'succeeded'}
    assert len(rec.calls) == 2


def test_4xx_raises_runtime_error_with_body_snippet():
    c, _ = _client([_Resp(400, text='bad sql')])
    with pytest.raises(client_mod.HotdataError, match='bad sql'):
        c.get_query_run('run-1')


def test_an_api_error_body_reaches_the_error_sanitized():
    """The body can echo what the request carried: its key and URLs leave, and it is one line."""
    body = (
        'invalid request\n'
        'Authorization: Bearer hd-live-0123456789abcdefghijklmnop\n'
        'see https://api.hotdata.dev/v1/databases/db-1?token=abc'
    )
    c, _ = _client([_Resp(400, text=body)])
    with pytest.raises(client_mod.HotdataError) as raised:
        c.get_query_run('run-1')

    message = str(raised.value)
    assert message.startswith('hotdata: GET /v1/query-runs/run-1 failed with HTTP 400: invalid request')
    assert 'hd-live-0123456789' not in message and 'api.hotdata.dev' not in message
    assert '\n' not in message


def test_a_storage_error_body_reaches_the_error_sanitized():
    """A storage host's error echoes the signing request: its access key id and signature leave."""
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>SignatureDoesNotMatch</Code>'
        '<AWSAccessKeyId>AKIAIOSFODNN7EXAMPLE</AWSAccessKeyId>'
        '<SignatureProvided>9f2b6c1d4e8a7b3c5d0e1f2a3b4c5d6e7f8091a2b3c4d5e6f708192a3b4c5d6e</SignatureProvided>'
        '</Error>'
    )
    c, _ = _client([_slot(), _Resp(403, text=body)])
    with pytest.raises(client_mod.HotdataError) as raised:
        c.upload_bytes(b'{"a":1}\n', 't.ndjson')

    message = str(raised.value)
    assert message.startswith('hotdata: upload PUT to bucket.storage.example failed with HTTP 403: ')
    assert 'SignatureDoesNotMatch' in message
    assert 'AKIAIOSFODNN7EXAMPLE' not in message and '9f2b6c1d4e8a7b3c' not in message
    assert '\n' not in message


# ---------------------------------------------------------------------------
# Client: TTL is mandatory
# ---------------------------------------------------------------------------


def test_create_database_always_sends_expires_at():
    c, rec = _client([_Resp(200, {'id': 'db-1'})])
    c.create_database('run-db', '24h')
    assert rec.calls[0]['json']['expires_at'] == '24h'


def test_create_database_refuses_empty_ttl():
    c, rec = _client([_Resp(200, {'id': 'db-1'})])
    with pytest.raises(ValueError):
        c.create_database('run-db', '')
    assert rec.calls == []


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


def test_concurrent_first_calls_of_one_request_create_exactly_one():
    """The tool_daytona failure: unguarded check-then-act billed two databases.

    The first create is held until every call has come to find or create the
    database, so the calls race for it while the first is still creating.
    """
    # Step 1: eight calls of one request, the request's database lock counting the calls that reach it
    created = []
    workers = 8
    g = _global()
    inst = _instance(g)
    inst._database_lock = gate = _ArrivalLock()

    def _held_create(name, expires_at, schemas=None):
        """Create a database; the first create waits until every other call has come to the database lock."""
        # Step 1: record the create, then hold the first one; one that never sees the others raises, failing its call
        created.append(name)
        if len(created) == 1 and not gate.wait_for_arrivals(workers, timeout=5):
            raise AssertionError('the other calls never reached the database lock during the first create')
        return {'id': f'db-{len(created)}'}

    # Step 2: the race is forced: the other seven calls reach the lock while the first is still creating
    g.client = SimpleNamespace(create_database=_held_create)
    results, errors = [], []

    def call():
        """One tool call's lookup of the request's database, keeping what it returned or what it raised."""
        try:
            results.append(inst._database())
        except Exception as e:  # noqa: BLE001 - every failure is asserted below
            errors.append(e)

    # Step 3: the eight calls at once
    threads = [threading.Thread(target=call) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    # Step 4: every call finished and returned, all with the one database
    assert not any(t.is_alive() for t in threads)
    assert errors == [] and len(results) == workers
    assert len(created) == 1, f'expected exactly one database, got {len(created)}'
    assert all(r is results[0] for r in results)


def test_an_attached_database_is_the_configurations_and_creates_nothing():
    created = []
    g = _global(database_id='db-shared', attached=True)
    g.client = SimpleNamespace(create_database=lambda **kw: created.append(kw))

    assert _instance(g)._database() == {'id': 'db-shared', 'default_schema': 'main', 'attached': True}
    assert created == [] and g.node_state.values == {}


def test_a_scratch_database_is_created_with_the_configured_ttl_and_saved_for_the_caller():
    created = []
    g = _global(ttl='1h')
    g.client = SimpleNamespace(
        create_database=lambda **kw: created.append(kw) or {'id': 'db-created', 'default_connection_id': 'conn-1'}
    )

    assert _instance(g)._database() == {'id': 'db-created', 'default_connection_id': 'conn-1'}
    assert [kw['expires_at'] for kw in created] == ['1h']
    assert g.node_state.get(_database_key(g)) == {'id': 'db-created', 'default_connection_id': 'conn-1'}
    # Kept ten minutes short of the database's own expiry, so no request starts on a dying database
    assert g.node_state.ttls[_database_key(g)] == 3600 - 600


def test_two_callers_on_one_global_get_two_databases_and_never_each_others():
    """Two callers of one IGlobal each get a scratch database of their own, kept in their own state."""
    # Step 1: one IGlobal, two callers, each with the state the server keeps for them
    created = iter([{'id': 'db-alice'}, {'id': 'db-bob'}])
    queried = []
    g = _global()
    g.client = SimpleNamespace(
        create_database=lambda **_kw: next(created),
        query=lambda **kw: queried.append(kw['database_id']) or {'rows': [], 'columns': []},
    )
    alice_state, bob_state = _FakeState(), _FakeState()

    # Step 2: each runs a query; each query goes to that caller's database
    _instance(g, alice_state)._run_sql('SELECT 1', 10)
    _instance(g, bob_state)._run_sql('SELECT 1', 10)
    assert queried == ['db-alice', 'db-bob']
    assert alice_state.get(_database_key(g))['id'] == 'db-alice'
    assert bob_state.get(_database_key(g))['id'] == 'db-bob'


def test_a_second_request_reuses_the_saved_database_and_creates_nothing():
    """A caller's next request finds its database by the record in state and creates nothing."""
    created, queried = [], []
    g = _global()
    g.client = SimpleNamespace(
        create_database=lambda **_kw: created.append(1) or {'id': 'db-1'},
        query=lambda **kw: queried.append(kw['database_id']) or {'rows': [], 'columns': []},
    )
    _instance(g)._run_sql('SELECT 1', 10)
    _instance(g)._run_sql('SELECT 2', 10)
    assert created == [1] and queried == ['db-1', 'db-1']


def test_an_expired_database_is_recreated_and_the_new_one_saved():
    """Once the saved record has expired with its database, the next request creates and saves a new one."""
    created = iter([{'id': 'db-1'}, {'id': 'db-2'}])
    g = _global()
    g.client = SimpleNamespace(create_database=lambda **_kw: next(created))
    assert _instance(g)._database()['id'] == 'db-1'

    # The record's TTL ran out: the state no longer holds it
    g.node_state.delete(_database_key(g))
    assert _instance(g)._database()['id'] == 'db-2'
    assert g.node_state.get(_database_key(g)) == {'id': 'db-2'}


def test_two_first_requests_of_one_caller_keep_one_database():
    """A caller whose two first requests each create a database ends with one: the first saved wins."""
    deleted = []
    g = _global()

    def created_while_another_request_saved_first(**_kw):
        """Another request of the caller saves its database while this one is being created."""
        _save_database(g, {'id': 'db-other'})
        return {'id': 'db-mine'}

    g.client = SimpleNamespace(
        create_database=created_while_another_request_saved_first,
        delete_database=lambda database_id: deleted.append(database_id),
    )
    assert _instance(g)._database() == {'id': 'db-other'}
    assert deleted == ['db-mine'] and g.node_state.get(_database_key(g)) == {'id': 'db-other'}


# ---------------------------------------------------------------------------
# A saved scratch database Hotdata says is gone (another connection's, or past its own end)
# ---------------------------------------------------------------------------


def _gone(message='Database not found'):
    """Hotdata's 404 for a database the request named that does not exist."""
    return client_mod.HotdataError(
        f'hotdata: POST /v1/query failed with HTTP 404: {message}',
        status_code=404,
        error_code='NOT_FOUND',
        error_message=message,
    )


def _querying(missing, queried):
    """A query that answers ``_gone`` for every database id in ``missing``, and no rows otherwise."""

    def query(**kw):
        queried.append(kw['database_id'])
        if kw['database_id'] in missing:
            raise _gone()
        return {'rows': [], 'columns': []}

    return query


def test_a_saved_database_hotdata_says_is_gone_is_replaced_and_the_request_succeeds():
    """The caller's connection moved to another workspace: the saved id is not there, so a new one is made."""
    created, queried = [], []
    g = _global()
    _save_database(g, {'id': 'db-old'})
    g.client = SimpleNamespace(
        create_database=lambda **_kw: created.append(1) or {'id': 'db-new'},
        query=_querying({'db-old'}, queried),
    )
    assert _instance(g)._run_sql('SELECT 1', 10)['rows'] == []
    assert created == [1] and queried == ['db-old', 'db-new']
    assert g.node_state.get(_database_key(g)) == {'id': 'db-new'}
    # The caller's next request finds the new one and creates nothing
    _instance(g)._run_sql('SELECT 2', 10)
    assert created == [1] and queried[-1] == 'db-new'


def test_a_second_failure_after_the_replacement_is_raised_as_it_is():
    created, queried = [], []
    g = _global()
    _save_database(g, {'id': 'db-old'})
    g.client = SimpleNamespace(
        create_database=lambda **_kw: created.append(1) or {'id': 'db-new'},
        query=_querying({'db-old', 'db-new'}, queried),
    )
    with pytest.raises(client_mod.HotdataError, match='HTTP 404'):
        _instance(g)._run_sql('SELECT 1', 10)
    assert created == [1] and queried == ['db-old', 'db-new']


def test_an_attached_databases_not_found_is_never_replaced():
    created, queried = [], []
    g = _global(database_id='db-shared', attached=True)
    g.client = SimpleNamespace(
        create_database=lambda **_kw: created.append(1) or {'id': 'db-new'},
        query=_querying({'db-shared'}, queried),
    )
    with pytest.raises(client_mod.HotdataError, match='HTTP 404'):
        _instance(g)._run_sql('SELECT 1', 10)
    assert created == [] and queried == ['db-shared']
    assert g.node_state.values == {}


@pytest.mark.parametrize('message', ['Query run not found', 'Result not found', 'workspace_not_found', ''])
def test_a_404_that_names_no_database_replaces_nothing(message):
    """A missing run, result or workspace (or a 404 with no message) is not the database's absence."""
    created = []
    g = _global()
    _save_database(g, {'id': 'db-old'})

    def query(**_kw):
        raise client_mod.HotdataError('hotdata: failed with HTTP 404', status_code=404, error_message=message)

    g.client = SimpleNamespace(create_database=lambda **_kw: created.append(1) or {'id': 'db-new'}, query=query)
    with pytest.raises(client_mod.HotdataError):
        _instance(g)._run_sql('SELECT 1', 10)
    assert created == [] and g.node_state.get(_database_key(g)) == {'id': 'db-old'}


def test_a_concurrent_replacement_is_claimed_once():
    """Two requests of one caller both hit the gone database: the second finds the first's new one."""
    created, queried = [], []
    g = _global()
    _save_database(g, {'id': 'db-old'})
    g.client = SimpleNamespace(
        create_database=lambda **_kw: created.append(1) or {'id': f'db-new-{len(created)}'},
        query=_querying({'db-old'}, queried),
    )
    late = _instance(g)
    # The late request resolved the old database before the other replaced it
    assert late._database() == {'id': 'db-old'}
    _instance(g)._run_sql('SELECT 1', 10)
    assert g.node_state.get(_database_key(g)) == {'id': 'db-new-1'}

    late._run_sql('SELECT 2', 10)
    # The record named another database by then: it was kept, found, and nothing else was created
    assert created == [1] and g.node_state.get(_database_key(g)) == {'id': 'db-new-1'}
    assert queried == ['db-old', 'db-new-1', 'db-old', 'db-new-1']


def test_a_load_into_a_gone_database_declares_its_table_in_a_new_one():
    created, declared = [], []
    g = _global()
    _save_database(g, {'id': 'db-old', 'default_schema': 'main'})

    def create_table(**kw):
        declared.append(kw['database_id'])
        if kw['database_id'] == 'db-old':
            raise _gone('Database or schema not found')
        return {}

    g.client = SimpleNamespace(
        create_database=lambda **_kw: created.append(1) or {'id': 'db-new', 'default_schema': 'main'},
        create_table=create_table,
    )
    out = _instance(g).load_data({'table': 'orders', 'rows': []})
    assert out == {'table': 'orders', 'row_count': 0, 'schema': 'main'}
    assert created == [1] and declared == ['db-old', 'db-new']


def test_a_load_into_a_schema_the_caller_named_never_replaces_the_database():
    """A 'Database or schema not found' for a schema the caller chose is the schema's absence, not the database's."""
    created = []
    g = _global()
    _save_database(g, {'id': 'db-old', 'default_schema': 'main'})

    def create_table(**_kw):
        raise _gone('Database or schema not found')

    g.client = SimpleNamespace(
        create_database=lambda **_kw: created.append(1) or {'id': 'db-new'}, create_table=create_table
    )
    with pytest.raises(client_mod.HotdataError):
        _instance(g).load_data({'table': 'orders', 'rows': [], 'schema': 'staging'})
    assert created == [] and g.node_state.get(_database_key(g)) == {'id': 'db-old', 'default_schema': 'main'}


def test_the_clients_404_carries_hotdatas_message():
    c, _ = _client([_Resp(404, {'error': {'code': 'NOT_FOUND', 'message': 'Database not found'}})])
    with pytest.raises(client_mod.HotdataError) as raised:
        c.query('SELECT 1', 'db-1')
    assert (raised.value.status_code, raised.value.error_message) == (404, 'Database not found')


class _RefusingState(_FakeState):
    """A caller's state whose save of the database record fails, after storing it or before."""

    def __init__(self, *, stores: bool):
        """Fail every put; ``stores`` says whether the value lands first (an answer lost after the write)."""
        super().__init__()
        self.stores = stores

    def put(self, key, value, ttl=None):
        """Store the value only when the failure comes after the write, then fail."""
        if self.stores:
            super().put(key, value, ttl)
        raise RuntimeError('state.put: the server did not answer')


@pytest.mark.parametrize('stores', [False, True])
def test_a_database_whose_save_failed_is_deleted_unless_the_save_landed(stores):
    """A created database the caller's state never names is deleted; one the failed save stored after all stays."""
    # Step 1: a first request whose save of the new database raises
    deleted = []
    g = _global()
    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-new'}, delete_database=lambda database_id: deleted.append(database_id)
    )
    state = _RefusingState(stores=stores)

    # Step 2: the request fails with the save's error, and nothing of it stays on the instance
    inst = _instance(g, state)
    with pytest.raises(RuntimeError, match='did not answer'):
        inst._database()
    assert inst._database_record is None

    # Step 3: a database no record names is deleted and no record is left; one the save stored is the
    # caller's, stays, and its record stays saved, so the caller's next request finds it again
    assert deleted == ([] if stores else ['db-new'])
    assert state.get(_database_key(g)) == ({'id': 'db-new'} if stores else None)


def test_nothing_of_a_caller_is_left_on_the_global():
    """After two callers' calls, the IGlobal holds only what its configuration determines."""
    created = iter([{'id': 'db-a'}, {'id': 'db-b'}])
    g = _global()
    g.client = SimpleNamespace(
        create_database=lambda **_kw: next(created), query=lambda **_kw: {'rows': [], 'columns': []}
    )
    before = dict(vars(g))
    for state in (_FakeState(), _FakeState()):
        _instance(g, state)._run_sql('SELECT 1', 10)
    assert vars(g) == before
    assert not any(isinstance(value, dict) and value.get('id', '').startswith('db-') for value in vars(g).values())


def test_end_global_deletes_no_callers_database_and_drops_the_client():
    """A caller's scratch database outlives the IGlobal: its own TTL deletes it."""
    deleted = []
    g = _global()
    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-1'}, delete_database=lambda i: deleted.append(i)
    )
    _instance(g)._database()
    g.endGlobal()
    assert deleted == [] and g.client is None
    assert g.node_state.get(_database_key(g)) == {'id': 'db-1'}


#: The key of the begun IGlobals' connection, as the stand-in server serves it
_KEY = 'hd-test-connection-key'  # gitleaks:allow

#: The workspace of the begun IGlobals' connection
_WORKSPACE = 'ws-test-1'

#: Another workspace: another connection
_OTHER_WORKSPACE = 'ws-test-2'


def _server(connection=_WORKSPACE, **fields):
    """``self.server`` for a node with a Hotdata connection (by its workspace): the test stand-in."""
    return StandInServer({'hotdata': {'apikey': _KEY, 'workspace': connection, **fields}})


def _begun(connection=_WORKSPACE, server=None, **cfg):
    """An IGlobal after beginGlobal over ``cfg``, on a Hotdata connection (by its workspace) the stand-in serves."""
    g = type('_Global', (iglobal_mod.IGlobal,), {'config': None, 'server': None})()
    g.config = SimpleNamespace(**{'database_id': '', 'ttl': '24h', **cfg})
    g.server = server or _server(connection)
    g.beginGlobal()
    return g


def test_begin_global_fetches_the_connection_once_and_builds_the_api_client_from_its_key():
    g = _begun()
    try:
        assert g.server.fetches == ['hotdata'], 'one fetch, in beginGlobal'
        api = g.client.http
        # Hotdata's API, with the connection's key and workspace on every request
        assert str(api.base_url) == 'https://api.hotdata.dev'
        assert api.headers['authorization'] == f'Bearer {_KEY}'
        assert api.headers['x-workspace-id'] == _WORKSPACE
        # The uploads go to the presigned storage URL on a client of their own, with no key
        uploads = g.client.uploads
        assert isinstance(uploads, httpx.Client) and uploads is not api
        assert 'authorization' not in uploads.headers and 'x-workspace-id' not in uploads.headers
    finally:
        g.endGlobal()


def test_begin_global_aims_the_api_client_at_the_connections_custom_endpoint():
    g = _begun(server=_server(customEndpoint='https://staging.hotdata.example/'))
    try:
        assert str(g.client.http.base_url) == 'https://staging.hotdata.example'
    finally:
        g.endGlobal()


def _private_ca() -> str:
    """A self-signed CA certificate, PEM, that no usual trusted root list holds."""
    import datetime

    x509 = pytest.importorskip('cryptography.x509')
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Hotdata test private CA')])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return certificate.public_bytes(serialization.Encoding.PEM).decode('ascii')


def test_a_connections_ca_pins_the_api_client_and_leaves_the_uploads_client_on_the_usual_roots(monkeypatch):
    # The API client trusts the connection's CA and the server's outbound CA only; the uploads client, which
    # reaches the storage URL an upload names, the usual roots and the server's CA
    operator_ca(monkeypatch, 'Hotdata test operator CA')

    g = _begun(server=_server(customEndpoint='https://hd.internal.example/', caCertificate=_private_ca()))
    try:
        api = g.client.http._transport._pool._ssl_context
        uploads = g.client.uploads._transport._pool._ssl_context
        assert common_names(api) == ['Hotdata test operator CA', 'Hotdata test private CA']
        assert common_names(uploads) == [*certifi_names(), 'Hotdata test operator CA']
    finally:
        g.endGlobal()


def test_no_ca_keeps_the_clients_default_trust(monkeypatch):
    # With no CA on the connection and none on the server, no context is needed: both clients keep httpx's default
    no_operator_ca(monkeypatch)
    built = built_contexts(monkeypatch)
    g = _begun()
    try:
        assert built == []
    finally:
        g.endGlobal()


def test_both_clients_go_through_the_servers_outbound_proxy_trusting_its_ca(monkeypatch):
    """With the server's outbound setting, the API client and the uploads client send through its proxy and trust its CA."""
    from ._real_utils import real_utils

    outbound = real_utils('outbound')
    monkeypatch.setitem(sys.modules, 'ai.common.utils.outbound', outbound)
    ca = _operator_private_ca('Hotdata test operator CA')
    monkeypatch.setattr(outbound, '_current', outbound.Outbound(proxy='http://proxy.corp.example:3128', ca_pem=ca))

    # The keywords each client is built with (the node's two, which both keep no cookies)
    built = []
    real = httpx.Client

    def recording(**kwargs):
        if 'cookies' in kwargs:
            built.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(httpx, 'Client', recording)
    g = _begun()
    try:
        assert len(built) == 2, 'the API client and the uploads client'
        for kwargs in built:
            assert kwargs['trust_env'] is False and kwargs['proxy'] == 'http://proxy.corp.example:3128'
            assert 'Hotdata test operator CA' in common_names(kwargs['verify'])
    finally:
        g.endGlobal()


def test_a_refused_fetch_fails_the_start_with_its_code():
    server = _server()
    server.refuse('hotdata', 'not_chosen', 'No connection is chosen for this node')
    with pytest.raises(CredentialRefused) as refused:
        _begun(server=server)
    assert refused.value.code == 'not_chosen'


def test_the_node_imports_nothing_of_the_egress_proxy():
    for name in ('IGlobal.py', 'IInstance.py', 'hotdata_client.py'):
        assert 'ai.credentials' not in (_NODE_DIR / name).read_text(encoding='utf-8'), name


def test_end_global_closes_both_clients():
    g = _begun()
    api, uploads = g.client.http, g.client.uploads
    g.endGlobal()
    assert g.client is None and api.is_closed and uploads.is_closed


def test_different_lifetimes_keep_different_databases():
    """A caller's database is named by its connection's key and workspace and the lifetime, so different lifetimes never share one."""
    day, again, hour, attached = _begun(), _begun(), _begun(ttl='1h'), _begun(database_id='db-x')
    try:
        assert day.area == again.area and day.area != hour.area
        assert attached.attached is True and day.attached is False
    finally:
        for g in (day, again, hour, attached):
            g.endGlobal()


def _on_connection(connection, state, created, queried, database):
    """A begun IGlobal on ``connection`` sharing one caller's ``state``, whose Hotdata knows only ``database``.

    Its connection's own clients are closed; a fake creates ``database`` and
    answers a query on it, and answers any other id that it does not exist,
    as another workspace's Hotdata would.
    """
    g = _begun(connection)
    g.endGlobal()
    g.node_state, g.call = state, dict(_CALL_DEFAULTS)
    g.client = SimpleNamespace(
        create_database=lambda **_kw: created.append(database) or {'id': database},
        query=_querying({'db-a', 'db-b'} - {database}, queried),
        http=None,
        uploads=None,
    )
    return g


def test_two_connections_give_one_caller_two_databases_and_using_them_in_turn_replaces_neither():
    """Two connections (two workspaces) never share a scratch database."""
    state, created, queried = _FakeState(), [], []
    first = _on_connection(_WORKSPACE, state, created, queried, 'db-a')
    second = _on_connection(_OTHER_WORKSPACE, state, created, queried, 'db-b')
    assert first.area != second.area

    for g in (first, second, first, second):
        _instance(g)._run_sql('SELECT 1', 10)

    # Each made once and found again after the other ran; no not-found, so nothing replaced
    assert created == ['db-a', 'db-b'] and queried == ['db-a', 'db-b', 'db-a', 'db-b']
    assert state.get(_database_key(first)) == {'id': 'db-a'} and state.get(_database_key(second)) == {'id': 'db-b'}
    assert not any('no longer exists' in message for message in _WARNING_CALLS)


def test_a_rotated_key_names_a_new_database():
    """The key is part of the name, as it was before the proxy: a rotated key starts a new scratch database."""
    old = _begun()
    new = _begun(server=_server(apikey='hd-rotated-key'))  # gitleaks:allow
    try:
        assert old.area != new.area
    finally:
        old.endGlobal()
        new.endGlobal()


def test_the_node_holds_no_key_and_no_workspace():
    """Neither the IGlobal nor the REST client keeps a key, a workspace or an endpoint: the API client sends the connection's."""
    g = _begun()
    try:
        for owner in (g, g.client):
            assert not {'apikey', 'workspace_id', 'api_url', 'base_url'} & set(vars(owner))
    finally:
        g.endGlobal()


def test_the_node_passes_its_lints():
    """The node lint finds nothing: state keys carry the provider, and nothing is released in flush or close."""
    lint_script = Path(__file__).resolve().parents[2] / 'scripts' / 'lint-node-code.py'
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_hotdata', lint_script)
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    assert [str(finding) for finding in lint.lint_node(_NODE_DIR)] == []


def test_the_connections_key_never_reaches_the_logs():
    g = _begun()
    # The connection's own clients are not needed here: closed, and a fake creates the database
    g.endGlobal()
    g.client = SimpleNamespace(create_database=lambda **_kw: {'id': 'db-1'}, http=None, uploads=None)
    g.node_state, g.call = _FakeState(), dict(_CALL_DEFAULTS)
    _instance(g)._database()
    g.endGlobal()
    joined = ' '.join(_WARNING_CALLS + _DEBUG_CALLS)
    assert _KEY not in joined


# ---------------------------------------------------------------------------
# SQL guards
# ---------------------------------------------------------------------------


def test_single_trailing_semicolon_is_accepted():
    cleaned, count = iinstance_mod._split_statements('SELECT 1;')
    assert cleaned == 'SELECT 1'
    assert count == 1


def test_semicolon_inside_a_literal_is_not_a_statement_break():
    _, count = iinstance_mod._split_statements("SELECT 'a;b' AS x")
    assert count == 1


def test_comments_are_ignored_when_counting():
    _, count = iinstance_mod._split_statements('SELECT 1 -- trailing ; comment\n')
    assert count == 1


def test_execute_rejects_multi_statement():
    inst = _instance(_global())
    with pytest.raises(ValueError, match='one statement'):
        inst.execute({'sql': 'SELECT 1; SELECT 2'})


def test_execute_rejects_write_verbs():
    inst = _instance(_global())
    for sql in ('INSERT INTO t VALUES (1)', 'create table t (a int)', 'DROP TABLE t'):
        with pytest.raises(ValueError, match='read-only'):
            inst.execute({'sql': sql})


def test_execute_refuses_when_allow_execute_is_off():
    inst = _instance(_global(allow_execute=False))
    with pytest.raises(RuntimeError, match='disabled'):
        inst.execute({'sql': 'SELECT 1'})


def test_execute_requires_non_empty_sql():
    inst = _instance(_global())
    for bad in ({}, {'sql': ''}, {'sql': 42}):
        with pytest.raises(ValueError):
            inst.execute(bad)


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def test_execute_returns_inline_rows_and_applies_limit():
    g = _global()
    g.client = SimpleNamespace(
        query=lambda **_kw: {'rows': [{'a': 1}, {'a': 2}, {'a': 3}]},
        create_database=lambda **_kw: {'id': 'db-1'},
    )
    inst = _instance(g)
    out = inst.execute({'sql': 'SELECT a FROM t', 'limit': 2})
    assert out['row_count'] == 2
    assert out['rows'] == [{'a': 1}, {'a': 2}]
    assert 'execute' in _NORMALIZE_CALLS


def test_run_sql_surfaces_result_id_when_present():
    g = _loaded_global()
    g.client = SimpleNamespace(
        query=lambda **_kw: {'rows': [{'a': 1}], 'result_id': 'result-1'},
    )

    out = _instance(g)._run_sql('SELECT 1 AS a', 10)

    assert out['result_id'] == 'result-1'


def test_execute_limit_is_clamped_and_booleans_rejected():
    seen = {}

    def _query(**kw):
        seen.update(kw)
        return {'rows': [{'a': i} for i in range(25)]}

    g = _global(max_execute_rows=10)
    g.client = SimpleNamespace(query=_query, create_database=lambda **_kw: {'id': 'db-1'})
    inst = _instance(g)
    # execute does not rewrite the SQL - it slices the returned rows - so assert
    # the effective limit through row_count rather than the statement text.
    out = inst.execute({'sql': 'SELECT 1', 'limit': 9999})
    assert out['row_count'] == 10, f'9999 should clamp to max_execute_rows=10, got {out["row_count"]}'
    # JSON true must not be read as limit=1
    out = inst.execute({'sql': 'SELECT 1', 'limit': True})
    assert out['row_count'] == 10, f'a boolean limit must not be coerced to 1, got {out["row_count"]}'


def test_execute_follows_async_run_to_a_result():
    """A deferred query is polled to completion and its result read, both scoped to the database."""
    polls = [{'status': 'running'}, {'status': 'succeeded', 'result_id': 'res-1'}]
    scoped = []
    g = _global()
    g.client = SimpleNamespace(
        query=lambda **_kw: {'query_run_id': 'run-1'},
        get_query_run=lambda _i, database_id='': scoped.append(('run', database_id)) or polls.pop(0),
        get_result=lambda _i, database_id='', offset=0, limit=None: (
            scoped.append(('result', database_id)) or {'rows': [{'a': 1}]}
        ),
        create_database=lambda **_kw: {'id': 'db-1'},
    )
    inst = _instance(g)
    out = inst.execute({'sql': 'SELECT a FROM t'})
    assert out['rows'] == [{'a': 1}]
    # Both endpoints are database-scoped server-side; an unscoped call is a 400.
    assert scoped == [('run', 'db-1'), ('run', 'db-1'), ('result', 'db-1')]


def test_failed_query_run_raises_runtime_error():
    """A run that ends failed raises with the server's reason, read from ``error_message``."""
    g = _global()
    g.client = SimpleNamespace(
        query=lambda **_kw: {'query_run_id': 'run-1'},
        get_query_run=lambda _i, database_id='': {
            'status': 'failed',
            'error_message': 'query execution failed: syntax error at or near "SELCT"',
        },
        create_database=lambda **_kw: {'id': 'db-1'},
    )
    inst = _instance(g)
    with pytest.raises(RuntimeError, match='syntax error'):
        inst.execute({'sql': 'SELECT 1'})


def _llm_instance(glb, answers):
    """An instance whose bound LLM replays a queued list of SQL answers."""
    asked = []

    def _invoke(ask):
        asked.append(ask.question)
        reply = answers.pop(0) if answers else 'SELECT 1'
        if isinstance(reply, BaseException):
            raise reply
        return _llm_reply(reply)

    inst = _instance(glb)
    inst.instance = SimpleNamespace(invoke=_invoke, getControllerNodeIds=lambda _kind: ['llm_1'])
    inst.asked = asked
    return inst


# ---------------------------------------------------------------------------
# NL-to-SQL
# ---------------------------------------------------------------------------


def test_dialect_returns_the_full_briefing_not_a_bare_string():
    inst = _instance(_global())
    out = inst.dialect({})
    assert out['dialect'] == 'datafusion'
    briefing = out['briefing']
    # The distinctions an LLM gets wrong by default must all be present.
    for marker in ('DataFusion 54', 'PostgreSQL parser dialect', 'jsonb_', 'pg_catalog', 'bm25_search'):
        assert marker in briefing, f'dialect briefing is missing {marker!r}'
    assert len(briefing) > 1000
    # Verified against the live API 2026-08-12: SHOW TABLES works, so the briefing
    # must not tell the LLM it errors.
    assert 'SHOW TABLES / SHOW COLUMNS / SHOW FUNCTIONS are NOT available' not in briefing


def test_generated_prompt_carries_dialect_and_schema():
    g = _loaded_global()
    g.call['db_description'] = 'Sales data for EMEA'
    g.client = SimpleNamespace(
        information_schema=lambda **_kw: {
            'tables': [{'name': 'sales', 'columns': [{'name': 'units', 'type': 'Int64'}]}]
        },
    )
    inst = _llm_instance(g, ['SELECT 1'])
    inst.get_sql({'question': 'how many units?'})
    text = inst.asked[0].all_text()
    assert 'PostgreSQL parser dialect' in text
    assert 'sales' in text and 'units' in text
    assert 'Sales data for EMEA' in text
    assert 'how many units?' in inst.asked[0].questions


def test_get_sql_strips_markdown_fences():
    g = _loaded_global()
    g.client = SimpleNamespace(information_schema=lambda **_kw: {'tables': []})
    inst = _llm_instance(g, ['```sql\nSELECT 1\n```'])
    assert inst.get_sql({'question': 'anything'})['sql'] == 'SELECT 1'


def test_get_sql_requires_a_question():
    inst = _llm_instance(_loaded_global(), [])
    with pytest.raises(ValueError, match='question is required'):
        inst.get_sql({})


def test_get_data_retries_with_the_error_fed_back():
    """A rejected statement earns another attempt, and the model sees why the first one failed."""
    calls = {'n': 0}

    def _query(**_kw):
        calls['n'] += 1
        if calls['n'] == 1:
            # How the live API rejects a bad statement: HTTP 400 carrying a
            # query_run_id, which is what marks it as the statement failing
            # rather than the request being malformed.
            raise client_mod.HotdataError(
                "hotdata: POST /v1/query failed with HTTP 400: Invalid function 'to_number'.",
                status_code=400,
                query_run_id='qrun-1',
            )
        return {'rows': [{'a': 1}]}

    g = _loaded_global(max_attempts=3)
    g.client = SimpleNamespace(information_schema=lambda **_kw: {'tables': []}, query=_query)
    inst = _llm_instance(g, ['SELECT to_number(x) FROM t', 'SELECT x FROM t'])

    out = inst.get_data({'question': 'convert x'})
    assert out['rows'] == [{'a': 1}]
    assert out['attempts'] == 2
    # The second prompt must contain the first failure so the LLM can correct it.
    assert 'to_number' in inst.asked[1].all_text()


def test_get_data_gives_up_after_max_attempts():
    """Statement failures stop after max_attempts and report the last error."""
    g = _loaded_global(max_attempts=2)
    g.client = SimpleNamespace(
        information_schema=lambda **_kw: {'tables': []},
        query=lambda **_kw: (_ for _ in ()).throw(
            client_mod.HotdataError('hotdata: HTTP 400: boom', status_code=400, query_run_id='qrun-1')
        ),
    )
    inst = _llm_instance(g, ['SELECT 1', 'SELECT 2'])
    with pytest.raises(RuntimeError, match='after 2 attempts'):
        inst.get_data({'question': 'x'})


def test_get_data_rejects_a_multi_statement_generation():
    g = _loaded_global(max_attempts=2)
    g.client = SimpleNamespace(
        information_schema=lambda **_kw: {'tables': []},
        query=lambda **_kw: {'rows': [{'ok': 1}]},
    )
    inst = _llm_instance(g, ['SELECT 1; DROP TABLE t', 'SELECT 1'])
    out = inst.get_data({'question': 'x'})
    assert out['attempts'] == 2, 'the batched generation must be rejected and retried'


def test_schema_lookup_failure_does_not_sink_the_question():
    def _boom(**_kw):
        raise RuntimeError('information_schema unavailable')

    g = _loaded_global()
    g.client = SimpleNamespace(information_schema=_boom, query=lambda **_kw: {'rows': []})
    inst = _llm_instance(g, ['SELECT 1'])
    out = inst.get_data({'question': 'x'})
    assert out['row_count'] == 0
    assert any('could not read schema' in m for m in _WARNING_CALLS)


def test_missing_llm_answer_raises():
    g = _loaded_global()
    g.client = SimpleNamespace(information_schema=lambda **_kw: {'tables': []})
    inst = _instance(g)
    inst.instance = SimpleNamespace(invoke=lambda _ask: _llm_reply(''), getControllerNodeIds=lambda _kind: ['llm_1'])
    with pytest.raises(RuntimeError, match='did not return a query'):
        inst.get_sql({'question': 'x'})


def test_schema_formatting_handles_empty_and_flat_shapes():
    assert 'No tables' in schema_mod.format_schema_for_prompt([])
    text = schema_mod.format_schema_for_prompt(
        [{'table_name': 'orders', 'table_schema': 'main', 'columns': ['id Int64', 'total Float64']}]
    )
    assert 'main.orders' in text and 'total Float64' in text


def _loaded_global(**overrides):
    """A global whose caller's database already exists, with the fields loads/indexes need."""
    g = _global(**overrides)
    _save_database(
        g,
        {
            'id': 'db-1',
            'default_schema': 'main',
            'default_catalog': 'default',
            'default_connection_id': 'conn-1',
        },
    )
    return g


# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------


def test_upload_bytes_single_mode_puts_without_bearer_and_finalizes():
    slot = _Resp(
        201,
        {
            'upload_id': 'up-1',
            'finalize_token': 'tok-1',
            'mode': 'single',
            'url': 'https://storage.example/put',
            'headers': {'Content-Type': 'application/json'},
        },
    )
    c, rec = _client([slot, _Resp(200), _Resp(200, {'status': 'ready'})])
    assert c.upload_bytes(b'[{"a":1}]', 't.json') == 'up-1'

    put = rec.calls[1]
    assert put['method'] == 'PUT'
    assert put['url'] == 'https://storage.example/put'
    # On the upload client, never the API client, which sends the key
    assert put['via'] == 'uploads'
    assert 'Authorization' not in put['headers'], 'presigned PUT must not carry our bearer token'
    assert put['content'] == b'[{"a":1}]'

    finalize = rec.calls[2]
    assert (finalize['url'], finalize['via']) == ('/v1/uploads/up-1/finalize', 'api')
    assert finalize['headers']['X-Upload-Finalize-Token'] == 'tok-1'
    assert [call['via'] for call in rec.calls] == ['api', 'uploads', 'api']


def _slot(url='https://bucket.storage.example/obj?X-Amz-Signature=sig-secret'):
    """An upload slot answer: one presigned URL, whose query is its signature."""
    return _Resp(201, {'upload_id': 'up-1', 'finalize_token': 'tok-1', 'mode': 'single', 'url': url, 'headers': {}})


@pytest.mark.parametrize('failure', [httpx.ConnectTimeout('slow'), httpx.ReadError('reset')])
def test_an_upload_put_is_retried_after_a_transport_failure_and_names_only_its_host(failure):
    c, rec = _client([_slot(), failure, _Resp(200), _Resp(200, {'status': 'ready'})])
    assert c.upload_bytes(b'{"a":1}\n', 't.ndjson') == 'up-1'
    assert [call['via'] for call in rec.calls] == ['api', 'uploads', 'uploads', 'api']

    c, rec = _client([_slot(), failure])
    c.retry_budget_s = 0.0
    with pytest.raises(client_mod.HotdataError) as raised:
        c.upload_bytes(b'{"a":1}\n', 't.ndjson')
    assert str(raised.value) == f'hotdata: upload PUT to bucket.storage.example failed ({type(failure).__name__})'


def test_an_upload_answered_with_a_redirect_is_an_error_and_is_never_finalized():
    c, rec = _client([_slot(), _Resp(307, headers={'location': 'https://elsewhere.example/'}), _Resp(200)])
    with pytest.raises(client_mod.HotdataError, match=r'redirect \(HTTP 307\)'):
        c.upload_bytes(b'{"a":1}\n', 't.ndjson')
    assert len(rec.calls) == 2


def test_upload_slot_missing_token_raises():
    c, _ = _client([_Resp(201, {'upload_id': 'up-1'})])
    with pytest.raises(client_mod.HotdataError, match='finalize_token'):
        c.upload_bytes(b'x', 't.json')


def test_load_table_requires_exactly_one_source():
    c, _ = _client([])
    with pytest.raises(ValueError):
        c.load_table('db-1', 'main', 't', upload_id='u', result_id='r')
    with pytest.raises(ValueError):
        c.load_table('db-1', 'main', 't')


# ---------------------------------------------------------------------------
# load_data
# ---------------------------------------------------------------------------


def test_load_data_uploads_rows_as_json_and_loads():
    seen = {}

    def _upload(payload, filename, content_type='application/json'):
        seen['payload'] = payload
        seen['filename'] = filename
        return 'up-1'

    def _load(**kw):
        seen['load'] = kw
        return {'row_count': 2, 'status': 'succeeded'}

    g = _loaded_global()
    g.client = SimpleNamespace(create_table=lambda **kw: {}, upload_bytes=_upload, load_table=_load)
    inst = _instance(g)
    out = inst.load_data({'table': 'orders', 'rows': [{'a': 1}, {'a': 2}]})

    assert out['table'] == 'orders' and out['schema'] == 'main'
    assert seen['load']['data_format'] == 'json'
    assert seen['load']['upload_id'] == 'up-1'
    assert seen['load']['mode'] == 'append'
    assert b'"a": 1' in seen['payload'] or b'"a":1' in seen['payload']


def test_load_data_from_result_id_skips_upload():
    calls = {'uploaded': False}

    def _upload(*_a, **_k):
        calls['uploaded'] = True
        return 'up-x'

    def _load(**kw):
        calls['load'] = kw
        return {'row_count': 5}

    g = _loaded_global()
    g.client = SimpleNamespace(create_table=lambda **_kw: {}, upload_bytes=_upload, load_table=_load)
    inst = _instance(g)
    out = inst.load_data({'table': 'orders', 'result_id': 'res-9'})
    assert calls['uploaded'] is False, 'result_id must avoid the upload round trips entirely'
    assert calls['load']['result_id'] == 'res-9'
    assert out['row_count'] == 5


def test_load_data_validates_arguments():
    g = _loaded_global()
    g.client = SimpleNamespace(create_table=lambda **_kw: {}, load_table=lambda **_kw: {})
    inst = _instance(g)
    with pytest.raises(ValueError, match='table is required'):
        inst.load_data({'rows': [{'a': 1}]})
    with pytest.raises(ValueError, match='rows'):
        inst.load_data({'table': 't'})
    with pytest.raises(ValueError, match='not both'):
        inst.load_data({'table': 't', 'rows': [{'a': 1}], 'result_id': 'r'})
    with pytest.raises(ValueError, match='mode must be'):
        inst.load_data({'table': 't', 'rows': [{'a': 1}], 'mode': 'obliterate'})
    with pytest.raises(ValueError, match='requires key'):
        inst.load_data({'table': 't', 'rows': [{'a': 1}], 'mode': 'upsert'})


def test_load_data_with_no_rows_does_no_work():
    g = _loaded_global()
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda *_a, **_k: pytest.fail('must not upload an empty batch'),
        load_table=lambda **_kw: pytest.fail('must not load an empty batch'),
    )
    inst = _instance(g)
    assert inst.load_data({'table': 'orders', 'rows': []})['row_count'] == 0


def test_existing_table_409_is_treated_as_success():
    def _create(**_kw):
        raise client_mod.HotdataError('hotdata: POST ... failed with HTTP 409', status_code=409)

    g = _loaded_global()
    g.client = SimpleNamespace(
        create_table=_create,
        upload_bytes=lambda *_a, **_k: 'up-1',
        load_table=lambda **_kw: {'row_count': 1},
    )
    inst = _instance(g)
    assert inst.load_data({'table': 'orders', 'rows': [{'a': 1}]})['row_count'] == 1


# ---------------------------------------------------------------------------
# Async jobs
# ---------------------------------------------------------------------------


def test_load_follows_202_job_to_completion():
    jobs = [{'status': 'running'}, {'status': 'succeeded', 'row_count': 7}]
    g = _loaded_global()
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda *_a, **_k: 'up-1',
        load_table=lambda **_kw: {'id': 'job-1', 'status': 'pending'},
        get_job=lambda _i: jobs.pop(0),
    )
    inst = _instance(g)
    assert inst.load_data({'table': 'orders', 'rows': [{'a': 1}]})['row_count'] == 7


def test_failed_job_raises_with_server_message():
    g = _loaded_global()
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda *_a, **_k: 'up-1',
        load_table=lambda **_kw: {'id': 'job-1', 'status': 'pending'},
        get_job=lambda _i: {'status': 'failed', 'error_message': 'bad parquet'},
    )
    inst = _instance(g)
    with pytest.raises(RuntimeError, match='bad parquet'):
        inst.load_data({'table': 'orders', 'rows': [{'a': 1}]})


def test_partially_succeeded_job_warns_but_returns():
    g = _loaded_global()
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda *_a, **_k: 'up-1',
        load_table=lambda **_kw: {'id': 'job-1', 'status': 'pending'},
        get_job=lambda _i: {'status': 'partially_succeeded', 'row_count': 3},
    )
    inst = _instance(g)
    assert inst.load_data({'table': 'orders', 'rows': [{'a': 1}]})['row_count'] == 3
    assert any('partially' in m for m in _WARNING_CALLS)


# ---------------------------------------------------------------------------
# build_index
# ---------------------------------------------------------------------------


def test_build_index_uses_default_connection_and_derives_a_name():
    seen = {}
    g = _loaded_global()
    g.client = SimpleNamespace(create_index=lambda **kw: seen.update(kw) or {'status': 'ready'})
    inst = _instance(g)
    out = inst.build_index({'table': 'docs', 'column': 'body', 'index_type': 'bm25'})
    assert seen['connection_id'] == 'conn-1'
    assert seen['schema'] == 'main'
    assert seen['columns'] == ['body']
    assert out['index_name'] == 'docs_body_bm25'
    assert out['status'] == 'ready'


def test_build_index_validates_type_and_required_args():
    g = _loaded_global()
    g.client = SimpleNamespace(create_index=lambda **_kw: {})
    inst = _instance(g)
    with pytest.raises(ValueError, match='table and column'):
        inst.build_index({'table': 'docs'})
    with pytest.raises(ValueError, match='index_type must be'):
        inst.build_index({'table': 'docs', 'column': 'body', 'index_type': 'magic'})


def test_build_index_on_an_attached_database_names_the_owning_run():
    g = _loaded_global(database_id='db-shared', attached=True)
    g.client = SimpleNamespace(create_index=lambda **_kw: {})
    inst = _instance(g)
    with pytest.raises(ValueError, match='run that created the database'):
        inst.build_index({'table': 'docs', 'column': 'body'})


def test_build_index_on_an_owned_database_reports_the_real_symptom():
    """Only an attached run is EXPECTED to lack a connection id. A database we
    created that has none is an unexpected create response, and blaming
    attachment would send the caller looking in the wrong place.
    """
    g = _loaded_global(attached=False)
    _save_database(g, {'id': 'db-1', 'default_schema': 'main'})
    g.client = SimpleNamespace(create_index=lambda **_kw: {})
    inst = _instance(g)
    with pytest.raises(RuntimeError, match='no default_connection_id'):
        inst.build_index({'table': 'docs', 'column': 'body'})


def test_get_schema_uses_information_schema_not_show_tables():
    seen = {}

    def _info(**kw):
        seen.update(kw)
        return {'tables': [{'name': 'orders'}]}

    g = _loaded_global()
    g.client = SimpleNamespace(information_schema=_info)
    inst = _instance(g)
    out = inst.get_schema({'schema': 'public'})
    assert out['tables'] == [{'name': 'orders'}]
    # Scoped by connection_id: passing database_id is silently ignored server-side
    # and yields an empty table list.
    assert seen['connection_id'] == 'conn-1'
    assert 'database_id' not in seen
    assert seen['include_columns'] is True
    assert 'get_schema' in _NORMALIZE_CALLS


def test_get_schema_falls_back_to_sql_without_connection_id():
    seen = {}

    def _query(**kw):
        seen.update(kw)
        return {
            'rows': [
                {
                    'table_schema': 'main',
                    'table_name': 'orders',
                    'column_name': 'id',
                    'data_type': 'Int64',
                },
                {
                    'table_schema': 'main',
                    'table_name': 'orders',
                    'column_name': 'total',
                    'data_type': 'Float64',
                },
            ]
        }

    g = _global(database_id='db-shared', attached=True)
    g.client = SimpleNamespace(query=_query)

    out = _instance(g).get_schema({})

    assert out == {
        'summary': ['main.orders(id Int64, total Float64)'],
        'tables': [
            {
                'schema': 'main',
                'table': 'orders',
                'columns': [
                    {'name': 'id', 'data_type': 'Int64'},
                    {'name': 'total', 'data_type': 'Float64'},
                ],
            }
        ],
        'database_id': 'db-shared',
    }
    assert 'FROM information_schema.columns' in seen['sql']
    assert seen['database_id'] == 'db-shared'


# ---------------------------------------------------------------------------
# Lanes
# ---------------------------------------------------------------------------


class _FakeLaneInstance:
    """Captures what the node writes downstream."""

    def __init__(self, lanes, invoke=None, llm_ids=('llm_1',)):
        self._lanes = lanes
        self._llm_ids = list(llm_ids)
        self.texts = []
        self.tables = []
        self.answers = []
        self.invoke = invoke or (lambda _ask: _llm_reply('SELECT 1'))

    def getListeners(self):
        return self._lanes

    def getControllerNodeIds(self, class_type):
        return list(self._llm_ids) if class_type == 'llm' else []

    def writeText(self, text):
        self.texts.append(text)

    def writeTable(self, markdown):
        self.tables.append(markdown)

    def writeAnswers(self, answer):
        self.answers.append(answer)


def test_questions_lane_emits_to_every_wired_lane():
    g = _loaded_global()
    g.client = SimpleNamespace(
        information_schema=lambda **_kw: {'tables': []},
        query=lambda **_kw: {'rows': [{'product': 'widget', 'units': 3}]},
    )
    inst = _instance(g)
    inst.instance = _FakeLaneInstance(['text', 'table', 'answers'])

    question = SimpleNamespace(questions=[SimpleNamespace(text='what sold most?')])
    inst.writeQuestions(question)

    assert len(inst.instance.texts) == 1
    assert '| product | units |' in inst.instance.texts[0]
    assert len(inst.instance.tables) == 1
    assert len(inst.instance.answers) == 1


def test_questions_lane_only_writes_wired_lanes():
    g = _loaded_global()
    g.client = SimpleNamespace(
        information_schema=lambda **_kw: {'tables': []},
        query=lambda **_kw: {'rows': [{'a': 1}]},
    )
    inst = _instance(g)
    inst.instance = _FakeLaneInstance(['text'])
    inst.writeQuestions(SimpleNamespace(questions=[SimpleNamespace(text='q')]))
    assert inst.instance.texts and not inst.instance.tables and not inst.instance.answers


def test_questions_lane_emits_structured_error_on_failure():
    g = _loaded_global(max_attempts=1)
    g.client = SimpleNamespace(
        information_schema=lambda **_kw: {'tables': []},
        query=lambda **_kw: (_ for _ in ()).throw(RuntimeError('table not found')),
    )
    inst = _instance(g)
    inst.instance = _FakeLaneInstance(['text', 'answers'])
    inst.writeQuestions(SimpleNamespace(questions=[SimpleNamespace(text='q')]))

    assert inst.instance.answers, 'a failure must still reach the answers lane'
    (failed,) = inst.instance.answers
    # Structurally distinguishable from prose: the answer's error, and no content
    assert failed.error is not None and failed.error.code == 'provider_error'
    assert failed.items() == [] and failed.getText() == ''
    assert failed.error.message == inst.instance.texts[0]


def test_question_without_llm_names_the_cause_and_the_raw_sql_path():
    """With no llm connected, a question fails with a clear message, not an engine error.

    The connection is optional because execute (raw SQL) never uses it, so the
    message also tells the caller what still works.
    """
    g = _loaded_global()
    g.client = SimpleNamespace(information_schema=lambda **_kw: {'tables': []})
    inst = _instance(g)
    asked = []
    inst.instance = SimpleNamespace(invoke=asked.append, getControllerNodeIds=lambda _kind: [])

    with pytest.raises(iinstance_mod.MissingLlmError, match='No LLM is connected to this Hotdata node') as excinfo:
        inst.get_sql({'question': 'x'})

    assert 'execute' in str(excinfo.value)
    assert asked == []


def test_questions_lane_without_llm_reports_the_cause():
    inst = _instance(_loaded_global())
    inst.instance = _FakeLaneInstance(['text', 'answers'], llm_ids=())

    inst.writeQuestions(SimpleNamespace(questions=[SimpleNamespace(text='q')]))

    assert inst.instance.texts[0].startswith('No LLM is connected to this Hotdata node')
    assert inst.instance.answers[0].error.message == inst.instance.texts[0]


@pytest.mark.parametrize('lanes', [['table'], []])
def test_questions_lane_without_llm_raises_when_no_lane_carries_the_error(lanes):
    """A table-only pipeline has no lane for an error message: the engine reports it instead."""
    inst = _instance(_loaded_global())
    inst.instance = _FakeLaneInstance(lanes, llm_ids=())

    with pytest.raises(iinstance_mod.MissingLlmError, match='No LLM is connected'):
        inst.writeQuestions(SimpleNamespace(questions=[SimpleNamespace(text='q')]))

    assert inst.instance.tables == []


def test_questions_lane_ignores_an_empty_question():
    inst = _instance(_loaded_global())
    inst.instance = _FakeLaneInstance(['text'])
    inst.writeQuestions(SimpleNamespace(questions=[]))
    assert not inst.instance.texts
    assert any('no question text' in m.lower() for m in _WARNING_CALLS)


def test_answers_lane_loads_via_upload_never_insert():
    seen = {}

    def _load(**kw):
        seen['load'] = kw
        return {'row_count': 2}

    g = _loaded_global(table='sales')
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda *_a, **_k: 'up-1',
        load_table=_load,
        query=lambda **_kw: pytest.fail('the answers lane must never emit SQL'),
    )
    inst = _instance(g)
    inst.instance = _FakeLaneInstance([])
    inst.writeAnswers(_StubAnswer([{'a': 1}, {'a': 2}]))

    assert seen['load']['table'] == 'sales'
    assert seen['load']['mode'] == 'append'
    assert seen['load']['upload_id'] == 'up-1'


def test_answers_lane_wraps_a_single_dict():
    seen = {}
    g = _loaded_global(table='sales')
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda payload, **_k: seen.setdefault('payload', payload) or 'up-1',
        load_table=lambda **_kw: {'row_count': 1},
    )
    inst = _instance(g)
    inst.writeAnswers(_StubAnswer({'a': 1}))
    lines = [ln for ln in seen['payload'].decode().split('\n') if ln.strip()]
    assert [json.loads(ln) for ln in lines] == [{'a': 1}]


def _captured_rows(payload, table='sales'):
    """Run a payload through the answers lane and return the rows that got loaded."""
    seen = {}
    g = _loaded_global(table=table)
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda body, **_k: seen.setdefault('payload', body) or 'up-1',
        load_table=lambda **_kw: {'row_count': 1},
    )
    inst = _instance(g)
    inst.writeAnswers(_StubAnswer(payload))
    lines = [ln for ln in seen.get('payload', b'').decode().split('\n') if ln.strip()]
    return [json.loads(ln) for ln in lines]


def test_answers_lane_accepts_a_fenced_json_object():
    """Agents emit their answer as text and fence it. getJson() alone would raise,
    which would make structural publishing as unreliable as agent-driven writes.
    """
    fenced = '```json\n{"room": "room-1", "note": "C4"}\n```'
    assert _captured_rows(fenced) == [{'room': 'room-1', 'note': 'C4'}]


def test_answers_lane_accepts_json_after_prose():
    answer = 'Here is my verdict:\n{"room": "room-2", "note": "G4"}\nHope that helps.'
    assert _captured_rows(answer) == [{'room': 'room-2', 'note': 'G4'}]


def test_answers_lane_accepts_a_plain_json_string():
    assert _captured_rows('{"room": "room-3"}') == [{'room': 'room-3'}]


def test_answers_lane_unwraps_only_the_reserved_rows_envelope():
    """{"rows": [...]} becomes N rows. Nothing else does.

    `items`, `data` and `results` are all plausible business column names, so
    unwrapping them would turn one legitimate record into several and drop the
    column - a silent loss. Guessing wrong the other way is visible.
    """
    assert _captured_rows('{"rows": [{"id": 1}, {"id": 2}]}') == [{'id': 1}, {'id': 2}]
    for key in ('records', 'items', 'data', 'results', 'entries'):
        payload = f'{{"{key}": [{{"id": 3}}]}}'
        assert _captured_rows(payload) == [{key: [{'id': 3}]}], f'{key} must not be unwrapped'


def test_answers_lane_does_not_explode_an_unnamed_nested_list():
    """Only the documented wrapper names unwrap. A row that legitimately holds a
    list of objects is ONE row - exploding it would drop the column and multiply
    the row count, silently.
    """
    rows = _captured_rows('{"line_items": [{"sku": "A"}, {"sku": "B"}]}')
    assert rows == [{'line_items': [{'sku': 'A'}, {'sku': 'B'}]}]


def test_answers_lane_keeps_a_multi_key_object_as_one_row():
    rows = _captured_rows('{"room": "room-1", "notes": ["C4", "G4"]}')
    assert rows == [{'room': 'room-1', 'notes': ['C4', 'G4']}]


def test_answers_lane_rejects_prose_without_quoting_it(monkeypatch):
    """Silently skipping would leave an empty table with nothing to explain it.

    The error says what was wrong and how to fix it, and names the text by its
    length and its first character's kind only: the text is the caller's, and
    the error is logged.
    """
    logged = []
    monkeypatch.setattr(iinstance_mod, 'error', lambda message, *_a, **_k: logged.append(str(message)))
    g = _loaded_global()
    g.client = SimpleNamespace(create_table=lambda **_kw: pytest.fail('must not reach the API'))
    inst = _instance(g)
    prose = 'I looked at the data: SENTINEL-QX7 is the patient and nothing else is of note.'
    with pytest.raises(ValueError) as raised:
        inst.writeAnswers(_StubAnswer(prose))

    message = str(raised.value)
    assert 'SENTINEL' not in message and 'looked at' not in message
    assert f'{len(prose)} characters of text that is not JSON, starting with a letter' in message
    assert 'Instruct the upstream node to reply with only the row(s) as JSON' in message
    # The lane logs the error before it raises it again: the log carries no more of the text
    assert logged
    assert not any('SENTINEL' in line for line in logged + _WARNING_CALLS + _DEBUG_CALLS)


def test_answers_lane_rejects_a_list_of_scalars():
    g = _loaded_global()
    g.client = SimpleNamespace(create_table=lambda **_kw: pytest.fail('must not reach the API'))
    inst = _instance(g)
    with pytest.raises(ValueError, match='must be an object'):
        inst.writeAnswers(_StubAnswer('["C4", "G4"]'))


def test_answers_lane_rejects_a_partly_malformed_batch():
    """Filtering the bad entries out would load a subset and report success."""
    g = _loaded_global()
    g.client = SimpleNamespace(create_table=lambda **_kw: pytest.fail('must not reach the API'))
    inst = _instance(g)
    with pytest.raises(ValueError, match='must be an object'):
        inst.writeAnswers(_StubAnswer('[{"id": 1}, "unavailable", {"id": 2}]'))


def test_a_rows_envelope_of_scalars_is_refused_naming_the_reserved_key_not_the_callers():
    """The error names ``rows`` itself: the payload's own key, in whatever casing, is not quoted."""
    with pytest.raises(ValueError) as raised:
        iinstance_mod._rows_from_payload({'ROWS': [1, 2]})
    assert str(raised.value) == 'db_hotdata: "rows" must hold objects, not scalars or lists'


@pytest.mark.parametrize('key', ['k' * 500, 'rows\n\x1b[31mQX7'])
def test_a_key_that_is_not_the_envelope_is_one_row_and_no_error(key):
    """Only a casing of ``rows`` is the envelope: a long key, or one with control characters, reaches no error."""
    payload = {key: [1, 2]}
    assert iinstance_mod._rows_from_payload(payload) == [payload]


def test_answers_lane_finds_the_row_after_an_unrelated_json_value():
    """The first decodable value in the prose is often not the row. Taking it and
    giving up would discard an answer that is right there.
    """
    assert _captured_rows('Scores: [1, 2, 3]. Row: {"id": 7}') == [{'id': 7}]


def test_answers_lane_treats_an_empty_object_as_no_rows():
    g = _loaded_global()
    g.client = SimpleNamespace(create_table=lambda **_kw: pytest.fail('must not reach the API'))
    inst = _instance(g)
    inst.writeAnswers(_StubAnswer('{}'))


def test_answers_lane_treats_an_empty_rows_envelope_as_no_rows():
    g = _loaded_global()
    g.client = SimpleNamespace(create_table=lambda **_kw: pytest.fail('must not reach the API'))
    inst = _instance(g)
    inst.writeAnswers(_StubAnswer('{"rows": []}'))


def test_answers_lane_rejects_a_bare_scalar():
    g = _loaded_global()
    g.client = SimpleNamespace(create_table=lambda **_kw: pytest.fail('must not reach the API'))
    inst = _instance(g)
    with pytest.raises(ValueError, match='got int'):
        inst.writeAnswers(_StubAnswer('5'))


def test_answers_lane_ignores_blank_text():
    g = _loaded_global()
    g.client = SimpleNamespace(create_table=lambda **_kw: pytest.fail('must not reach the API'))
    inst = _instance(g)
    inst.writeAnswers(_StubAnswer('   '))


def test_json_from_text_offers_candidates_in_preference_order():
    assert iinstance_mod._json_from_text('```\n{"a": {"b": 1}}\n```')[0] == {'a': {'b': 1}}
    assert iinstance_mod._json_from_text('noise {"a": "}"} tail')[0] == {'a': '}'}
    assert iinstance_mod._json_from_text('no json here') == []
    # A fence whose first line IS the JSON must not have that line eaten as a tag.
    assert iinstance_mod._json_from_text('```\n{"a":1}\n```')[0] == {'a': 1}


def test_rows_are_uploaded_as_ndjson_not_a_json_array():
    """Hotdata rejects a JSON array with 'Expected JSON record to be an object'."""
    payload = iinstance_mod._to_ndjson([{'a': 1}, {'a': 2}])
    text = payload.decode()
    assert not text.lstrip().startswith('['), 'must not be a JSON array'
    lines = [ln for ln in text.split('\n') if ln.strip()]
    assert len(lines) == 2
    assert [json.loads(ln) for ln in lines] == [{'a': 1}, {'a': 2}]
    assert text.endswith('\n')


def test_ndjson_rejects_non_object_rows():
    with pytest.raises(ValueError, match='must be an object'):
        iinstance_mod._to_ndjson([{'a': 1}, [1, 2, 3]])


def test_answers_lane_ignores_empty_payloads():
    g = _loaded_global()
    g.client = SimpleNamespace(
        create_table=lambda **_kw: pytest.fail('must not touch the API for an empty payload'),
    )
    inst = _instance(g)
    inst.writeAnswers(_StubAnswer(None))


class _MissingColumn(RuntimeError):
    """The live 400: an append that omits a column the table already has."""

    status_code = 400

    def __init__(self, column='room'):
        super().__init__(
            f"hotdata: POST /loads failed with HTTP 400: upload is missing column '{column}'; "
            'an append must carry every column the table has, since a column left out of the '
            'write would be dropped from the table.'
        )


def _widening_global(columns, uploads, loads):
    """A global whose first load is refused for a missing column, second accepted."""
    calls = {'load': 0}

    def _load(**kw):
        calls['load'] += 1
        if calls['load'] == 1:
            raise _MissingColumn()
        loads.append(kw)
        return {'row_count': 1}

    g = _loaded_global(table='agent_answers')
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda payload, **_k: (uploads.append(payload), f'up-{len(uploads)}')[1],
        load_table=_load,
        query=lambda **_kw: {'rows': [{'column_name': c} for c in columns]},
    )
    return g


def test_load_widens_rows_to_the_tables_full_column_set():
    """Hotdata refuses a write that omits a column: leaving one out would drop it.

    Two producers writing different shapes into one shared table is the whole
    point of a shared-evidence or telemetry database, so the second producer
    must not simply fail.
    """
    uploads, loads = [], []
    g = _widening_global(['session', 'room', 'beat', 'note'], uploads, loads)
    inst = _instance(g)
    out = inst.load_data({'table': 'agent_answers', 'rows': [{'session': 's', 'beat': 1, 'agent': 'a'}]})

    assert len(uploads) == 2, 'the refused upload is consumed; the retry needs a fresh one'
    widened = [json.loads(ln) for ln in uploads[1].decode().split('\n') if ln.strip()]
    assert widened == [{'session': 's', 'room': None, 'beat': 1, 'note': None, 'agent': 'a'}], (
        'absent columns fill with null, and a new column the table lacks is kept'
    )
    assert out.get('row_count') == 1


def test_widening_re_reads_a_table_that_grew_under_it():
    """A concurrent producer can add a column between our schema read and our
    retry, so the widened payload arrives stale and is refused for a DIFFERENT
    missing column. One attempt would surface that as an unactionable failure.
    """
    uploads, loads = [], []
    schema_reads = {'n': 0}
    calls = {'load': 0}

    def _load(**kw):
        calls['load'] += 1
        if calls['load'] == 1:
            raise _MissingColumn('room')
        if calls['load'] == 2:
            raise _MissingColumn('wave')  # another writer widened the table
        loads.append(kw)
        return {'row_count': 1}

    def _query(**_kw):
        schema_reads['n'] += 1
        cols = ['session', 'room'] if schema_reads['n'] == 1 else ['session', 'room', 'wave']
        return {'rows': [{'column_name': c} for c in cols]}

    g = _loaded_global(table='agent_answers')
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda payload, **_k: (uploads.append(payload), f'up-{len(uploads)}')[1],
        load_table=_load,
        query=_query,
    )
    inst = _instance(g)
    out = inst.load_data({'table': 'agent_answers', 'rows': [{'session': 's'}]})

    assert schema_reads['n'] == 2, 'must re-read the schema after the second refusal'
    widened = [json.loads(ln) for ln in uploads[-1].decode().split('\n') if ln.strip()]
    assert widened == [{'session': 's', 'room': None, 'wave': None}]
    assert out.get('row_count') == 1


def test_widening_gives_up_after_a_bounded_number_of_attempts():
    """Each attempt costs an upload, so a table that keeps growing must not spin."""
    uploads = []

    def _load(**_kw):
        raise _MissingColumn('always-something-new')

    g = _loaded_global(table='t')
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda payload, **_k: (uploads.append(payload), 'up')[1],
        load_table=_load,
        query=lambda **_kw: {'rows': [{'column_name': c} for c in ('a', 'b')]},
    )
    inst = _instance(g)
    with pytest.raises(RuntimeError, match='missing column'):
        inst.load_data({'table': 't', 'rows': [{'a': 1}]})
    # Exactly: one original upload plus one per widening attempt. `<=` would let a
    # regression that stopped retrying after the first attempt pass unnoticed.
    assert len(uploads) == iinstance_mod._WIDEN_ATTEMPTS + 1


def test_load_does_not_widen_when_nothing_would_change():
    """No column is missing after all - re-loading would duplicate rows for nothing."""
    uploads, loads = [], []
    g = _widening_global(['session', 'beat'], uploads, loads)
    inst = _instance(g)
    with pytest.raises(RuntimeError, match='missing column'):
        inst.load_data({'table': 'agent_answers', 'rows': [{'session': 's', 'beat': 1}]})
    assert len(uploads) == 1, 'must not re-upload an identical payload'


def test_load_does_not_widen_on_an_unrelated_failure():
    def _boom(**_kw):
        raise RuntimeError('load rejected')

    uploads = []
    g = _loaded_global()
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda payload, **_k: (uploads.append(payload), 'u')[1],
        load_table=_boom,
        query=lambda **_kw: pytest.fail('an unrelated failure must not trigger schema introspection'),
    )
    inst = _instance(g)
    with pytest.raises(RuntimeError, match='load rejected'):
        inst.load_data({'table': 't', 'rows': [{'a': 1}]})
    assert len(uploads) == 1


class _TypeConflict(RuntimeError):
    """The live 409 that follows null-filling a numeric column."""

    status_code = 409

    def __init__(self):
        super().__init__(
            "hotdata: POST /loads failed with HTTP 409: column 'confidence' can't change type from "
            'float64 to varchar automatically'
        )


def test_widening_a_numeric_column_to_null_explains_the_real_fix():
    """Null in every row re-types the column, and the server refuses.

    No payload satisfies both "carry every column" and "do not re-type a column",
    so the node has to name the design fix rather than pass a bare CONFLICT up.
    """
    calls = {'load': 0}

    def _load(**_kw):
        calls['load'] += 1
        raise _MissingColumn('confidence') if calls['load'] == 1 else _TypeConflict()

    g = _loaded_global(table='agent_answers')
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda *_a, **_k: 'up',
        load_table=_load,
        query=lambda **_kw: {'rows': [{'column_name': c} for c in ('session', 'confidence')]},
    )
    inst = _instance(g)
    with pytest.raises(ValueError) as excinfo:
        inst.load_data({'table': 'agent_answers', 'rows': [{'session': 's'}]})
    message = str(excinfo.value)
    assert 'confidence' in message
    assert 'own table' in message, 'the message must name the fix, not just the symptom'


def test_type_conflict_detection_is_status_scoped():
    assert iinstance_mod._is_type_conflict(_TypeConflict()) is True
    assert iinstance_mod._is_type_conflict(_MissingColumn()) is False


def test_projection_is_append_only():
    """Null-filling is additive for an append and destructive for anything else:
    an upsert of {"id": 7, "note": "x"} widened with balance=null would wipe the
    stored balance. Those modes must fail instead.
    """
    calls = {'load': 0}

    def _load(**_kw):
        calls['load'] += 1
        raise _MissingColumn('balance')

    g = _loaded_global(table='accounts', allow_destructive_load=True)
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        upload_bytes=lambda *_a, **_k: 'up',
        load_table=_load,
        query=lambda **_kw: pytest.fail('a non-append load must not widen'),
    )
    inst = _instance(g)
    for mode in ('upsert', 'update', 'replace'):
        calls['load'] = 0
        with pytest.raises(RuntimeError, match='missing column'):
            inst.load_data({'table': 'accounts', 'rows': [{'id': 7, 'note': 'x'}], 'mode': mode, 'key': ['id']})
        assert calls['load'] == 1, f'{mode} must not retry with a widened payload'


def test_ensure_table_does_not_mistake_lock_exhaustion_for_an_existing_table():
    """409 carries two opposite meanings. Swallowing RESOURCE_LOCKED as "already
    exists" would send us on to load into a table that may not be there, and
    report a confusing table-not-found instead of the real contention.
    """
    locked = client_mod.HotdataError('still locked by another writer', status_code=409, error_code='RESOURCE_LOCKED')

    def _create(**_kw):
        raise locked

    g = _loaded_global()
    g.client = SimpleNamespace(
        create_table=_create,
        upload_bytes=lambda *_a, **_k: pytest.fail('must not upload when the table is unresolved'),
    )
    inst = _instance(g)
    with pytest.raises(client_mod.HotdataError, match='locked by another writer'):
        inst.load_data({'table': 't', 'rows': [{'a': 1}]})


def test_ensure_table_still_treats_a_plain_conflict_as_success():
    loaded = {}
    exists = client_mod.HotdataError('table exists', status_code=409, error_code='CONFLICT')

    def _create(**_kw):
        raise exists

    g = _loaded_global()
    g.client = SimpleNamespace(
        create_table=_create,
        upload_bytes=lambda *_a, **_k: 'up',
        load_table=lambda **kw: loaded.update(kw) or {'row_count': 1},
    )
    inst = _instance(g)
    assert inst.load_data({'table': 't', 'rows': [{'a': 1}]})['row_count'] == 1
    assert loaded['table'] == 't'


def test_result_id_append_is_deduplicated():
    """This path is advertised to agents on execute and get_data, and appending a
    query result is no more idempotent than appending rows.
    """
    loads = []
    g = _loaded_global()
    g.client = SimpleNamespace(
        create_table=lambda **_kw: {},
        load_table=lambda **kw: loads.append(kw) or {'row_count': 5},
    )
    inst = _instance(g)
    first = inst.load_data({'table': 't', 'result_id': 'res-1'})
    second = inst.load_data({'table': 't', 'result_id': 'res-1'})
    assert len(loads) == 1, 'the second identical result load must not be sent'
    assert second.get('deduplicated') is True
    assert not first.get('deduplicated')


def test_result_id_is_withheld_when_the_rows_were_truncated():
    """result_id names the whole server-side result; rows is only the first
    `limit` of it. Offering both together invites an agent to materialise far
    more than it saw.
    """
    g = _loaded_global(max_execute_rows=2)
    g.client = SimpleNamespace(query=lambda **_kw: {'rows': [{'a': 1}, {'a': 2}, {'a': 3}], 'result_id': 'res-9'})
    inst = _instance(g)
    out = inst._run_sql('SELECT 1', 2)
    assert out['row_count'] == 2
    assert 'result_id' not in out, 'a truncated window must not advertise the full result'


def test_missing_column_detection_is_status_scoped():
    assert iinstance_mod._is_missing_column(_MissingColumn()) is True
    generic = RuntimeError('upload is missing column x')
    assert iinstance_mod._is_missing_column(generic) is False, 'no status means not our 400'


def test_table_columns_refuses_an_unsafe_identifier():
    """The name is interpolated into SQL, so it is re-validated rather than trusted."""
    g = _loaded_global()
    g.client = SimpleNamespace(query=lambda **_kw: pytest.fail('must not reach the API'))
    inst = _instance(g)
    assert inst._table_columns('main', "t'; DROP--") == []
    assert inst._table_columns('main', 'a.b') == []


def test_answers_lane_surfaces_a_load_failure():
    """The answers lane has no output lane to emit to, so swallowing a load
    failure would let the run report success while the rows were never loaded.
    """

    def _boom(**_kw):
        raise RuntimeError('load rejected')

    g = _loaded_global()
    g.client = SimpleNamespace(create_table=lambda **_kw: {}, upload_bytes=lambda *_a, **_k: 'u', load_table=_boom)
    inst = _instance(g)
    with pytest.raises(RuntimeError, match='load rejected'):
        inst.writeAnswers(_StubAnswer([{'a': 1}]))


def test_markdown_rendering_escapes_pipes_and_truncates():
    md = iinstance_mod._rows_to_markdown([{'a': 'x|y'}])
    assert 'x\\|y' in md
    many = iinstance_mod._rows_to_markdown([{'a': i} for i in range(150)])
    assert 'more rows not shown' in many
    assert iinstance_mod._rows_to_markdown([]) == 'No rows.'


def test_boolean_query_params_are_lowercased():
    """Requests renders True as "True"; Hotdata rejects anything but true/false."""
    c, rec = _client([_Resp(200, {'tables': []})])
    c.information_schema(connection_id='conn-1', include_columns=True)
    assert rec.calls[0]['params']['include_columns'] == 'true'


def test_none_query_params_are_dropped():
    assert client_mod._encode_params({'a': None, 'b': 1, 'c': False}) == {'b': 1, 'c': 'false'}


def test_get_data_rejects_generated_write_sql_without_calling_the_server():
    """The NL path must apply the same read-only guard as execute."""
    calls = []

    g = _global(max_attempts=2)
    g.client = SimpleNamespace(
        query=lambda **kw: calls.append(kw) or {'rows': []},
        create_database=lambda **_kw: {'id': 'db-1'},
    )
    inst = _instance(g)
    inst._generate_sql = lambda *_a, **_k: 'CREATE TABLE customers (id BIGINT)'

    with pytest.raises(RuntimeError, match='could not answer'):
        inst.get_data({'question': 'make a customers table'})

    assert calls == [], 'generated DDL must never reach the server'


def test_get_data_retries_after_a_rejected_write_and_succeeds():
    """A rejected write is fed back so the next attempt can produce a SELECT."""
    produced = ['DELETE FROM t', 'SELECT 1']
    seen = []

    g = _global(max_attempts=3)
    g.client = SimpleNamespace(
        query=lambda **kw: seen.append(kw.get('sql')) or {'rows': [{'a': 1}]},
        create_database=lambda **_kw: {'id': 'db-1'},
    )
    inst = _instance(g)
    inst._generate_sql = lambda *_a, **_k: produced.pop(0)

    out = inst.get_data({'question': 'anything'})
    assert out['rows'] == [{'a': 1}]
    assert seen == ['SELECT 1'], 'only the SELECT should have been executed'


# ---------------------------------------------------------------------------
# Append de-duplication
#
# Verified against the live API: an identical append took a table from 2 rows to
# 4. Hotdata exposes no idempotency key on loads, so the guard lives here.
# ---------------------------------------------------------------------------


def _load_global(uploads, *, destructive=False):
    g = _global(allow_destructive_load=destructive)
    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-1', 'default_schema': 'main'},
        upload_bytes=lambda payload, **_kw: uploads.append(payload) or f'upl-{len(uploads)}',
        load_table=lambda **_kw: {'row_count': 2},
        create_table=lambda **_kw: {},
        information_schema=lambda **_kw: {'tables': []},
    )
    _save_database(g, {'id': 'db-1', 'default_schema': 'main'})
    return g


def test_identical_append_is_skipped_the_second_time():
    uploads = []
    inst = _instance(_load_global(uploads))
    rows = [{'a': 1}, {'a': 2}]

    first = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert not first.get('deduplicated')
    assert len(uploads) == 1

    second = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert second.get('deduplicated') is True
    assert len(uploads) == 1, 'the duplicate append must not reach the server'
    assert any('skipping' in m for m in _WARNING_CALLS)


def test_different_payload_still_appends():
    uploads = []
    inst = _instance(_load_global(uploads))
    inst.load_data({'table': 'orders', 'rows': [{'a': 1}], 'mode': 'append'})
    inst.load_data({'table': 'orders', 'rows': [{'a': 2}], 'mode': 'append'})
    assert len(uploads) == 2


def test_same_payload_to_a_different_table_still_appends():
    uploads = []
    inst = _instance(_load_global(uploads))
    rows = [{'a': 1}]
    inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    inst.load_data({'table': 'invoices', 'rows': rows, 'mode': 'append'})
    assert len(uploads) == 2


def test_replace_is_never_deduplicated():
    uploads = []
    inst = _instance(_load_global(uploads, destructive=True))
    rows = [{'a': 1}]
    inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'replace'})
    out = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'replace'})
    assert not out.get('deduplicated'), 'replace is idempotent by nature - do not skip it'
    assert len(uploads) == 2


def test_get_schema_includes_a_flat_summary_line():
    """Small models miscount columns walking nested JSON; the summary is flat."""
    g = _global()
    _save_database(g, {'id': 'db-1', 'default_connection_id': 'conn-1', 'default_schema': 'main'})
    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-1', 'default_connection_id': 'conn-1', 'default_schema': 'main'},
        information_schema=lambda **_kw: {
            'tables': [
                {
                    'schema': 'main',
                    'table': 'orders',
                    'columns': [
                        {'name': 'note', 'data_type': 'Utf8View'},
                        {'name': 'product', 'data_type': 'Utf8View'},
                        {'name': 'region', 'data_type': 'Utf8View'},
                        {'name': 'units', 'data_type': 'Int64'},
                    ],
                }
            ]
        },
    )
    out = _instance(g).get_schema({})
    assert out['summary'] == ['main.orders(note Utf8View, product Utf8View, region Utf8View, units Int64)']
    # every column name must survive into the flat line
    for col in ('note', 'product', 'region', 'units'):
        assert col in out['summary'][0]


def test_schema_summary_handles_a_table_with_no_columns():
    assert iinstance_mod._schema_summary([{'schema': 'main', 'table': 't'}]) == ['main.t(no columns reported)']


# ---------------------------------------------------------------------------
# Destructive-load gate
#
# The SQL surface is read-only, but load_data is a separate write path. A
# capable agent told to "delete the refunded orders" found this in one attempt
# during agentic testing: blocked on DELETE, it called load_data mode=replace
# and wiped the table (6 rows -> 1). These lock the gate shut.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('mode', ['replace', 'update', 'delete'])
def test_destructive_load_modes_refused_by_default(mode):
    g = _global(allow_destructive_load=False)
    g.client = SimpleNamespace(create_database=lambda **_kw: {'id': 'db-1'})
    inst = _instance(g)
    with pytest.raises(ValueError, match='allow_destructive_load'):
        inst.load_data({'table': 't', 'rows': [{'a': 1}], 'mode': mode, 'key': ['a']})


@pytest.mark.parametrize('mode', ['append', 'upsert'])
def test_non_destructive_modes_need_no_gate(mode):
    inst = _instance(_load_global([]))
    out = inst.load_data({'table': 't', 'rows': [{'a': 1}], 'mode': mode, 'key': ['a']})
    assert out['mode'] == mode


def test_destructive_mode_allowed_once_gated_on():
    inst = _instance(_load_global([], destructive=True))
    out = inst.load_data({'table': 't', 'rows': [{'a': 1}], 'mode': 'replace'})
    assert out['mode'] == 'replace'


def test_execute_still_blocks_sql_writes_regardless_of_the_load_gate():
    inst = _instance(_global(allow_destructive_load=True))
    with pytest.raises(ValueError, match='read-only'):
        inst.execute({'sql': "DELETE FROM orders WHERE status='refunded'"})


# ---------------------------------------------------------------------------
# Dedup reservation must not survive a failed load
#
# The append fingerprint is recorded atomically at check time so parallel tool
# calls cannot double-load. That reservation has to be released when the load
# then fails - otherwise the agent's retry is skipped as a duplicate and the
# rows are never loaded, while the tool reports "the table already contains
# these rows".
# ---------------------------------------------------------------------------


def _failing_load_global(calls, fail_times):
    g = _global()
    state = {'n': 0}

    def _load(**_kw):
        state['n'] += 1
        calls.append(state['n'])
        if state['n'] <= fail_times:
            raise RuntimeError('hotdata: POST /loads failed with HTTP 503')
        return {'row_count': 1}

    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-1', 'default_schema': 'main'},
        upload_bytes=lambda payload, **_kw: 'upl-1',
        load_table=_load,
        create_table=lambda **_kw: {},
        information_schema=lambda **_kw: {'tables': []},
    )
    _save_database(g, {'id': 'db-1', 'default_schema': 'main'})
    return g


def test_failed_append_can_be_retried_and_actually_loads():
    calls = []
    inst = _instance(_failing_load_global(calls, fail_times=1))
    rows = [{'a': 1}]

    with pytest.raises(RuntimeError):
        inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})

    # The retry must reach the server, not be swallowed as a duplicate.
    out = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert not out.get('deduplicated'), 'a retry after a failed load must not be treated as a duplicate'
    assert len(calls) == 2, f'expected the retry to hit load_table, got {len(calls)} call(s)'


def test_successful_append_is_still_deduplicated():
    calls = []
    inst = _instance(_failing_load_global(calls, fail_times=0))
    rows = [{'a': 1}]
    inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    out = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert out.get('deduplicated') is True
    assert len(calls) == 1, 'the second identical append must not reach the server'


def test_result_id_load_failure_propagates_without_nameerror():
    """The failure handler releases the dedup reservation; the result_id path
    never creates one, so the name must still be bound. This regressed once.
    """
    g = _global()
    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-1', 'default_schema': 'main'},
        create_table=lambda **_kw: {},
        information_schema=lambda **_kw: {'tables': []},
        load_table=lambda **_kw: (_ for _ in ()).throw(RuntimeError('load failed')),
    )
    _save_database(g, {'id': 'db-1', 'default_schema': 'main'})
    inst = _instance(g)
    with pytest.raises(RuntimeError, match='load failed'):
        inst.load_data({'table': 't', 'result_id': 'res-1', 'mode': 'append'})


# ---------------------------------------------------------------------------
# CodeRabbit findings on PR #1937
# ---------------------------------------------------------------------------


def test_retry_after_zero_does_not_spin(monkeypatch):
    """`Retry-After: 0` is a legal header. Without a floor the retry loop would
    re-issue with no pause until the whole budget was spent, flooding a server
    that is already shedding load.
    """
    slept = []
    monkeypatch.setattr(client_mod.time, 'sleep', lambda d: slept.append(d))
    c, rec = _client([_Resp(429, headers={'Retry-After': '0'}), _Resp(200, {'id': 'db-1'})])
    c.create_database('n', '24h')
    assert slept, 'a zero Retry-After must still pause'
    assert min(slept) >= client_mod.BASE_BACKOFF_S


def test_a_replacement_database_is_not_deduplicated_against_the_expired_one():
    """Fingerprints name the database they were loaded into. Once the saved
    database expired, the replacement has another id, so an identical append to it loads.
    """
    uploads = []
    g = _load_global(uploads)
    created = iter([{'id': 'db-2', 'default_schema': 'main'}])
    g.client.create_database = lambda **_kw: next(created)
    inst = _instance(g)
    rows = [{'a': 1}]

    inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    g.node_state.delete(_database_key(g))
    out = _instance(g).load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})

    assert not out.get('deduplicated')
    assert len(uploads) == 2


def test_the_registry_is_one_state_key_shared_by_every_call():
    """Two requests of one caller (two instances, as on two replicas) share the record."""
    uploads = []
    g = _load_global(uploads)
    rows = [{'a': 1}]

    _instance(g).load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    out = _instance(g).load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})

    assert out.get('deduplicated') is True
    assert len(uploads) == 1
    assert sorted(g.node_state.values) == ['db_hotdata.database.area-1', 'db_hotdata.loads']
    assert list(g.node_state.get('db_hotdata.loads').values())[0][0] == 'complete'


def test_a_pending_reservation_is_never_taken_over_by_another_call(monkeypatch):
    """A long load keeps its reservation: a later call with a short timeout cannot append the same rows."""
    g = _global(job_timeout_secs=300)
    owner = _instance(g)
    clock = [1000.0]
    monkeypatch.setattr(iinstance_mod.time, 'time', lambda: clock[0])
    assert owner._seen_load('fp-1') is None

    hasty = _instance(g)
    hasty._settings = dict(g.call, job_timeout_secs=10)
    clock[0] += 7 * 24 * 3600
    assert hasty._seen_load('fp-1') == 'pending'
    assert g.node_state.get('db_hotdata.loads')['fp-1'][0] == 'pending'

    owner._record_load('fp-1', 'complete')
    assert hasty._seen_load('fp-1') == 'complete'


def test_the_registry_stays_bounded():
    g = _global()
    inst = _instance(g)
    for i in range(iinstance_mod._LOADS_MAX + 5):
        assert inst._seen_load(f'fp-{i}') is None
        inst._record_load(f'fp-{i}', 'complete')

    loads = g.node_state.get('db_hotdata.loads')
    assert len(loads) == iinstance_mod._LOADS_MAX
    assert 'fp-0' not in loads and f'fp-{iinstance_mod._LOADS_MAX + 4}' in loads


def test_the_bound_evicts_settled_entries_and_never_a_pending_one(monkeypatch):
    """Past the bound the oldest settled entries go, even when the oldest entry overall is pending."""
    g = _global()
    inst = _instance(g)
    clock = [1000.0]
    monkeypatch.setattr(iinstance_mod.time, 'time', lambda: clock[0])
    assert inst._seen_load('in-flight') is None
    for i in range(iinstance_mod._LOADS_MAX):
        clock[0] += 1
        assert inst._seen_load(f'fp-{i}') is None
        inst._record_load(f'fp-{i}', 'complete')

    loads = g.node_state.get('db_hotdata.loads')
    assert len(loads) == iinstance_mod._LOADS_MAX
    assert loads['in-flight'][0] == 'pending'
    assert 'fp-0' not in loads


def test_a_registry_full_of_pending_loads_refuses_a_new_reservation():
    """When every slot is in flight, a new append is refused and every reservation stays."""
    g = _global()
    inst = _instance(g)
    for i in range(iinstance_mod._LOADS_MAX):
        assert inst._seen_load(f'fp-{i}') is None

    with pytest.raises(RuntimeError, match='in flight'):
        inst._seen_load('fp-new')

    loads = g.node_state.get('db_hotdata.loads')
    assert len(loads) == iinstance_mod._LOADS_MAX
    assert all(entry[0] == 'pending' for entry in loads.values())
    assert 'fp-new' not in loads

    inst._record_load('fp-0', 'complete')
    assert inst._seen_load('fp-new') is None
    assert 'fp-0' not in g.node_state.get('db_hotdata.loads')


def test_two_calls_on_one_global_share_its_gate_and_carry_their_own_tables():
    """One control: the destructive-load gate is the control's, the target table each call's own."""
    uploads = []
    g = _load_global(uploads, destructive=True)
    tables = []
    g.client.load_table = lambda **kw: tables.append(kw['table']) or {'row_count': 1}
    first = _instance(g)
    second = _instance(g)

    first.load_data({'table': 'orders', 'rows': [{'a': 1}], 'mode': 'replace'})
    second.load_data({'table': 'customers', 'rows': [{'a': 1}], 'mode': 'replace'})
    assert tables == ['orders', 'customers']
    assert first.IGlobal is second.IGlobal


@pytest.mark.parametrize('mode', ['replace', 'update', 'delete'])
def test_a_call_cannot_turn_destructive_loads_on(mode):
    """The control's config says no: a call's settings that say allow_destructive_load=true load nothing."""
    uploads = []
    g = _load_global(uploads, destructive=False)
    tables = []
    g.client.load_table = lambda **kw: tables.append(kw['table']) or {'row_count': 1}
    inst = _instance(g)
    # A call's settings that say otherwise
    inst._settings = dict(g.call, allow_destructive_load=True)

    with pytest.raises(ValueError, match='allow_destructive_load'):
        inst.load_data({'table': 'orders', 'rows': [{'a': 1}], 'mode': mode, 'key': ['a']})
    assert tables == [] and uploads == []


def test_a_call_cannot_turn_execute_on():
    """The control's config says no: a call's settings that say allow_execute=true run no SQL."""
    inst = _instance(_global(allow_execute=False))
    ran = []
    inst._run_sql = lambda sql, limit: ran.append(sql) or {'rows': []}
    # A call's settings that say otherwise
    inst._settings = dict(inst.IGlobal.call, allow_execute=True)

    with pytest.raises(RuntimeError, match='allow_execute'):
        inst.execute({'sql': 'SELECT * FROM big_table'})
    assert ran == []


def test_the_gates_are_the_controls_config():
    """The control's config holds both gates (no longer params it refuses), and a call cannot send them."""
    from rocketlib.config import ConfigError

    from .framework.controls import control_config, resolved_config

    config = control_config('rocketride.db_hotdata', {'allow_execute': True, 'allow_destructive_load': True})
    assert (config.allow_execute, config.allow_destructive_load) == (True, True)
    for key in ('allow_execute', 'allow_destructive_load'):
        with pytest.raises(ConfigError):
            resolved_config('rocketride.db_hotdata').overlay({key: True})

    g = _begun(allow_execute=True, allow_destructive_load=True)
    try:
        assert (g.allow_execute, g.allow_destructive_load) == (True, True)
    finally:
        g.endGlobal()


@pytest.mark.parametrize(
    'cfg',
    [
        {},
        {'allow_execute': None, 'allow_destructive_load': None},
        {'allow_execute': False, 'allow_destructive_load': False},
        {'allow_execute': 'true', 'allow_destructive_load': 1},
    ],
)
def test_the_gates_are_off_unless_the_config_turns_them_on(cfg):
    """Only an explicit true turns a gate on: a missing key, None or anything else keeps it off."""
    g = _begun(**cfg)
    try:
        assert (g.allow_execute, g.allow_destructive_load) == (False, False)
    finally:
        g.endGlobal()


def test_pending_envelope_is_matched_case_insensitively():
    """A 'Pending' 202 envelope must be followed, not treated as finished."""
    polls = [{'status': 'succeeded', 'row_count': 3}]
    g = _global()
    g.client = SimpleNamespace(get_job=lambda _i: polls.pop(0))
    inst = _instance(g)
    out = inst._await_job({'status': 'Pending', 'id': 'job-1'})
    assert out.get('row_count') == 3, 'the job should have been polled to completion'


def test_partial_append_keeps_its_reservation_and_warns_against_retry():
    """Append is not idempotent. A partial load means an unknown subset already
    landed, so releasing the reservation would let a blind retry duplicate
    exactly those rows. Keep it and tell the caller to reconcile instead.
    """
    jobs = [{'status': 'partially_succeeded', 'id': 'job-1'}]
    calls = []
    g = _global()
    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-1', 'default_schema': 'main'},
        create_table=lambda **_kw: {},
        information_schema=lambda **_kw: {'tables': []},
        upload_bytes=lambda *_a, **_k: 'upl-1',
        # JobStatus per the published spec: pending|running|succeeded|partially_succeeded|failed
        load_table=lambda **_kw: calls.append(1) or {'status': 'pending', 'id': 'job-1'},
        get_job=lambda _i: jobs.pop(0),
    )
    _save_database(g, {'id': 'db-1', 'default_schema': 'main'})
    inst = _instance(g)
    rows = [{'a': 1}]

    first = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert first.get('partial') is True
    assert 'do not simply retry' in first['note'].lower()

    second = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert second.get('deduplicated') is True, 'a partial append must not silently re-append'
    assert len(calls) == 1, 'the retry must not reach the server and duplicate the landed subset'


def test_result_id_load_does_not_claim_zero_rows():
    """A result_id load has no local row count; reporting 0 would claim an empty
    load that may well have inserted rows.
    """
    g = _global()
    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-1', 'default_schema': 'main'},
        create_table=lambda **_kw: {},
        information_schema=lambda **_kw: {'tables': []},
        load_table=lambda **_kw: {'status': 'succeeded'},
    )
    _save_database(g, {'id': 'db-1', 'default_schema': 'main'})
    out = _instance(g).load_data({'table': 'orders', 'result_id': 'res-1', 'mode': 'append'})
    assert 'row_count' not in out, f'unknown count must be omitted, got {out.get("row_count")!r}'


# ---------------------------------------------------------------------------
# Path-segment safety
#
# schema/table/index names arrive as agent tool arguments and are interpolated
# into request paths. Verified before the guard existed: a table named
# '../../other' produced .../tables/../../other/loads, which requests
# normalises into a different endpoint, and 'orders?x=1' injected a query
# string. Refuse rather than escape.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('hostile', ['../../other', 'orders?x=1', 'a/b', 'x#y', 'has space', '', '.'])
def test_hostile_identifiers_are_refused(hostile):
    c, _rec = _client([_Resp(200, {})])
    with pytest.raises(ValueError, match='invalid'):
        c.load_table(
            database_id='db-1',
            schema='main',
            table=hostile,
            mode='append',
            upload_id='u',
            result_id='',
            data_format='json',
            key=None,
            async_after_ms=0,
        )


def test_legitimate_identifiers_build_the_expected_paths():
    c, rec = _client([_Resp(200, {}), _Resp(200, {}), _Resp(200, {})])
    c.load_table(
        database_id='db-1',
        schema='main',
        table='orders_2024',
        mode='append',
        upload_id='u',
        result_id='',
        data_format='json',
        key=None,
        async_after_ms=0,
    )
    assert rec.calls[-1]['url'].endswith('/v1/databases/db-1/schemas/main/tables/orders_2024/loads')
    c.create_index(
        connection_id='conn-1', schema='main', table='orders', index_name='i', index_type='bm25', columns=['note']
    )
    assert rec.calls[-1]['url'].endswith('/v1/connections/conn-1/tables/main/orders/indexes')


def test_a_non_409_failure_mentioning_exists_is_not_swallowed():
    """The 409 branch keys off the status, not the message. A different failure
    whose body happens to say 'exists' must still propagate.
    """

    def _create(**_kw):
        raise client_mod.HotdataError(
            'hotdata: POST ... failed with HTTP 400: column already exists in another table',
            status_code=400,
        )

    g = _loaded_global()
    g.client = SimpleNamespace(
        create_table=_create,
        upload_bytes=lambda *_a, **_k: 'up-1',
        load_table=lambda **_kw: {'row_count': 1},
    )
    with pytest.raises(client_mod.HotdataError, match='HTTP 400'):
        _instance(g).load_data({'table': 'orders', 'rows': [{'a': 1}]})


def test_a_repeated_partial_append_keeps_reporting_partial():
    """A partial outcome must survive the dedup branch. Reporting the repeat as a
    clean duplicate would claim the table holds every row, which the partial
    result contradicts.
    """
    jobs = [{'status': 'partially_succeeded', 'id': 'job-1'}]
    calls = []
    g = _global()
    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-1', 'default_schema': 'main'},
        create_table=lambda **_kw: {},
        information_schema=lambda **_kw: {'tables': []},
        upload_bytes=lambda *_a, **_k: 'upl-1',
        load_table=lambda **_kw: calls.append(1) or {'status': 'pending', 'id': 'job-1'},
        get_job=lambda _i: jobs.pop(0),
    )
    _save_database(g, {'id': 'db-1', 'default_schema': 'main'})
    inst = _instance(g)
    rows = [{'a': 1}]

    first = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert first.get('partial') is True

    second = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert second.get('deduplicated') is True
    assert second.get('partial') is True, 'the repeat must still be reported as partial'
    assert 'row_count' not in second, 'the landed subset is unknown - do not claim the full count'
    assert 'only what is missing' in second['note']
    assert len(calls) == 1, 'the repeat must not reach the server'


# ---------------------------------------------------------------------------
# Reservation states must stay distinct
#
# _seen_load() returns 'pending' while a load is still in flight. Treating that
# as a completed dedup told a concurrent caller the rows were already present
# before the original load had finished - and if that original then failed and
# released the reservation, the rows never landed at all.
# ---------------------------------------------------------------------------


def _blocking_load_global(gate, calls):
    g = _global()

    def _load(**_kw):
        calls.append(1)
        gate.wait(timeout=5)
        return {'row_count': 1}

    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-1', 'default_schema': 'main'},
        create_table=lambda **_kw: {},
        information_schema=lambda **_kw: {'tables': []},
        upload_bytes=lambda *_a, **_k: 'upl-1',
        load_table=_load,
    )
    _save_database(g, {'id': 'db-1', 'default_schema': 'main'})
    return g


def test_concurrent_identical_append_gets_in_progress_not_false_success():
    gate = threading.Event()
    calls = []
    inst = _instance(_blocking_load_global(gate, calls))
    rows = [{'a': 1}]
    results = {}

    def _run_first():
        try:
            results['first'] = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
        except Exception as exc:  # reported below instead of hanging the suite
            results['error'] = exc

    first = threading.Thread(target=_run_first)
    first.start()
    # Bounded wait. If the first call fails before reaching load_table, `calls`
    # never fills, and an unbounded loop here would hang the entire test suite.
    deadline = time.monotonic() + 5
    while not calls and time.monotonic() < deadline:
        time.sleep(0.01)
    if not calls:
        gate.set()
        first.join(timeout=5)
        pytest.fail(f'the first load never reached load_table: {results.get("error")!r}')

    second = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert second.get('in_progress') is True, 'a mid-flight duplicate must not report completion'
    assert 'deduplicated' not in second, 'in-flight is not a completed dedup'
    assert 'row_count' not in second, 'nothing has landed yet - claim no count'

    gate.set()
    first.join(timeout=5)
    assert calls == [1], 'the concurrent call must not have reached the server'


def test_pending_then_failure_lets_a_retry_through():
    """A caller that saw 'pending' was told nothing landed. When the original
    load then fails, the reservation is released so a genuine retry can run.
    """
    calls = []

    def _load(**_kw):
        calls.append(1)
        raise RuntimeError('hotdata: POST /loads failed with HTTP 503')

    g = _global()
    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-1', 'default_schema': 'main'},
        create_table=lambda **_kw: {},
        information_schema=lambda **_kw: {'tables': []},
        upload_bytes=lambda *_a, **_k: 'upl-1',
        load_table=_load,
    )
    _save_database(g, {'id': 'db-1', 'default_schema': 'main'})
    inst = _instance(g)
    rows = [{'a': 1}]

    with pytest.raises(RuntimeError):
        inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert g.node_state.get('db_hotdata.loads') == {}, 'a failed load must not leave a reservation behind'

    with pytest.raises(RuntimeError):
        inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert len(calls) == 2, 'the retry must reach the server, not be swallowed as a duplicate'


# ---------------------------------------------------------------------------
# The reservation is released only when no row can have landed
#
# A failed upload sent no load, and a job that ended failed landed nothing:
# both release it. A job this call never saw end (the poll ran out of time, or
# reading its status failed) may still be landing rows, and a load that landed
# but could not be recorded has its rows in the table: both keep it pending.
# ---------------------------------------------------------------------------


def _job_global(calls, *, upload=None, get_job=None, state=None):
    """A global whose load is accepted as a job (a 202 envelope) and followed through ``get_job``."""
    g = _global()
    if state is not None:
        g.node_state = state
    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-1', 'default_schema': 'main'},
        create_table=lambda **_kw: {},
        information_schema=lambda **_kw: {'tables': []},
        upload_bytes=upload or (lambda *_a, **_k: 'upl-1'),
        load_table=lambda **_kw: calls.append(1) or {'status': 'pending', 'id': 'job-1'},
        get_job=get_job or (lambda _i: {'status': 'succeeded', 'row_count': 1}),
    )
    _save_database(g, {'id': 'db-1', 'default_schema': 'main'})
    return g


def _stalled_poll(monkeypatch):
    """A job that never ends, on a clock each poll's sleep advances, so it outlives the call's timeout at once."""
    clock = [0.0]
    monkeypatch.setattr(iinstance_mod.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(iinstance_mod.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    return lambda _i: {'status': 'running'}


def _lost_poll(_monkeypatch):
    """A job whose status cannot be read after the server accepted it."""

    def _get_job(_i):
        raise RuntimeError('hotdata: GET /v1/jobs/job-1 failed with HTTP 503')

    return _get_job


class _OnePutFails(_FakeState):
    """A state store whose ``put`` fails once, on the write numbered ``fail_on``."""

    def __init__(self, fail_on):
        super().__init__()
        self.puts = 0
        self.fail_on = fail_on

    def put(self, key, value, ttl=None):
        self.puts += 1
        if self.puts == self.fail_on:
            raise RuntimeError('state: put failed')
        super().put(key, value, ttl)


def test_a_failed_upload_releases_its_reservation():
    """The upload failed, so no load was sent: an identical retry is sent, not reported in progress."""
    calls = []
    uploads = []

    def _upload(*_a, **_k):
        uploads.append(1)
        if len(uploads) == 1:
            raise RuntimeError('hotdata: upload PUT failed with HTTP 503')
        return 'upl-2'

    g = _job_global(calls, upload=_upload)
    inst = _instance(g)
    rows = [{'a': 1}]

    with pytest.raises(RuntimeError, match='upload PUT failed'):
        inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert g.node_state.get('db_hotdata.loads') == {}, 'a failed upload must not leave a reservation behind'

    out = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert 'in_progress' not in out
    assert out['row_count'] == 1
    assert len(uploads) == 2 and len(calls) == 1, 'the retry must upload and load the rows'


@pytest.mark.parametrize('poll', [_stalled_poll, _lost_poll], ids=['poll-timeout', 'status-read-failed'])
def test_an_accepted_load_whose_end_was_not_seen_keeps_its_reservation(monkeypatch, poll):
    """The job may still be landing rows, so an identical retry reports in_progress and sends nothing."""
    calls = []
    g = _job_global(calls, get_job=poll(monkeypatch))
    inst = _instance(g)
    rows = [{'a': 1}]

    with pytest.raises(iinstance_mod.JobUnsettled, match='in_progress'):
        inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert [entry[0] for entry in g.node_state.get('db_hotdata.loads').values()] == ['pending']

    again = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert again.get('in_progress') is True
    assert len(calls) == 1, 'the retry must not append the rows while the first load may still land them'


def test_a_job_that_ended_failed_still_releases_its_reservation():
    """A job the server reports failed landed nothing, so the identical retry is sent."""
    calls = []
    jobs = [{'status': 'failed', 'error_message': 'bad ndjson'}, {'status': 'succeeded', 'row_count': 1}]
    g = _job_global(calls, get_job=lambda _i: jobs.pop(0))
    inst = _instance(g)
    rows = [{'a': 1}]

    with pytest.raises(RuntimeError, match='bad ndjson') as raised:
        inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert not isinstance(raised.value, iinstance_mod.JobUnsettled)
    assert g.node_state.get('db_hotdata.loads') == {}

    out = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert out['row_count'] == 1
    assert len(calls) == 2


def test_a_landed_append_that_cannot_be_recorded_keeps_its_reservation():
    """The rows are in the table, so a failure to record that must not free them for a second append."""
    calls = []
    # Write 1 reserves the payload; write 2 records the finished load, and fails
    g = _job_global(calls, state=_OnePutFails(fail_on=2))
    inst = _instance(g)
    rows = [{'a': 1}]

    with pytest.raises(RuntimeError, match='put failed'):
        inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert [entry[0] for entry in g.node_state.get('db_hotdata.loads').values()] == ['pending']

    again = inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert again.get('in_progress') is True
    assert len(calls) == 1, 'the landed rows must not be appended a second time'


# ---------------------------------------------------------------------------
# get_sql must apply the same guard as get_data and execute
#
# Raised in review: get_sql handed back generated SQL unchecked, so a write verb
# or a semicolon batch came back as a "query" the node's own execute would then
# refuse - and unlike get_data there was no corrective retry. All three paths
# now ask the same question via _validate_generated_sql.
# ---------------------------------------------------------------------------


def test_get_sql_retries_when_the_model_returns_a_write():
    """First answer is a DELETE; the model gets the error fed back and the
    corrected SELECT is what the caller receives.
    """
    g = _loaded_global(max_attempts=3)
    inst = _llm_instance(g, ["DELETE FROM orders WHERE status='refunded'", 'SELECT * FROM orders'])
    out = inst.get_sql({'question': 'clean up the refunds'})
    assert out['sql'] == 'SELECT * FROM orders'
    assert len(inst.asked) == 2, 'the write should have triggered one regeneration'
    assert 'read-only' in inst.asked[1].all_text(), 'the rejection reason must reach the model'


def test_get_sql_refuses_rather_than_returning_unusable_sql():
    """When every attempt is a write, failing is better than handing back SQL
    the node's own execute would refuse - the caller gets a clear reason.
    """
    g = _loaded_global(max_attempts=2)
    inst = _llm_instance(g, ['DROP TABLE orders', 'TRUNCATE orders'])
    with pytest.raises(RuntimeError, match='could not generate acceptable SQL'):
        inst.get_sql({'question': 'wipe it'})


def test_get_sql_rejects_a_semicolon_batch():
    g = _loaded_global(max_attempts=2)
    inst = _llm_instance(g, ['SELECT 1; SELECT 2', 'SELECT 1'])
    assert inst.get_sql({'question': 'two things'})['sql'] == 'SELECT 1'


def test_all_three_sql_paths_share_one_validator():
    """get_data, get_sql and execute must agree on what is acceptable."""
    inst = _instance(_global())
    for sql in ('DELETE FROM t', 'SELECT 1; SELECT 2'):
        _cleaned, invalid = inst._validate_generated_sql(sql)
        assert invalid, f'{sql!r} should be rejected by the shared validator'
    _cleaned, invalid = inst._validate_generated_sql('SELECT 1;')
    assert not invalid, 'a single statement with a trailing semicolon is fine'


# ---------------------------------------------------------------------------
# Dedup must not outlive the database it describes
#
# Seen live during a demo: an identical append was skipped as a duplicate, then
# the follow-up query failed with "table 'default.main.orders' not found". The
# fingerprint had been keyed on schema.table + payload only, so a record from a
# previous database still matched and suppressed the load that would have
# created the table in the current one.
# ---------------------------------------------------------------------------


def _swappable_db_global(calls):
    g = _global()
    g.client = SimpleNamespace(
        create_database=lambda **_kw: {'id': 'db-1', 'default_schema': 'main'},
        create_table=lambda **_kw: {},
        information_schema=lambda **_kw: {'tables': []},
        upload_bytes=lambda *_a, **_k: 'upl-1',
        load_table=lambda **_kw: calls.append(1) or {'row_count': 1},
    )
    _save_database(g, {'id': 'db-1', 'default_schema': 'main'})
    return g


def test_a_new_database_does_not_inherit_the_previous_dedup_records():
    calls = []
    g = _swappable_db_global(calls)
    inst = _instance(g)
    rows = [{'a': 1}]

    inst.load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})
    assert len(calls) == 1

    # the caller's next request is on a different database; the payload has never been loaded there
    _save_database(g, {'id': 'db-2', 'default_schema': 'main'})
    out = _instance(g).load_data({'table': 'orders', 'rows': rows, 'mode': 'append'})

    assert not out.get('deduplicated'), 'a different database must not reuse the old fingerprint'
    assert len(calls) == 2, 'the load must actually run against the new database'


# ---------------------------------------------------------------------------
# Result rows carry their column names
#
# /v1/query and /v1/results answer with `columns` (the names) and `rows` (lists
# of values), never with objects. Everything downstream is written against
# objects, so the names are attached in _run_sql. Before that, every lane
# rendered Python list reprs - "['Reno', 200]" - instead of a table.
# ---------------------------------------------------------------------------


def test_rows_are_named_from_the_columns_beside_them():
    """The live wire shape - `columns` beside positional `rows` - becomes a list of objects."""
    g = _loaded_global()
    g.client = SimpleNamespace(
        query=lambda **_kw: {
            'columns': ['city', 'units'],
            'rows': [['Reno', 200], ['Austin', 120], ['Denver', 80]],
            'row_count': 3,
            'truncated': False,
        }
    )
    out = _instance(g)._run_sql('SELECT city, units FROM main.sales', 100)
    assert out['rows'] == [
        {'city': 'Reno', 'units': 200},
        {'city': 'Austin', 'units': 120},
        {'city': 'Denver', 'units': 80},
    ]


def test_named_rows_render_as_a_markdown_table():
    """The lane output the three bugs were reported against."""
    rows = iinstance_mod._rows_as_objects([['Reno', 200], ['Austin', 120]], ['city', 'units'])
    table = iinstance_mod._rows_to_markdown(rows)
    assert table.splitlines()[0] == '| city | units |'
    assert '| Reno | 200 |' in table
    assert '[' not in table, f'must not fall through to a Python list repr: {table!r}'


def test_a_repeated_column_name_does_not_collapse():
    """A join answers ['city', 'city']; a plain dict would keep only the last value."""
    rows = iinstance_mod._rows_as_objects([['Reno', 'Austin']], ['city', 'city'])
    assert rows == [{'city': 'Reno', 'city_1': 'Austin'}]


def test_an_unnamed_column_still_gets_a_key():
    """An empty or null column name falls back to its position."""
    assert iinstance_mod._rows_as_objects([[1, 2]], ['', None]) == [{'column_1': 1, 'column_2': 2}]


def test_a_row_wider_than_its_header_keeps_the_tail():
    """Dropping a value silently is worse than naming it by position."""
    assert iinstance_mod._rows_as_objects([[1, 2, 3]], ['a']) == [{'a': 1, 'column_2': 2, 'column_3': 3}]


def test_rows_that_are_already_objects_pass_through():
    """Rows that arrive as objects are left exactly as they are."""
    assert iinstance_mod._rows_as_objects([{'a': 1}], ['a']) == [{'a': 1}]


def test_rows_without_columns_are_left_alone():
    """With no names to attach there is nothing to do; rows keep their positions."""
    assert iinstance_mod._rows_as_objects([[1]], None) == [[1]]


def test_information_schema_over_sql_reshapes_named_rows():
    """_schema_via_sql skips any row that is not an object, so unnamed rows
    silently produced an empty schema and the LLM wrote SQL with no columns.
    """
    g = _loaded_global()
    g.client = SimpleNamespace(
        query=lambda **_kw: {
            'columns': ['table_schema', 'table_name', 'column_name', 'data_type'],
            'rows': [['main', 'sales', 'city', 'Utf8'], ['main', 'sales', 'units', 'Int64']],
            'truncated': False,
        }
    )
    tables = _instance(g)._schema_via_sql()
    assert tables == [
        {
            'schema': 'main',
            'table': 'sales',
            'columns': [
                {'name': 'city', 'data_type': 'Utf8'},
                {'name': 'units', 'data_type': 'Int64'},
            ],
        }
    ]


# ---------------------------------------------------------------------------
# Database-scoped reads
# ---------------------------------------------------------------------------


def test_get_result_and_query_run_send_the_database_header():
    """Both endpoints answer 400 without X-Database-Id."""
    c, rec = _client([_Resp(200, {'rows': []}), _Resp(200, {'status': 'succeeded'})])
    c.get_result('res-1', database_id='db-1', offset=0, limit=10)
    c.get_query_run('run-1', 'db-1')
    assert rec.calls[0]['headers']['X-Database-Id'] == 'db-1'
    assert rec.calls[1]['headers']['X-Database-Id'] == 'db-1'


def test_an_unscoped_result_read_sends_no_database_header():
    """The header is omitted rather than sent empty when no id is available."""
    c, rec = _client([_Resp(200, {'rows': []})])
    c.get_result('res-1')
    assert 'X-Database-Id' not in rec.calls[0]['headers']


# ---------------------------------------------------------------------------
# Retry only what a different statement could fix
# ---------------------------------------------------------------------------


def test_get_data_does_not_retry_a_failure_sql_cannot_fix():
    """A bad workspace is 404 on every attempt. Re-asking the model spends another
    LLM call and another round trip to report the same thing.
    """
    calls = {'n': 0}

    def _query(**_kw):
        calls['n'] += 1
        raise client_mod.HotdataError(
            'hotdata: POST /v1/query failed with HTTP 404: {"error": "workspace_not_found"}',
            status_code=404,
        )

    g = _loaded_global(max_attempts=3)
    g.client = SimpleNamespace(information_schema=lambda **_kw: {'tables': []}, query=_query)
    inst = _llm_instance(g, ['SELECT 1', 'SELECT 2', 'SELECT 3'])

    with pytest.raises(client_mod.HotdataError, match='workspace_not_found'):
        inst.get_data({'question': 'x'})
    assert calls['n'] == 1, 'must stop at the first unfixable failure'
    assert len(inst.asked) == 1, 'must not spend a second LLM call'


def test_get_data_does_not_retry_an_auth_failure():
    """A rejected API key is a 401 on every attempt, so it is raised after the first."""
    g = _loaded_global(max_attempts=3)
    g.client = SimpleNamespace(
        information_schema=lambda **_kw: {'tables': []},
        query=lambda **_kw: (_ for _ in ()).throw(
            client_mod.HotdataError('hotdata: HTTP 401: invalid_api_key', status_code=401)
        ),
    )
    inst = _llm_instance(g, ['SELECT 1', 'SELECT 2', 'SELECT 3'])
    with pytest.raises(client_mod.HotdataError, match='invalid_api_key'):
        inst.get_data({'question': 'x'})
    assert len(inst.asked) == 1


def test_get_data_still_retries_a_failed_query_run():
    """A deferred run reports its failure in the poll body, with no HTTP status -
    it is still the statement that failed, so it still earns another turn.
    """
    calls = {'n': 0}

    def _query(**_kw):
        calls['n'] += 1
        if calls['n'] == 1:
            return {'query_run_id': 'run-1'}
        return {'columns': ['a'], 'rows': [[1]], 'truncated': False}

    g = _loaded_global(max_attempts=3)
    g.client = SimpleNamespace(
        information_schema=lambda **_kw: {'tables': []},
        query=_query,
        get_query_run=lambda _i, database_id='': {'status': 'failed', 'error': 'Invalid function'},
    )
    inst = _llm_instance(g, ['SELECT bad(a) FROM t', 'SELECT a FROM t'])
    out = inst.get_data({'question': 'x'})
    assert out['rows'] == [{'a': 1}]
    assert out['attempts'] == 2


def test_a_generated_suffix_cannot_collide_with_a_real_column():
    """For columns ['city', 'city', 'city_1'] the generated name for the second
    `city` must not land on a column the result already has.
    """
    names = iinstance_mod._name_columns(['city', 'city', 'city_1'])
    assert len(set(names)) == 3, f'names collide: {names}'
    rows = iinstance_mod._rows_as_objects([['a', 'b', 'c']], ['city', 'city', 'city_1'])
    assert list(rows[0].values()) == ['a', 'b', 'c'], f'a value was dropped: {rows}'


def test_an_excess_value_cannot_overwrite_a_named_column():
    """A row wider than its header must not park a value on a key the header
    already used - `column_3` is a legal column name.
    """
    rows = iinstance_mod._rows_as_objects([[1, 2, 3]], ['a', 'column_3'])
    assert list(rows[0].values()) == [1, 2, 3], f'a value was dropped: {rows}'


def test_a_400_without_a_query_run_id_is_not_retried():
    """`_run_sql` drives four endpoints. A bad ttl, a malformed limit or a
    missing scoping header all answer 400 with nothing wrong with the SQL, and
    the server mints no run id for them.
    """
    calls = {'n': 0}

    def _query(**_kw):
        calls['n'] += 1
        raise client_mod.HotdataError(
            "hotdata: POST /v1/databases failed with HTTP 400: expires_at 'not-a-ttl' is not an RFC 3339 timestamp",
            status_code=400,
        )

    g = _loaded_global(max_attempts=3)
    g.client = SimpleNamespace(information_schema=lambda **_kw: {'tables': []}, query=_query)
    inst = _llm_instance(g, ['SELECT 1', 'SELECT 2', 'SELECT 3'])

    with pytest.raises(client_mod.HotdataError, match='not an RFC 3339 timestamp'):
        inst.get_data({'question': 'x'})
    assert calls['n'] == 1, 'a request-shaped 400 is identical on every attempt'
    assert len(inst.asked) == 1, 'must not spend a second LLM call'


def test_a_400_with_a_query_run_id_is_retried():
    """The server mints a run id only once it has executed the statement."""
    err = client_mod.HotdataError('boom', status_code=400, query_run_id='qrun-1')
    assert iinstance_mod._is_sql_fixable(err) is True
    assert iinstance_mod._is_sql_fixable(client_mod.HotdataError('boom', status_code=400)) is False


def test_the_client_carries_the_query_run_id_off_an_error_body():
    """A statement failure comes back as 400 with the run id beside the error."""
    c, _rec = _client(
        [_Resp(400, {'error': {'code': 'BAD_REQUEST', 'message': "table 'x' not found"}, 'query_run_id': 'qrun-9'})]
    )
    with pytest.raises(client_mod.HotdataError) as excinfo:
        c.query(sql='SELECT * FROM x', database_id='db-1')
    assert excinfo.value.query_run_id == 'qrun-9'
    assert iinstance_mod._is_sql_fixable(excinfo.value) is True


def test_the_client_leaves_the_run_id_empty_when_the_body_has_none():
    """A request-shaped 400 carries no run id, and is classified as not fixable."""
    c, _rec = _client(
        [_Resp(400, {'error': {'code': 'BAD_REQUEST', 'message': 'async_after_ms must be at least 1000'}})]
    )
    with pytest.raises(client_mod.HotdataError) as excinfo:
        c.query(sql='SELECT 1', database_id='db-1')
    assert excinfo.value.query_run_id == ''
    assert iinstance_mod._is_sql_fixable(excinfo.value) is False


def test_get_result_keeps_its_positional_arguments():
    """``get_result(result_id, offset, limit)`` predates database scoping. The new
    parameter is keyword-only, so an old positional call cannot send its offset
    as the X-Database-Id header.
    """
    c, rec = _client([_Resp(200, {'rows': []})])
    c.get_result('res-1', 5, 10)
    assert rec.calls[0]['params'] == {'offset': 5, 'limit': 10}
    assert 'X-Database-Id' not in rec.calls[0]['headers']
    with pytest.raises(TypeError):
        c.get_result('res-1', 5, 10, 'db-1')


def test_a_cancelled_run_is_not_treated_as_a_statement_failure():
    """A rewritten query cannot un-cancel a run, so it must not earn a retry."""
    calls = {'n': 0}

    def _query(**_kw):
        calls['n'] += 1
        return {'query_run_id': 'run-1'}

    g = _loaded_global(max_attempts=3)
    g.client = SimpleNamespace(
        information_schema=lambda **_kw: {'tables': []},
        query=_query,
        get_query_run=lambda _i, database_id='': {'status': 'cancelled'},
    )
    inst = _llm_instance(g, ['SELECT 1', 'SELECT 2', 'SELECT 3'])
    with pytest.raises(RuntimeError, match='cancelled') as excinfo:
        inst.get_data({'question': 'x'})
    assert not isinstance(excinfo.value, iinstance_mod.SqlStatementError)
    assert calls['n'] == 1
    assert len(inst.asked) == 1


def test_a_pipe_in_a_column_name_does_not_split_the_header():
    """``SELECT total AS "a|b"`` is a legal alias. Unreachable while rows were
    never objects; reachable now that the header is built from real names.
    """
    table = iinstance_mod._rows_to_markdown([{'a|b': 1}])
    header, divider, body = table.splitlines()
    assert header == '| a\\|b |'
    assert divider == '| --- |'
    assert body == '| 1 |'


def test_a_null_renders_as_an_empty_cell():
    """SQL NULL arrives as None; the Python word must not reach the reader."""
    table = iinstance_mod._rows_to_markdown([{'city': 'Reno', 'units': None}])
    assert table.splitlines()[2] == '| Reno |  |'
    assert 'None' not in table


def test_a_row_narrower_than_its_header_omits_the_missing_keys():
    """No nulls are invented for values the server never sent."""
    assert iinstance_mod._rows_as_objects([[1]], ['a', 'b']) == [{'a': 1}]


def test_the_config_schema_advertises_the_floor_the_node_enforces():
    """The form must not accept a value the node silently overrides, and neither
    may drift from what the API accepts.
    """
    from .framework.discovery import _parse_service_json

    services = _parse_service_json(str(_NODE_DIR / 'services.json'))
    field = services['propertyDefinitions']['hotdata.async_after_ms']
    # 1000 is the API's floor: anything lower is answered with 400
    # "async_after_ms must be at least 1000". The resolver enforces the
    # schema, so the node no longer clamps.
    assert field['minimum'] == 1000
    assert field['default'] >= field['minimum']


def test_a_self_join_keeps_every_value():
    """The shape the live API returns for ``SELECT * FROM sales a JOIN sales b``:
    every name twice. This is how repeated names are actually reached - the
    planner rejects a bare ``SELECT city, city``.
    """
    rows = iinstance_mod._rows_as_objects([['Reno', 200, 'Reno', 200]], ['city', 'units', 'city', 'units'])
    assert rows == [{'city': 'Reno', 'units': 200, 'city_1': 'Reno', 'units_1': 200}]


def test_a_failed_run_feeds_the_real_reason_back_to_the_model():
    """The live poll body reports the cause as ``error_message``. Reading only
    ``error``/``message`` fell through to the status, so the corrective attempt
    was handed "failed" and rewrote blind.
    """
    calls = {'n': 0}

    def _query(**_kw):
        calls['n'] += 1
        if calls['n'] == 1:
            return {'query_run_id': 'run-1'}
        return {'columns': ['a'], 'rows': [[1]], 'truncated': False}

    g = _loaded_global(max_attempts=3)
    g.client = SimpleNamespace(
        information_schema=lambda **_kw: {'tables': []},
        query=_query,
        get_query_run=lambda _i, database_id='': {
            'status': 'failed',
            'error_message': 'query execution failed: Arrow error: Divide by zero error',
        },
    )
    inst = _llm_instance(g, ['SELECT 1 / 0 FROM t', 'SELECT 1 FROM t'])
    out = inst.get_data({'question': 'x'})
    assert out['attempts'] == 2
    assert 'Divide by zero' in inst.asked[1].all_text(), 'the model must see why the first statement failed'


def test_run_failure_text_reads_every_shape_the_api_uses():
    """``error_message`` first, then ``error`` as text or object, then ``message``, then the fallback."""
    text = iinstance_mod._run_failure_text
    assert text({'error_message': 'boom'}, 'failed') == 'boom'
    assert text({'error': 'boom'}, 'failed') == 'boom'
    assert text({'error': {'code': 'BAD_REQUEST', 'message': 'boom'}}, 'failed') == 'boom'
    assert text({'message': 'boom'}, 'failed') == 'boom'
    assert text({'status': 'failed'}, 'failed') == 'failed'


# ---------------------------------------------------------------------------
# Review follow-ups, read against https://www.hotdata.dev/openapi.yaml
# ---------------------------------------------------------------------------


def _bounded_poll(body, most=3):
    """A get_query_run stub that fails the test if it is polled past `most`.

    `time.sleep` is a no-op under test, so a status the poll loop does not
    recognise would otherwise spin for the whole of job_timeout_secs.
    """
    seen = {'n': 0}

    def _poll(_i, database_id=''):
        """Return the same body, a bounded number of times."""
        seen['n'] += 1
        assert seen['n'] <= most, 'the poll loop did not treat this status as terminal'
        return body

    return _poll


def test_a_truncated_result_is_read_only_after_its_run_succeeds():
    """A truncated body always carries a result_id, so the old `result_id is None`
    test never waited for it - and that id is issued while the save is still in
    flight. The read must follow the run.
    """
    events = []
    polls = [{'status': 'running'}, {'status': 'succeeded', 'result_id': 'res-from-run'}]

    def _get_query_run(_i, database_id=''):
        """Record the poll, then answer with the next queued run body."""
        events.append('poll')
        return polls.pop(0)

    def _get_result(result_id, database_id='', offset=0, limit=None):
        """Record which result id was read, and when."""
        events.append(f'read:{result_id}')
        return {'status': 'ready', 'columns': ['n'], 'rows': [[1], [2]]}

    g = _loaded_global()
    g.client = SimpleNamespace(
        query=lambda **_kw: {
            'query_run_id': 'run-1',
            'result_id': 'res-from-body',
            'truncated': True,
            'columns': ['n'],
            'rows': [[1]],
        },
        get_query_run=_get_query_run,
        get_result=_get_result,
    )
    out = _instance(g)._run_sql('SELECT n FROM big', 2)
    assert events == ['poll', 'poll', 'read:res-from-run'], events
    assert out['rows'] == [{'n': 1}, {'n': 2}]


def test_a_result_that_is_not_ready_raises_instead_of_reading_as_empty():
    """202 {status, result_id} carries no rows. It means "not ready", and must
    never come back as a query that matched nothing.
    """
    for state in ('processing', 'pending'):
        c, _rec = _client([_Resp(202, {'status': state, 'result_id': 'res-1'}, headers={'Retry-After': '1'})])
        with pytest.raises(client_mod.HotdataError, match='not ready') as excinfo:
            c.get_result('res-1', database_id='db-1')
        assert excinfo.value.status_code == 202
        assert iinstance_mod._is_sql_fixable(excinfo.value) is False


def test_a_ready_result_with_no_rows_is_still_an_empty_result():
    """The guard keys on the not-ready status, so a genuinely empty result passes."""
    c, _rec = _client([_Resp(200, {'status': 'ready', 'columns': ['n'], 'rows': []})])
    assert c.get_result('res-1', database_id='db-1')['rows'] == []


def test_an_interrupted_run_ends_the_poll_at_once():
    """`interrupted` is a documented terminal status. Unknown to the poll loop, it
    read as "still running" and was polled until job_timeout_secs ran out, then
    reported as a timeout that never happened.
    """
    g = _loaded_global(job_timeout_secs=300)
    g.client = SimpleNamespace(
        query=lambda **_kw: {'query_run_id': 'run-1'},
        # One poll per run, and the statement is run twice: see the re-run tests.
        get_query_run=_bounded_poll({'status': 'interrupted'}, most=2),
    )
    with pytest.raises(RuntimeError, match='interrupted') as excinfo:
        _instance(g)._run_sql('SELECT a FROM t', 10)
    assert not isinstance(excinfo.value, iinstance_mod.SqlStatementError)
    assert 'did not finish within' not in str(excinfo.value)


def test_an_interrupted_run_is_not_handed_to_the_model_to_rewrite():
    """A rewritten statement cannot un-interrupt a run, so it must not cost an
    LLM turn.
    """
    g = _loaded_global(max_attempts=3)
    g.client = SimpleNamespace(
        information_schema=lambda **_kw: {'tables': []},
        query=lambda **_kw: {'query_run_id': 'run-1'},
        get_query_run=_bounded_poll({'status': 'interrupted'}),
    )
    inst = _llm_instance(g, ['SELECT 1', 'SELECT 2', 'SELECT 3'])
    with pytest.raises(RuntimeError, match='interrupted'):
        inst.get_data({'question': 'x'})
    assert len(inst.asked) == 1


def test_the_query_run_id_is_read_from_inside_the_error_object_too():
    """The documented error body is {"error": {code, message}}. The live API puts
    the run id beside `error`; were it to move inside, every retry would stop.
    """
    c, _rec = _client(
        [_Resp(400, {'error': {'code': 'BAD_REQUEST', 'message': "table 'x' not found", 'query_run_id': 'qrun-7'}})]
    )
    with pytest.raises(client_mod.HotdataError) as excinfo:
        c.query(sql='SELECT * FROM x', database_id='db-1')
    assert excinfo.value.query_run_id == 'qrun-7'
    assert iinstance_mod._is_sql_fixable(excinfo.value) is True


# ---------------------------------------------------------------------------
# `interrupted` is "terminal, and safe to retry" - so it is retried, once
# ---------------------------------------------------------------------------


def _interrupting_client(outcomes, seen):
    """A client whose Nth query starts a run that ends as `outcomes[N]`.

    `seen` collects the SQL of every query, so a test can assert both how many
    times the statement ran and that it was the same statement each time.
    """

    def _query(**kw):
        """Start the next run and remember the SQL it was given."""
        seen.append(kw['sql'])
        return {'query_run_id': f'run-{len(seen)}'}

    def _get_query_run(run_id, database_id=''):
        """End each run the way `outcomes` says, bounded so a loop fails the test."""
        index = int(run_id.split('-')[1]) - 1
        assert index < len(outcomes), f'the statement was run {index + 1} times'
        return outcomes[index]

    return SimpleNamespace(
        information_schema=lambda **_kw: {'tables': []},
        query=_query,
        get_query_run=_get_query_run,
        get_result=lambda _i, database_id='', offset=0, limit=None: {'columns': ['a'], 'rows': [[1]]},
    )


def test_an_interrupted_run_is_run_again_with_the_same_sql():
    """The contract's answer to `interrupted` is to run the query again. Without
    it the caller loses a whole tool call because Hotdata replaced a server.
    """
    seen = []
    g = _loaded_global()
    g.client = _interrupting_client([{'status': 'interrupted'}, {'status': 'succeeded', 'result_id': 'res-2'}], seen)
    out = _instance(g)._run_sql('SELECT a FROM t', 10)
    assert out['rows'] == [{'a': 1}]
    assert seen == ['SELECT a FROM t', 'SELECT a FROM t'], 'the same statement, run twice'


def test_the_re_run_costs_no_llm_turn():
    """It is the same SQL again, so the model is not asked for a new one."""
    seen = []
    g = _loaded_global(max_attempts=3)
    g.client = _interrupting_client([{'status': 'interrupted'}, {'status': 'succeeded', 'result_id': 'res-2'}], seen)
    inst = _llm_instance(g, ['SELECT a FROM t', 'SELECT 2', 'SELECT 3'])
    out = inst.get_data({'question': 'x'})
    assert out['rows'] == [{'a': 1}]
    assert out['attempts'] == 1
    assert len(inst.asked) == 1
    assert len(seen) == 2


def test_a_run_interrupted_twice_gives_up_after_the_second_attempt():
    """Bounded at one re-run, so a run that is interrupted every time still ends."""
    seen = []
    g = _loaded_global()
    g.client = _interrupting_client([{'status': 'interrupted'}, {'status': 'interrupted'}], seen)
    with pytest.raises(iinstance_mod.RunInterrupted, match='interrupted'):
        _instance(g)._run_sql('SELECT a FROM t', 10)
    assert len(seen) == 2, 'one re-run, no more'


def test_only_an_interrupted_run_is_run_again():
    """The spec says "safe to retry" of `interrupted` alone. A cancelled run and a
    failed statement are each raised after a single attempt.
    """
    for ending in ({'status': 'cancelled'}, {'status': 'failed', 'error_message': 'boom'}):
        seen = []
        g = _loaded_global()
        g.client = _interrupting_client([ending], seen)
        with pytest.raises(RuntimeError) as excinfo:
            _instance(g)._run_sql('SELECT a FROM t', 10)
        assert not isinstance(excinfo.value, iinstance_mod.RunInterrupted)
        assert len(seen) == 1, ending


# ---------------------------------------------------------------------------
# A run that names no result saved nothing
# ---------------------------------------------------------------------------


def test_a_run_that_saved_nothing_returns_the_preview_rows():
    """The spec: "A run carrying no `result_id` saved nothing". So the id the query
    answered with names a result that was never saved. The statement did succeed,
    and the truncated response brought a preview with it - the only copy there is.
    """
    read = []
    g = _loaded_global()
    g.client = SimpleNamespace(
        query=lambda **_kw: {
            'query_run_id': 'run-1',
            'result_id': 'res-from-body',
            'truncated': True,
            'columns': ['n'],
            'rows': [[1], [2], [3]],
        },
        get_query_run=_bounded_poll({'status': 'succeeded', 'warning_message': 'result store unavailable'}),
        get_result=lambda result_id, **_kw: read.append(result_id) or {'columns': ['n'], 'rows': []},
    )
    out = _instance(g)._run_sql('SELECT n FROM big', 2)
    assert read == [], 'an id that was never saved must not be read'
    assert out['rows'] == [{'n': 1}, {'n': 2}], 'the preview, cut to the limit'
    assert 'result_id' not in out, 'nothing was saved, so there is no id to offer'


def test_a_deferred_run_that_saved_nothing_raises_with_the_servers_reason():
    """With nothing inline either there are no rows to give, and saying so beats
    reporting that the query matched nothing.
    """
    g = _loaded_global()
    g.client = SimpleNamespace(
        query=lambda **_kw: {'query_run_id': 'run-1'},
        get_query_run=_bounded_poll({'status': 'succeeded', 'warning_message': 'result store unavailable'}),
    )
    with pytest.raises(RuntimeError, match='result store unavailable'):
        _instance(g)._run_sql('SELECT a FROM t', 10)


# ---------------------------------------------------------------------------
# The run is finished when its status says so, not when it names a result
# ---------------------------------------------------------------------------


def test_a_run_is_not_finished_just_because_it_names_a_result():
    """`running` covers "still executing, or still being saved". A result_id on a
    run that is still running names a result that is not ready; returning on it
    hands back an id that answers 202, which fails the whole question.
    """
    events = []
    polls = [{'status': 'running', 'result_id': 'res-early'}, {'status': 'succeeded', 'result_id': 'res-1'}]

    def _get_query_run(_i, database_id=''):
        """Record the poll, then answer with the next queued run body."""
        events.append('poll')
        return polls.pop(0)

    g = _loaded_global()
    g.client = SimpleNamespace(
        query=lambda **_kw: {'query_run_id': 'run-1', 'result_id': 'res-early', 'truncated': True, 'rows': [[0]]},
        get_query_run=_get_query_run,
        get_result=lambda result_id, **_kw: events.append(f'read:{result_id}') or {'columns': ['a'], 'rows': [[1]]},
    )
    _instance(g)._run_sql('SELECT a FROM big', 10)
    assert events == ['poll', 'poll', 'read:res-1'], events


def test_a_failed_run_behind_a_truncated_preview_is_still_a_statement_failure():
    """The preview is streamed before the statement finishes, so it can fail on a
    later row. Live, 2026-09-21: an 8M-row query whose last row divides by zero
    answered 200 truncated with 10,000 rows, and its run then ended failed. A
    rewritten statement fixes that, so it must still earn the model a turn.
    """
    calls = {'n': 0}

    def _query(**_kw):
        """Truncated preview first; a plain small result once the SQL is rewritten."""
        calls['n'] += 1
        if calls['n'] == 1:
            return {'query_run_id': 'run-1', 'result_id': 'res-1', 'truncated': True, 'columns': ['n'], 'rows': [[1]]}
        return {'columns': ['n'], 'rows': [[1]], 'truncated': False}

    g = _loaded_global(max_attempts=3)
    g.client = SimpleNamespace(
        information_schema=lambda **_kw: {'tables': []},
        query=_query,
        get_query_run=_bounded_poll(
            {'status': 'failed', 'error_message': 'query execution failed: Arrow error: Divide by zero error'}
        ),
    )
    inst = _llm_instance(g, ['SELECT 1 / (8000000 - n) FROM big', 'SELECT n FROM big'])
    out = inst.get_data({'question': 'x'})
    assert out['attempts'] == 2
    assert 'Divide by zero' in inst.asked[1].all_text(), 'the model must see why the first statement failed'


def test_a_connection_naming_its_ca_refuses_a_public_certificate_with_the_sentence(monkeypatch, tmp_path):
    """The API client trusts only the connection's CA (and the operator's): a public certificate is refused, in words."""
    from ._operator_ca import private_ca, public_stand_in_server
    from ._real_utils import real_utils

    no_operator_ca(monkeypatch)
    url, server = public_stand_in_server(monkeypatch, tmp_path)
    try:
        g = _begun(server=_server(customEndpoint=url, caCertificate=private_ca('Hotdata connection CA')))
        try:
            with pytest.raises(httpx.ConnectError) as refused:
                g.client.http.get('/')
            assert str(refused.value) == real_utils('outbound').PINNED_REFUSAL
        finally:
            g.endGlobal()
        # Naming no CA, the usual roots stand and the public certificate is reached
        g = _begun(server=_server(customEndpoint=url))
        try:
            assert g.client.http.get('/').status_code == 200
        finally:
            g.endGlobal()
    finally:
        server.shutdown()


@pytest.mark.full
def test_a_client_call_on_a_pinned_connection_keeps_the_refusals_sentence_and_does_not_retry(monkeypatch, tmp_path):
    """Through a Hotdata call, as the node makes it: the refusal reaches the error in its own words, at once."""
    # Failing first: the client retried the refusal until its budget ran out, then said only that Hotdata could not
    # be reached, so the instruction to clear the CA field was lost
    from ._operator_ca import private_ca, public_stand_in_server
    from ._real_utils import real_utils

    no_operator_ca(monkeypatch)
    url, server = public_stand_in_server(monkeypatch, tmp_path)
    try:
        g = _begun(server=_server(customEndpoint=url, caCertificate=private_ca('Hotdata connection CA')))
        try:
            g.client.retry_budget_s = 3.0
            started = time.monotonic()
            with pytest.raises(Exception) as refused:
                g.client.information_schema('conn-1')
            assert type(refused.value).__name__ == 'HotdataError'
            assert real_utils('outbound').PINNED_REFUSAL in str(refused.value)
            assert time.monotonic() - started < 2.0
        finally:
            g.endGlobal()
    finally:
        server.shutdown()
