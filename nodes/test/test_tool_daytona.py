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

"""Unit tests for tool_daytona (no network).

Covers the helpers, tool-method validation, and the caller's sandbox: kept by
id in the caller's node state, found again by later requests, recreated when
Daytona has deleted it, held for one request, never on the shared IGlobal.
"""

from __future__ import annotations

import contextlib
import copy
import importlib
import importlib.util
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# Bootstrap: when run under a bare interpreter that lacks the engine runtime
# (rocketlib, ai.common, the daytona SDK), inject lightweight stubs ONLY for
# modules that are not already present, import the module under test, then
# REMOVE the stubs we added so they never leak into the shared pytest session
# (see test_tool_tavily.py for the full rationale).
#
# depends is different: the node tests always hold the real module (it is
# pinned in _sys_modules_watch.py), and IGlobal.py calls depends() as it loads,
# which would install the daytona SDK. Its requirements do not resolve with the
# engine's packages, so that install would also give this process a folder of
# its own, first on sys.path, for every later test. While the node loads,
# depends() does nothing and nodes/src is on sys.path; both are undone after.
# ---------------------------------------------------------------------------

_NODES_SRC = Path(__file__).resolve().parents[1] / 'src'
_NODE_DIR = _NODES_SRC / 'nodes' / 'tool_daytona'
_LINT_SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'lint-node-code.py'


class _StubDaytonaError(Exception):
    """Real exception class so IInstance's except clauses catch it under the stub."""


class _StubDaytonaNotFoundError(_StubDaytonaError):
    """Mirror of the SDK hierarchy: NotFound subclasses DaytonaError."""


def _build_import_stubs():
    """Return {module_name: stub} for the deps needed only to import the module."""
    rocketlib = MagicMock()
    rocketlib.IInstanceBase = object
    rocketlib.IGlobalBase = object
    rocketlib.tool_function = lambda **kwargs: lambda f: f
    rocketlib.debug = lambda *a, **kw: None
    rocketlib.error = lambda *a, **kw: None
    rocketlib.warning = lambda *a, **kw: None
    rocketlib.OPEN_MODE = MagicMock()

    ai_common_utils = MagicMock()
    ai_common_utils.normalize_tool_input = lambda args, **kw: args if isinstance(args, dict) else {}

    daytona = MagicMock()
    daytona.DaytonaError = _StubDaytonaError
    daytona.DaytonaNotFoundError = _StubDaytonaNotFoundError
    daytona.Daytona = MagicMock()
    daytona.DaytonaConfig = MagicMock()
    daytona.CreateSandboxFromSnapshotParams = MagicMock()

    return {
        'rocketlib': rocketlib,
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.utils': ai_common_utils,
        'ai.common.config': MagicMock(),
        'daytona': daytona,
        'daytona.code_toolbox': MagicMock(),
        'daytona.code_toolbox.sandbox_js_code_toolbox': MagicMock(),
        'daytona.code_toolbox.sandbox_python_code_toolbox': MagicMock(),
        'daytona.code_toolbox.sandbox_ts_code_toolbox': MagicMock(),
    }


_added_stubs = []
for _name, _stub in _build_import_stubs().items():
    if _name not in sys.modules:
        sys.modules[_name] = _stub
        _added_stubs.append(_name)

with pytest.MonkeyPatch.context() as _loading:
    _loading.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda _requirements: None))
    _loading.syspath_prepend(str(_NODES_SRC))
    mod = importlib.import_module('nodes.tool_daytona.IInstance')
    glb_mod = importlib.import_module('nodes.tool_daytona.IGlobal')

for _name in _added_stubs:
    sys.modules.pop(_name, None)


# ---------------------------------------------------------------------------
# Fakes: the Daytona SDK and the caller's node state
# ---------------------------------------------------------------------------


class _FakeResponse:
    """A Daytona execution response."""

    def __init__(self, result='', exit_code=0):
        self.result = result
        self.exit_code = exit_code


class _FakeProcess:
    """A sandbox's process API: records each command; a gone sandbox answers not found."""

    def __init__(self, sandbox, response=None, raise_error=None):
        self._sandbox = sandbox
        self._response = response or _FakeResponse()
        self._raise = raise_error
        self.calls = []

    def exec(self, command, **kwargs):
        """Run one command, or fail as the SDK does on a deleted sandbox."""
        self.calls.append(('exec', command, kwargs))
        if self._sandbox.state != 'started':
            raise mod.DaytonaNotFoundError(f'sandbox {self._sandbox.id} not found')
        if self._raise:
            raise self._raise
        return self._response


class _FakeFs:
    """A sandbox's file API."""

    def __init__(self):
        self.files = {}

    def upload_file(self, content, path):
        """Store one file."""
        self.files[path] = bytes(content)

    def download_file(self, path):
        """Read one file, not found when it is missing."""
        if path not in self.files:
            raise mod.DaytonaNotFoundError(f'404: {path}')
        return self.files[path]


class _FakeSandbox:
    """A Daytona sandbox: its id, its state and the work done in it."""

    def __init__(self, sid='sb-1', *, state='started', response=None, raise_error=None):
        self.id = sid
        self.state = state
        self.process = _FakeProcess(self, response, raise_error)
        self.fs = _FakeFs()
        self.deleted = 0

    def delete(self):
        """Delete it, as Daytona does after auto-stop."""
        self.deleted += 1
        self.state = 'destroyed'


class _FakeClient:
    """daytona.Daytona: creates the queued sandboxes in order and finds a sandbox by id while it exists."""

    def __init__(self, *sandboxes, on_create=None):
        self.queue = list(sandboxes)
        self.created = []
        self.got = []
        self.known = {}
        self.on_create = on_create

    def add(self, sandbox):
        """Make a sandbox Daytona knows without this client creating it (another request's)."""
        self.known[sandbox.id] = sandbox
        return sandbox

    def create(self, params):
        """Create the next queued sandbox."""
        sandbox = self.add(self.queue.pop(0))
        self.created.append(sandbox)
        if self.on_create is not None:
            self.on_create(sandbox)
        return sandbox

    def get(self, sid):
        """The sandbox by id; not found once it is deleted or never existed."""
        self.got.append(sid)
        sandbox = self.known.get(sid)
        if sandbox is None or sandbox.state == 'destroyed':
            raise mod.DaytonaNotFoundError(f'sandbox {sid} not found')
        return sandbox


class _FakeToolbox:
    """The SDK's code toolbox: builds the command run_code sends."""

    def __init__(self, language):
        self.language = language

    def get_run_command(self, code, params=None):
        """The command for ``code`` in this toolbox's language."""
        return f'{self.language}<{code}>'


class _FakeState:
    """One caller's node state (``self.state``): JSON values, the ttl each was written with, and a lock per key.

    The ttl is recorded, not enforced: nothing here expires, so a test checks the ttl the node writes.
    """

    def __init__(self):
        self.values = {}
        self.ttls = {}
        self._locks = {}
        self._guard = threading.Lock()

    def get(self, key, default=None):
        """The stored value, a fresh copy as the server returns it."""
        raw = self.values.get(key)
        return default if raw is None else json.loads(raw)

    def put(self, key, value, ttl=None):
        """Store a value and the ttl it was written with."""
        self.values[key] = json.dumps(value)
        self.ttls[key] = ttl

    def delete(self, key):
        """Remove a value."""
        return self.values.pop(key, None) is not None

    @contextlib.contextmanager
    def lock(self, key, timeout=10.0):
        """Serialize a read-modify-write of one key."""
        with self._guard:
            held = self._locks.setdefault(key, threading.RLock())
        with held:
            yield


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


_CFG = {'snapshot': '', 'language': 'python', 'auto_stop_minutes': 5}

#: The node's Daytona connection in these tests: a key on Daytona's cloud API, no region
_CONNECTION = {'apikey': 'dtn-key'}

#: What beginGlobal leaves on the IGlobal: the configuration's client, shape and name, nothing of a caller
_GLOBAL_ATTRS = {'config', 'client', 'snapshot', 'language', 'auto_stop_minutes', 'toolbox', 'area'}


def _begin(monkeypatch, client, connection=_CONNECTION, **cfg):
    """An IGlobal after beginGlobal over ``cfg`` on ``connection`` (None: the server has none), its client the fake one."""
    from rocketlib.testing.credentials import StandInServer

    served = StandInServer({} if connection is None else {'daytona': connection})
    monkeypatch.setattr(glb_mod, 'Daytona', lambda config: client)
    monkeypatch.setattr(glb_mod, 'DaytonaConfig', lambda **kwargs: kwargs)
    monkeypatch.setattr(
        glb_mod,
        '_TOOLBOXES',
        {name: (lambda n=name: _FakeToolbox(n)) for name in ('python', 'javascript', 'typescript')},
    )
    glb = type('_Global', (glb_mod.IGlobal,), {'config': None, 'server': served})()
    glb.config = SimpleNamespace(**{**_CFG, **cfg})
    glb.beginGlobal()
    return glb


def _instance(glb, state, *, user='alice', exec_timeout_secs=120, max_output_chars=1000):
    """One request's instance for ``user``, with that caller's state, begun as the engine begins it."""
    cls = type('_Instance', (mod.IInstance,), {'state': None, 'caller': None, 'settings': None})
    inst = cls()
    inst.IGlobal = glb
    inst.state = state
    inst.caller = SimpleNamespace(userId=user, orgId='org', controlId='')
    inst.settings = SimpleNamespace(exec_timeout_secs=exec_timeout_secs, max_output_chars=max_output_chars)
    inst.beginInstance()
    return inst


def _key(glb):
    """The state key a caller's sandbox of ``glb``'s configuration is kept under."""
    return f'tool_daytona.sandbox.{glb.area}'


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_truncate_below_cap_passes_through():
    text, truncated = mod._truncate('short', 100)
    assert text == 'short'
    assert truncated is False


def test_truncate_above_cap_cuts_and_flags():
    text, truncated = mod._truncate('x' * 150, 100)
    assert len(text) == 100
    assert truncated is True


def test_truncate_none_is_empty():
    text, truncated = mod._truncate(None, 100)
    assert text == ''
    assert truncated is False


def test_exec_result_coerces_bad_exit_code():
    shaped = mod._exec_result(_FakeResponse(result='ok', exit_code='not-an-int'), 100)
    assert shaped == {'exit_code': -1, 'output': 'ok', 'truncated': False}


# ---------------------------------------------------------------------------
# Tool-method validation: no sandbox call may happen on invalid input
# ---------------------------------------------------------------------------


def test_run_code_rejects_empty_code_without_touching_sandbox(monkeypatch):
    client, state = _FakeClient(_FakeSandbox()), _FakeState()
    inst = _instance(_begin(monkeypatch, client), state)
    with pytest.raises(ValueError):
        inst.run_code({'code': '   '})
    assert client.created == [] and state.values == {}


def test_run_command_rejects_non_string_cwd_without_touching_sandbox(monkeypatch):
    client, state = _FakeClient(_FakeSandbox()), _FakeState()
    inst = _instance(_begin(monkeypatch, client), state)
    with pytest.raises(ValueError):
        inst.run_command({'command': 'ls', 'cwd': 42})
    assert client.created == [] and state.values == {}


def test_run_command_passes_timeout_and_strips_cwd(monkeypatch):
    sandbox = _FakeSandbox(response=_FakeResponse(result='done', exit_code=0))
    inst = _instance(_begin(monkeypatch, _FakeClient(sandbox)), _FakeState(), exec_timeout_secs=7)
    out = inst.run_command({'command': 'ls', 'cwd': '  /app  '})
    assert out == {'exit_code': 0, 'output': 'done', 'truncated': False}
    _, _, kwargs = sandbox.process.calls[0]
    assert kwargs == {'timeout': 7, 'cwd': '/app'}


def test_run_code_runs_the_configured_languages_command(monkeypatch):
    """run_code sends the configured language's command, on a new sandbox and on one found again by id."""
    # Step 1: the first request creates the caller's sandbox and runs JavaScript in it
    sandbox, state = _FakeSandbox('sb-1', response=_FakeResponse(result='3', exit_code=0)), _FakeState()
    client = _FakeClient(sandbox, _FakeSandbox('sb-unused'))
    glb = _begin(monkeypatch, client, language='javascript')
    first = _instance(glb, state, exec_timeout_secs=9)
    assert first.run_code({'code': 'console.log(3)'}) == {'exit_code': 0, 'output': '3', 'truncated': False}
    first.endInstance()

    # Step 2: the caller's next request reconnects by the saved id and creates nothing. A sandbox
    # found again by id carries the SDK's Python builder whatever its language, so this command
    # too must come from the configured language's toolbox
    second = _instance(glb, state, exec_timeout_secs=9)
    assert second.run_code({'code': 'console.log(4)'}) == {'exit_code': 0, 'output': '3', 'truncated': False}
    assert [created.id for created in client.created] == ['sb-1'] and client.got == ['sb-1']

    # Step 3: both requests sent the JavaScript command to the one sandbox
    assert sandbox.process.calls == [
        ('exec', 'javascript<console.log(3)>', {'timeout': 9}),
        ('exec', 'javascript<console.log(4)>', {'timeout': 9}),
    ]


def test_run_code_returns_error_dict_on_daytona_error(monkeypatch):
    sandbox = _FakeSandbox(raise_error=mod.DaytonaError('boom'))
    inst = _instance(_begin(monkeypatch, _FakeClient(sandbox)), _FakeState())
    out = inst.run_code({'code': 'print(1)'})
    assert out['error'] == 'boom'
    assert out['exit_code'] == -1


def test_an_sdk_error_quoting_a_url_with_a_login_never_shows_the_login(monkeypatch):
    """Failing first: an SDK error that quotes the API URL whole (a parse failure) carried its login to the result."""
    said = 'Failed to parse: https://url-user-not-shown:url-password-not-shown@daytona.example/api'
    sandbox = _FakeSandbox(raise_error=mod.DaytonaError(said))
    inst = _instance(_begin(monkeypatch, _FakeClient(sandbox)), _FakeState())
    out = inst.run_code({'code': 'print(1)'})
    assert 'url-password-not-shown' not in out['error'] and 'url-user-not-shown' not in out['error'], out['error']
    assert out['error'] == 'Failed to parse: https://daytona.example/api'


def test_an_sdk_error_quoting_a_password_that_holds_an_at_shows_none_of_it(monkeypatch):
    """Failing first: the login was cut at the first @, so a password holding one showed its tail."""
    said = 'Failed to parse: https://url-user:pass@word-tail-not-shown@daytona.example/api'
    sandbox = _FakeSandbox(raise_error=mod.DaytonaError(said))
    inst = _instance(_begin(monkeypatch, _FakeClient(sandbox)), _FakeState())
    out = inst.run_code({'code': 'print(1)'})
    assert 'word-tail-not-shown' not in out['error'], out['error']
    assert out['error'] == 'Failed to parse: https://daytona.example/api'


def test_run_code_truncates_long_output(monkeypatch):
    sandbox = _FakeSandbox(response=_FakeResponse(result='y' * 5000, exit_code=0))
    inst = _instance(_begin(monkeypatch, _FakeClient(sandbox)), _FakeState(), max_output_chars=1000)
    out = inst.run_code({'code': 'print(1)'})
    assert len(out['output']) == 1000
    assert out['truncated'] is True


# ---------------------------------------------------------------------------
# Expired-sandbox recovery within a request
# ---------------------------------------------------------------------------


def test_run_code_recreates_sandbox_once_on_not_found(monkeypatch):
    # Step 1: a request holding its sandbox, which Daytona then deletes after the idle stop
    dead = _FakeSandbox('sb-1')
    fresh = _FakeSandbox('sb-2', response=_FakeResponse(result='recovered', exit_code=0))
    client, state = _FakeClient(dead, fresh), _FakeState()
    glb = _begin(monkeypatch, client)
    inst = _instance(glb, state)
    inst.run_command({'command': 'true'})
    dead.state = 'destroyed'

    # Step 2: the next call recreates it once and saves the new id
    out = inst.run_code({'code': 'print(1)'})
    assert out == {'exit_code': 0, 'output': 'recovered', 'truncated': False}
    assert client.created == [dead, fresh] and state.get(_key(glb)) == 'sb-2'


def test_run_code_gives_up_after_one_recreate(monkeypatch):
    dead = _FakeSandbox('sb-1')
    also_dead = _FakeSandbox('sb-2', raise_error=mod.DaytonaNotFoundError('still gone'))
    client = _FakeClient(dead, also_dead)
    inst = _instance(_begin(monkeypatch, client), _FakeState())
    inst.run_command({'command': 'true'})
    dead.state = 'destroyed'
    out = inst.run_code({'code': 'print(1)'})
    assert out['error'] == 'still gone'
    assert client.created == [dead, also_dead]


def test_download_file_does_not_recreate_on_not_found(monkeypatch):
    client = _FakeClient(_FakeSandbox())
    inst = _instance(_begin(monkeypatch, client), _FakeState())
    out = inst.download_file({'path': 'a.txt'})
    assert 'file not found' in out['error']
    assert len(client.created) == 1


# ---------------------------------------------------------------------------
# upload_file / download_file
# ---------------------------------------------------------------------------


def test_upload_file_encodes_utf8_and_reports_path(monkeypatch):
    sandbox = _FakeSandbox()
    inst = _instance(_begin(monkeypatch, _FakeClient(sandbox)), _FakeState())
    out = inst.upload_file({'path': '  app/main.py  ', 'content': 'print("привет")'})
    assert out == {'success': True, 'path': 'app/main.py'}
    assert sandbox.fs.files['app/main.py'] == 'print("привет")'.encode('utf-8')


def test_upload_file_rejects_missing_content_without_touching_sandbox(monkeypatch):
    client = _FakeClient(_FakeSandbox())
    inst = _instance(_begin(monkeypatch, client), _FakeState())
    with pytest.raises(ValueError):
        inst.upload_file({'path': 'a.txt'})
    assert client.created == []


def test_download_file_decodes_and_truncates(monkeypatch):
    sandbox = _FakeSandbox()
    sandbox.fs.files['big.txt'] = ('я' * 2000).encode('utf-8')
    inst = _instance(_begin(monkeypatch, _FakeClient(sandbox)), _FakeState(), max_output_chars=1000)
    out = inst.download_file({'path': 'big.txt'})
    assert len(out['content']) == 1000
    assert out['truncated'] is True


# ---------------------------------------------------------------------------
# The caller's sandbox on a shared IGlobal
# ---------------------------------------------------------------------------


def test_two_callers_on_one_global_get_two_sandboxes_and_never_each_others(monkeypatch):
    """Two callers of one IGlobal each get a sandbox of their own, kept in their own state."""
    # Step 1: one IGlobal, two callers, each with the state the server keeps for them
    client = _FakeClient(_FakeSandbox('sb-a'), _FakeSandbox('sb-b'))
    glb = _begin(monkeypatch, client)
    alice_state, bob_state = _FakeState(), _FakeState()
    alice, bob = _instance(glb, alice_state, user='alice'), _instance(glb, bob_state, user='bob')

    # Step 2: each writes a file; each file lands in that caller's sandbox only
    alice.upload_file({'path': 'who.txt', 'content': 'alice'})
    bob.upload_file({'path': 'who.txt', 'content': 'bob'})
    assert client.known['sb-a'].fs.files == {'who.txt': b'alice'}
    assert client.known['sb-b'].fs.files == {'who.txt': b'bob'}

    # Step 3: each caller's state names its own sandbox, and each reads back its own file
    assert alice_state.get(_key(glb)) == 'sb-a' and bob_state.get(_key(glb)) == 'sb-b'
    assert alice.download_file({'path': 'who.txt'})['content'] == 'alice'
    assert bob.download_file({'path': 'who.txt'})['content'] == 'bob'


def test_a_second_request_reconnects_to_the_saved_sandbox_and_creates_nothing(monkeypatch):
    """A caller's next request finds its sandbox by the id in state and creates nothing."""
    # Step 1: the first request creates the sandbox and leaves a file in it
    client, state = _FakeClient(_FakeSandbox('sb-1'), _FakeSandbox('sb-unused')), _FakeState()
    glb = _begin(monkeypatch, client)
    first = _instance(glb, state)
    first.upload_file({'path': 'notes.txt', 'content': 'kept'})
    first.endInstance()

    # Step 2: the second request of the same caller reads the file from the same sandbox
    second = _instance(glb, state)
    assert second.download_file({'path': 'notes.txt'})['content'] == 'kept'
    assert [sandbox.id for sandbox in client.created] == ['sb-1'] and client.got == ['sb-1']


@pytest.mark.parametrize('saved_state', ['destroyed', 'stopped', 'error'])
def test_a_missing_or_stopped_sandbox_is_recreated_and_the_new_id_saved(monkeypatch, saved_state):
    """A saved id whose sandbox Daytona deleted (or stopped) is replaced by a new sandbox."""
    # Step 1: the caller's state names a sandbox that is no longer running
    client, state = _FakeClient(_FakeSandbox('sb-new')), _FakeState()
    glb = _begin(monkeypatch, client)
    client.add(_FakeSandbox('sb-old', state=saved_state))
    state.put(_key(glb), 'sb-old')

    # Step 2: the request creates a fresh sandbox and saves its id in place of the old one
    inst = _instance(glb, state)
    assert inst.run_command({'command': 'ls'})['exit_code'] == 0
    assert [sandbox.id for sandbox in client.created] == ['sb-new'] and state.get(_key(glb)) == 'sb-new'


def test_each_use_rewrites_the_saved_id_with_the_auto_stop_ttl(monkeypatch):
    """The saved id is written with the auto-stop interval as its TTL, and written again by each later call.

    This checks the TTL the node hands the state server; the expiry itself is
    the server's, and the fake state records the TTL without enforcing it.
    """
    # Step 1: the first call creates the sandbox and saves its id with the auto-stop interval as its TTL
    client, state = _FakeClient(_FakeSandbox()), _FakeState()
    glb = _begin(monkeypatch, client, auto_stop_minutes=7)
    inst = _instance(glb, state)
    inst.run_command({'command': 'ls'})
    assert state.ttls == {_key(glb): 7 * 60}

    # Step 2: with the recorded TTLs cleared, a later call on the same sandbox writes the id again with that TTL
    state.ttls.clear()
    inst.run_command({'command': 'ls'})
    assert state.ttls == {_key(glb): 7 * 60}


def test_nothing_of_a_caller_is_left_on_the_global(monkeypatch):
    """After two callers' calls, the IGlobal holds only what its configuration determines."""
    # Step 1: two callers use the one IGlobal
    client = _FakeClient(_FakeSandbox('sb-a'), _FakeSandbox('sb-b'))
    glb = _begin(monkeypatch, client)
    before = dict(vars(glb))
    for user in ('alice', 'bob'):
        inst = _instance(glb, _FakeState(), user=user)
        inst.run_command({'command': 'ls'})
        inst.endInstance()

    # Step 2: no attribute was added or changed, and none names a sandbox
    assert set(vars(glb)) == _GLOBAL_ATTRS and vars(glb) == before
    assert not any(isinstance(value, _FakeSandbox) for value in vars(glb).values())


def test_end_of_request_releases_only_the_handle(monkeypatch):
    """The end of the request drops its handle; the sandbox and its saved id stay for the caller."""
    sandbox, state = _FakeSandbox(), _FakeState()
    glb = _begin(monkeypatch, _FakeClient(sandbox))
    inst = _instance(glb, state)
    inst.run_command({'command': 'ls'})
    inst.endInstance()
    assert inst._sandbox is None and sandbox.deleted == 0 and state.get(_key(glb)) == 'sb-1'


def test_end_of_a_failed_request_releases_the_handle(monkeypatch):
    """A request whose call failed still lets go of its handle at its end."""
    sandbox = _FakeSandbox(raise_error=mod.DaytonaError('boom'))
    inst = _instance(_begin(monkeypatch, _FakeClient(sandbox)), _FakeState())
    assert inst.run_command({'command': 'ls'})['error'] == 'boom'
    inst.endInstance()
    assert inst._sandbox is None and sandbox.deleted == 0


def test_end_sandbox_deletes_it_and_forgets_its_id(monkeypatch):
    """end_sandbox deletes the caller's sandbox now; the next call starts a fresh one."""
    # Step 1: a sandbox made by an earlier request of the caller
    client, state = _FakeClient(_FakeSandbox('sb-1'), _FakeSandbox('sb-2')), _FakeState()
    glb = _begin(monkeypatch, client)
    _instance(glb, state).run_command({'command': 'ls'})

    # Step 2: a later request ends it by the saved id
    inst = _instance(glb, state)
    assert inst.end_sandbox({}) == {'ended': True, 'sandbox_id': 'sb-1'}
    assert client.known['sb-1'].deleted == 1 and state.get(_key(glb)) is None

    # Step 3: with nothing saved there is nothing to end, and a later call starts afresh
    assert inst.end_sandbox({}) == {'ended': False}
    inst.run_command({'command': 'ls'})
    assert state.get(_key(glb)) == 'sb-2'


def test_two_first_requests_of_one_caller_keep_one_sandbox(monkeypatch):
    """A caller whose two first requests each create a sandbox ends with one: the first saved wins."""
    # Step 1: while this request creates its sandbox, a concurrent request of
    # the same caller creates one and saves its id first
    state = _FakeState()
    holder = {}

    def concurrent_request_saves_first(sandbox):
        """Another request of the caller wins the race to state."""
        client.add(_FakeSandbox('sb-other'))
        state.put(_key(holder['glb']), 'sb-other')

    client = _FakeClient(_FakeSandbox('sb-mine'), on_create=concurrent_request_saves_first)
    holder['glb'] = glb = _begin(monkeypatch, client)

    # Step 2: this request uses the winner and deletes its own
    inst = _instance(glb, state)
    inst.upload_file({'path': 'a.txt', 'content': 'x'})
    assert state.get(_key(glb)) == 'sb-other' and client.known['sb-other'].fs.files == {'a.txt': b'x'}
    assert client.known['sb-mine'].deleted == 1


def test_parallel_first_calls_of_one_request_create_one_sandbox(monkeypatch):
    """Tool calls of one request racing for the sandbox create one, while all of them wait to find or create it."""
    # Step 1: six tool calls of one request, the request's sandbox lock counting the calls that reach it
    client = _FakeClient(_FakeSandbox('sb-1'), _FakeSandbox('sb-2'))
    inst = _instance(_begin(monkeypatch, client), _FakeState())
    inst._sandbox_lock = gate = _ArrivalLock()
    workers = 6
    results, errors = [], []

    def hold_the_first_create(sandbox):
        """Keep the first create running until every other call has come to find or create the sandbox."""
        # Step 1: only the first create waits; one that never sees the others raises, failing its call
        if sandbox.id == 'sb-1' and not gate.wait_for_arrivals(workers, timeout=5):
            raise AssertionError('the other calls never reached the sandbox lock during the first create')

    # Step 2: the race is forced: the other five calls reach the lock while the first is still creating
    client.on_create = hold_the_first_create

    def call():
        """One tool call of the request, keeping its result or what it raised."""
        try:
            results.append(inst.run_command({'command': 'ls'}))
        except Exception as e:  # noqa: BLE001 - every failure is asserted below
            errors.append(e)

    # Step 3: the six calls at once
    threads = [threading.Thread(target=call) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    # Step 4: every worker finished, every command succeeded, and one sandbox served them all
    assert not any(thread.is_alive() for thread in threads)
    assert errors == [] and len(results) == workers and all(result['exit_code'] == 0 for result in results)
    assert [sandbox.id for sandbox in client.created] == ['sb-1']


class _FailingState(_FakeState):
    """A caller's state whose save of a sandbox id fails, after storing it or before."""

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
def test_a_sandbox_whose_claim_failed_is_deleted_unless_its_id_was_saved(monkeypatch, stores):
    """A created sandbox no saved id names is deleted when its claim fails; one the failed save stored stays."""
    # Step 1: a first request whose save of the new sandbox's id raises, its state kept to read the saved id back
    client, state = _FakeClient(_FakeSandbox('sb-new')), _FailingState(stores=stores)
    glb = _begin(monkeypatch, client)
    inst = _instance(glb, state)

    # Step 2: the call fails with the save's error, and the request holds no handle
    with pytest.raises(RuntimeError, match='did not answer'):
        inst.run_command({'command': 'ls'})
    assert inst._sandbox is None

    # Step 3: unsaved, the sandbox is deleted at once and no id names it; saved, it is the caller's, keeps
    # running, and its id stays saved, so the caller's next request reconnects to it
    assert client.known['sb-new'].deleted == (0 if stores else 1)
    assert state.get(_key(glb)) == ('sb-new' if stores else None)


def test_a_late_refresh_never_brings_back_an_ended_or_replaced_id(monkeypatch):
    """A refresh of the saved id writes only while the id still names that sandbox."""
    # Step 1: a request's sandbox, its id saved
    client, state = _FakeClient(_FakeSandbox('sb-1'), _FakeSandbox('sb-2')), _FakeState()
    glb = _begin(monkeypatch, client)
    inst = _instance(glb, state)
    inst.run_command({'command': 'ls'})
    sandbox = inst._sandbox

    # Step 2: another request ends it; a refresh that ran late does not save its id again
    _instance(glb, state).end_sandbox({})
    inst._remember(sandbox)
    assert state.get(_key(glb)) is None

    # Step 3: a third request saves a new sandbox; the late refresh leaves that id in place
    _instance(glb, state).run_command({'command': 'ls'})
    inst._remember(sandbox)
    assert state.get(_key(glb)) == 'sb-2'


def test_a_failed_end_keeps_the_sandbox_reachable_and_a_retry_ends_it(monkeypatch):
    """end_sandbox whose delete fails keeps the handle and the saved id; calling it again deletes the sandbox."""
    # Step 1: the caller's sandbox, whose first delete Daytona refuses
    sandbox, state = _FakeSandbox('sb-1'), _FakeState()
    glb = _begin(monkeypatch, _FakeClient(sandbox))
    inst = _instance(glb, state)
    inst.run_command({'command': 'ls'})
    deletes = iter([mod.DaytonaError('busy'), None])

    def delete():
        """Refuse the first delete, then delete it."""
        failure = next(deletes)
        if failure is not None:
            raise failure
        sandbox.deleted += 1
        sandbox.state = 'destroyed'

    sandbox.delete = delete

    # Step 2: the failed end reports the error and keeps both the handle and the saved id
    assert inst.end_sandbox({}) == {'ended': False, 'sandbox_id': 'sb-1', 'error': 'busy'}
    assert inst._sandbox is sandbox and state.get(_key(glb)) == 'sb-1'

    # Step 3: the retry deletes it and forgets its id
    assert inst.end_sandbox({}) == {'ended': True, 'sandbox_id': 'sb-1'}
    assert sandbox.deleted == 1 and state.get(_key(glb)) is None


class _HandleClient(_FakeClient):
    """daytona.Daytona whose lookup returns a handle of its own each time, as the SDK does."""

    def get(self, sid):
        """A new handle on the sandbox ``sid`` names; its process and files are that sandbox's."""
        return copy.copy(super().get(sid))


def test_a_call_during_end_sandbox_does_not_keep_the_deleted_sandbox(monkeypatch):
    """A call that reconnects while end_sandbox deletes the sandbox leaves no handle on it behind."""
    # Step 1: the caller's sandbox, used by this request, holding a file the download reads
    client, state = _HandleClient(_FakeSandbox('sb-1'), _FakeSandbox('sb-2')), _FakeState()
    glb = _begin(monkeypatch, client)
    inst = _instance(glb, state)
    inst.run_command({'command': 'ls'})
    first = client.known['sb-1']
    first.fs.files['notes.txt'] = b'kept'
    delete = first.delete
    during = {}

    def delete_while_a_call_reconnects():
        """A download of this request runs during the delete, reconnecting by the id still saved."""
        # Step 1: the download, and the handle it left on the request, both kept before the delete runs
        during['download'] = inst.download_file({'path': 'notes.txt'})
        during['handle'] = inst._sandbox

        # Step 2: then the sandbox is deleted
        delete()

    first.delete = delete_while_a_call_reconnects

    # Step 2: the download read the file through a fresh handle on sb-1, taken by id after the end let go of its own
    assert inst.end_sandbox({}) == {'ended': True, 'sandbox_id': 'sb-1'}
    assert during['download'] == {'content': 'kept', 'truncated': False}
    assert during['handle'] is not None and during['handle'] is not first and during['handle'].id == 'sb-1'

    # Step 3: the end deleted it, and the handle the download took on it went too
    assert inst._sandbox is None and state.get(_key(glb)) is None

    # Step 4: the next call starts a fresh sandbox at once, sending nothing to the deleted one
    sent = len(first.process.calls)
    assert inst.run_command({'command': 'ls'})['exit_code'] == 0
    assert len(first.process.calls) == sent and state.get(_key(glb)) == 'sb-2'


def test_end_sandbox_ends_the_saved_sandbox_not_a_stale_handle(monkeypatch):
    """A request holding a handle on an expired sandbox ends the replacement the caller's saved id names."""
    # Step 1: this request's sandbox, which then expires
    client, state = _FakeClient(_FakeSandbox('sb-1'), _FakeSandbox('sb-2')), _FakeState()
    glb = _begin(monkeypatch, client)
    stale = _instance(glb, state)
    stale.run_command({'command': 'ls'})
    client.known['sb-1'].state = 'stopped'

    # Step 2: another request of the caller replaces it, saving its new sandbox's id
    _instance(glb, state).run_command({'command': 'ls'})
    assert state.get(_key(glb)) == 'sb-2'

    # Step 3: the request still holding the expired handle ends the replacement and forgets its id
    assert stale.end_sandbox({}) == {'ended': True, 'sandbox_id': 'sb-2'}
    assert client.known['sb-2'].deleted == 1 and state.get(_key(glb)) is None


def test_different_settings_keep_different_sandboxes(monkeypatch):
    """A caller's pipelines with different sandbox settings never share a sandbox."""
    python = _begin(monkeypatch, _FakeClient(), language='python')
    javascript = _begin(monkeypatch, _FakeClient(), language='javascript')
    assert python.area != javascript.area and python.area == _begin(monkeypatch, _FakeClient()).area


# ---------------------------------------------------------------------------
# The client's settings: the connection's, never DAYTONA_* from the environment (R424)
# ---------------------------------------------------------------------------

#: What the environment offers in place of the connection's key, endpoint and region.
_DAYTONA_ENVIRONMENT = {
    'DAYTONA_API_KEY': 'key-from-environment',
    'DAYTONA_API_URL': 'https://api-url-from-environment.example/api',
    'DAYTONA_SERVER_URL': 'https://server-url-from-environment.example/api',
    'DAYTONA_TARGET': 'target-from-environment',
}


def _config_kwargs(monkeypatch, connection=_CONNECTION, **cfg):
    """The keyword arguments beginGlobal builds the client's DaytonaConfig with, over ``cfg`` on ``connection``."""
    seen = []
    glb = _begin(monkeypatch, _FakeClient(), connection, **cfg)
    monkeypatch.setattr(glb_mod, 'Daytona', lambda config: seen.append(config) or _FakeClient())
    glb.beginGlobal()
    return seen[-1]


def test_a_blank_api_url_is_daytonas_cloud_api_and_a_blank_target_is_left_out(monkeypatch):
    """The endpoint always goes to the SDK, so it never reads DAYTONA_API_URL or DAYTONA_SERVER_URL."""
    for name, value in _DAYTONA_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    assert _config_kwargs(monkeypatch) == {'api_key': 'dtn-key', 'api_url': 'https://app.daytona.io/api'}


def test_a_set_api_url_and_target_are_passed_as_given(monkeypatch):
    """The happy path: the connection's endpoint and region reach the SDK unchanged."""
    for name, value in _DAYTONA_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    kwargs = _config_kwargs(monkeypatch, {**_CONNECTION, 'api_url': 'https://daytona.internal/api', 'target': 'eu'})
    assert kwargs == {'api_key': 'dtn-key', 'api_url': 'https://daytona.internal/api', 'target': 'eu'}


def test_no_connection_is_refused_in_the_nodes_words(monkeypatch):
    """No connection, no client: the refusal names Agent Connections, never the key the environment offers."""
    monkeypatch.setenv('DAYTONA_API_KEY', 'key-from-environment')
    with pytest.raises(ValueError) as refused:
        _begin(monkeypatch, _FakeClient(), None)
    message = str(refused.value)
    assert 'Daytona connection' in message and 'Settings > Agent Connections' in message
    assert 'DAYTONA_API_KEY' not in message and 'key-from-environment' not in message


def _real_client(monkeypatch, connection=_CONNECTION, **cfg):
    """The real SDK client beginGlobal builds over ``cfg`` on ``connection``; its constructor sends nothing."""
    daytona = pytest.importorskip('daytona')
    glb = _begin(monkeypatch, _FakeClient(), connection, **cfg)
    monkeypatch.setattr(glb_mod, 'Daytona', daytona.Daytona)
    monkeypatch.setattr(glb_mod, 'DaytonaConfig', daytona.DaytonaConfig)
    glb.beginGlobal()
    return glb.client


def test_the_real_sdk_takes_the_connections_endpoint_and_region(monkeypatch):
    """With the region set the SDK never opens its environment fallback: every value is the connection's."""
    for name, value in _DAYTONA_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    client = _real_client(monkeypatch, {**_CONNECTION, 'target': 'eu'})
    assert client._api_url == 'https://app.daytona.io/api'
    assert client._target == 'eu'
    assert client._api_key == 'dtn-key'


def test_the_real_sdk_with_a_blank_region_loads_no_dotenv(monkeypatch, tmp_path):
    """A blank region opens the SDK's fallback, but its .env reads load nothing and the endpoint stays the connection's.

    Every task runs with PYTHON_DOTENV_DISABLED set, which makes python-dotenv's
    load_dotenv (under environs' read_env) return at once. DAYTONA_TARGET is the
    one value the fallback can still take, from the task's own environment.
    """
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED', '1')
    for name in _DAYTONA_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / '.env').write_text(
        'DAYTONA_API_URL=https://api-url-from-dotenv.example/api\nDAYTONA_TARGET=target-from-dotenv\n', encoding='utf-8'
    )
    client = _real_client(monkeypatch)
    assert client._api_url == 'https://app.daytona.io/api'
    assert client._target is None
    assert 'DAYTONA_TARGET' not in os.environ and 'DAYTONA_API_URL' not in os.environ


def test_the_sdk_mock_keeps_each_sandbox_under_its_own_id():
    """The node tests' Daytona SDK mock gives each sandbox an id of its own, so one client finds both again."""
    # Step 1: the mock, loaded from its file under a name of its own
    path = Path(__file__).resolve().parent / 'mocks' / 'daytona' / '__init__.py'
    spec = importlib.util.spec_from_file_location('_daytona_sdk_mock', path)
    mock = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mock)

    # Step 2: two sandboxes of one client are two ids, each found as itself
    client = mock.Daytona()
    first, second = client.create(), client.create()
    assert first.id != second.id
    assert client.get(first.id) is first and client.get(second.id) is second


def test_the_node_passes_its_lints():
    """The node lint finds nothing: state keys carry the provider, and nothing is released in flush or close."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_daytona', _LINT_SCRIPT)
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    assert [str(finding) for finding in lint.lint_node(_NODE_DIR)] == []
