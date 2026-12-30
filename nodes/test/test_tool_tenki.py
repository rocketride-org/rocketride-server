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

"""Unit tests for tool_tenki: what an operator or an agent sees (no network, no real keys)."""

from __future__ import annotations

import contextlib
import dataclasses
import importlib
import importlib.util
import itertools
import json
import os
import posixpath
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

# Bootstrap: under a bare interpreter, stub the engine modules that are not already loaded, import the node, then
# remove the stubs again (see test_tool_tavily.py for the full rationale).
_ROOT = Path(__file__).resolve().parents[2]
_NODES_SRC = _ROOT / 'nodes' / 'src'
_UTILS = _ROOT / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils'
if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))
_KEY = 'lx_mock-tenki-placeholder-for-tests'  # the real SDK refuses a key without lx_ or tk_ before any request


class _SandboxError(Exception):
    pass


class _CarriesSandbox(_SandboxError):
    def __init__(self, message, sandbox=None):
        super().__init__(message)
        self.sandbox = sandbox


def _tool_function(*, input_schema=None, description=None, output_schema=None):
    def decorator(fn):
        fn.__tool_meta__ = {'input_schema': input_schema, 'description': description, 'output_schema': output_schema}
        return fn

    return decorator


class _InstanceBase:
    @property
    def process(self):
        # As the real base's: the node global's self.process, which starts the output readers
        return self.IGlobal.process

    def _collect_tool_methods(self):
        cls = type(self)
        return {name: getattr(self, name) for name in dir(cls) if hasattr(getattr(cls, name), '__tool_meta__')}


def _stubs() -> dict:
    # The real base: its ``config`` property resolves self.glb.connConfig against the engine's schema for
    # tool_tenki (rocketlib.filters is never stubbed); the stub module only stands in for the rest.
    from rocketlib.filters import IGlobalBase

    rocketlib = MagicMock(
        IInstanceBase=_InstanceBase,
        IGlobalBase=IGlobalBase,
        tool_function=_tool_function,
    )
    rocketlib.engine = importlib.import_module('rocketlib.engine')
    rocketlib.config = importlib.import_module('rocketlib.config')
    rocketlib.debug = rocketlib.warning = rocketlib.error = lambda *a, **kw: None
    tenki = MagicMock(SandboxError=_SandboxError, WaitReadyFailedError=_CarriesSandbox)
    tenki.TemplateRuntimeFailedError = type('TemplateRuntimeFailedError', (_CarriesSandbox,), {})
    tenki.FileNotFoundError = type('FileNotFoundError', (_SandboxError, FileNotFoundError), {})
    for name in ('SessionNotFoundError', 'SessionTerminatedError', 'InvalidStateError', 'CommandTimeoutError'):
        setattr(tenki, name, type(name, (_SandboxError,), {}))
    for name in ('PermissionDeniedError', 'QuotaExceededError'):
        setattr(tenki, name, type(name, (_SandboxError,), {}))
    tenki.ResumeWaitTimeoutError = type('ResumeWaitTimeoutError', (_SandboxError, TimeoutError), {})
    tenki.PauseFailedError = type('PauseFailedError', (_SandboxError,), {})
    names = ('depends', 'ai', 'ai.common', 'ai.common.config')
    return {'rocketlib': rocketlib, 'luxor_ai': tenki, **{name: MagicMock() for name in names}}


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_added = []
for _name, _stub in _stubs().items():
    if _name not in sys.modules:
        sys.modules[_name] = _stub
        _added.append(_name)
if 'ai.common.utils' not in sys.modules:
    # The real argument helpers, loaded from source as tool_gohighlevel's tests do, plus config_int.
    sys.modules['ai.common.utils'] = _load('ai.common.utils', _UTILS / 'tool_args.py')
    sys.modules['ai.common.utils'].config_int = _load('_tenki_config_utils', _UTILS / 'config_utils.py').config_int
    _added.append('ai.common.utils')
mod = importlib.import_module('nodes.tool_tenki.IGlobal')
inst_mod = importlib.import_module('nodes.tool_tenki.IInstance')
shims = importlib.import_module('nodes.tool_tenki.sdk_shims')
for _name in _added:
    sys.modules.pop(_name, None)

# JSON with ``//`` comment lines (the connection block's), which the engine reads and plain json does not.
_SERVICES = json.loads(
    '\n'.join(
        line
        for line in (_NODES_SRC / 'nodes' / 'tool_tenki' / 'services.json').read_text(encoding='utf-8').splitlines()
        if not line.strip().startswith('//')
    )
)


def _raise(error):
    raise error


# ---------------------------------------------------------------------------
# Fakes for the Tenki SDK (the network)
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _Result:
    """Mirror of tenki.CommandResult (its fields are pinned in test_tool_tenki_sdk.py)."""

    argv: list
    exit_code: int = 0
    stdout: bytes = b''
    stderr: bytes = b''
    signal: str | None = None
    duration_ms: int | None = None
    reason: str | None = None
    errno: int | None = None
    timed_out: bool = False
    disk: object | None = None

    stdout_text = property(lambda self: self.stdout.decode(errors='replace'))
    stderr_text = property(lambda self: self.stderr.decode(errors='replace'))


@dataclasses.dataclass(frozen=True)
class _Info:
    """Mirror of tenki.FileInfo; in a listing, ``path`` is the entry's name."""

    path: str
    size: int = 0
    mode: int = 0o644
    is_dir: bool = False
    modified_unix_ns: int = 0
    is_symlink: bool = False
    symlink_target: str = ''


class _Stream:
    """tenki's ProcessStream: chunks pushed by the run, read by iterating until it is closed or failed."""

    def __init__(self):
        self._queue, self._chunks = queue.Queue(), []

    def push(self, data):
        if data:
            self._chunks.append(data)
            self._queue.put(data)

    def read(self):
        return b''.join(self._chunks)

    def close(self):
        self._queue.put(None)

    def fail(self, error):
        self._queue.put(error)

    def __iter__(self):
        while (item := self._queue.get()) is not None:
            if isinstance(item, Exception):
                raise item
            yield item


_PIDS = itertools.count(4000)


class _Process:
    """tenki's Process. ``start`` is 'ok', 'stalls' (close_stdin times out), or the error close_stdin raises.

    As in the SDK, each chunk goes to whatever ``stdout`` is when it arrives, so a swapped stream keeps nothing.
    ``flood`` (chunk, budget) prints until the node's kill reaches the marker; with ``escapes`` it prints on.
    """

    def __init__(self, session, argv, marker=None, *, result=None, start='ok', pid=True, run_error=None, **run):
        self.session, self.argv, self.marker = session, argv, marker
        self.pid = next(_PIDS) if pid else None
        self.stdout, self.stderr = _Stream(), _Stream()
        self.killed, self._done = threading.Event(), threading.Event()
        self._start, self._run_error, self._final = start, run_error, result or _Result(argv=list(argv))
        self._result = self._error = None  # recorded when the run ends, before the streams end, as in the SDK
        self._stalls, self._flood, self.escapes = run.get('stalls'), run.get('flood'), run.get('escapes')
        if not self._stalls:
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        if self._run_error is not None:
            self._error = self._run_error
            self.stdout.fail(self._run_error)
            self.stderr.fail(self._run_error)
        elif self._flood:
            chunk, budget = self._flood
            for _ in range(budget // len(chunk)):
                if self.killed.is_set() and not self.escapes:
                    break
                self.stdout.push(chunk)
                time.sleep(0.002)
            self._result = dataclasses.replace(self._final, stdout=self.stdout.read())
        else:
            self.stdout.push(self._final.stdout)
            self.stderr.push(self._final.stderr)
            self._result = self._final
        self.stdout.close()
        self.stderr.close()
        self._done.set()  # last, as luxor-ai 1.5.2 does

    def close_stdin(self):
        self.session.calls.append('close_stdin')
        if self._start == 'stalls':
            raise TimeoutError('timed out waiting for command start')
        if isinstance(self._start, Exception):
            raise self._start

    def wait(self, timeout=None):
        if self._stalls or not self._done.wait(timeout):
            self.kill()
            raise TimeoutError('timed out waiting for command')
        if self._run_error is not None:
            raise self._run_error
        return self._result

    def kill(self):
        self.session.calls.append(('kill', self.argv[0]))


class _Rpc:
    """The object SandboxFS sends every call through; records the deadline each call was sent with."""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        def call(operation, timeout=None):
            self._session.deadlines.append((name, timeout))
            self._session.enter(name)
            return operation()

        return call


class _FS:
    """tenki's SandboxFS over an in-memory tree, with the SDK's signatures (and no streaming read)."""

    def __init__(self, session):
        self.s, self._rpc = session, _Rpc(session)

    @staticmethod
    def _missing(path):
        return mod.TenkiFileNotFoundError(f'stat {path}: no such file or directory')

    def write_text(self, path, text, encoding='utf-8'):
        def write():
            if posixpath.dirname(path) not in self.s.dirs:
                raise self._missing(path)
            self.s.files[path] = text

        return self._rpc.write_file(write)

    def stat(self, path):
        def stat():
            if path in self.s.dirs:
                return _Info(path, 4096, is_dir=True)
            if path not in self.s.files:
                raise self._missing(path)
            return _Info(path, len(self.s.files[path].encode()))

        return self._rpc.stat(stat)

    def read_bytes(self, path):
        return self._rpc.read_file(lambda: self.s.reads.append(path) or self.s.files[path].encode())

    def list(self, path, include_hidden=False):
        def entries():
            if path not in self.s.dirs:
                raise self._missing(path)
            found = [_Info(posixpath.basename(d), is_dir=True) for d in self.s.dirs if posixpath.dirname(d) == path]
            found += [
                _Info(posixpath.basename(f), len(t)) for f, t in self.s.files.items() if posixpath.dirname(f) == path
            ]
            return [entry for entry in found if include_hidden or not entry.path.startswith('.')]

        return self._rpc.list(entries)

    def mkdir(self, path, recursive=True, mode=0o755):
        def mkdir():
            p = path
            while p not in self.s.dirs:
                self.s.dirs.add(p)
                p = posixpath.dirname(p)

        return self._rpc.mkdir(mkdir)

    def remove(self, path, recursive=True):
        def remove():
            if path not in self.s.files and path not in self.s.dirs:
                raise self._missing(path)
            self.s.files = {f: t for f, t in self.s.files.items() if f != path and not f.startswith(path + '/')}
            self.s.dirs = {d for d in self.s.dirs if d != path and not d.startswith(path + '/')}

        return self._rpc.remove(remove)


class _Git:
    """tenki's SandboxGit, with the SDK's signatures; each call returns git's raw output."""

    def __init__(self, session):
        self.s = session

    def _call(self, operation, **kwargs):
        self.s.calls.append((operation, kwargs))
        self.s.enter(operation)
        return self.s.git_outputs.get(operation, '')

    def clone(self, repo, branch=None, depth=None, directory=None):
        return self._call('clone', repo=repo, branch=branch, depth=depth, directory=directory)

    def checkout(self, ref, create=False, directory=None):
        return self._call('checkout', ref=ref, create=create, directory=directory)

    def diff(self, range=None, base=None, head=None, path=None, directory=None):
        return self._call('diff', range=range, base=base, head=head, path=path, directory=directory)

    def log(self, max_count=None, range=None, path=None, directory=None):
        return self._call('log', max_count=max_count, range=range, path=path, directory=directory)


class _Session:
    """tenki.Sandbox. While PAUSING, PAUSED or ended, file and git calls fail and a command never starts, as measured.

    ``script(argv)`` may return keyword arguments for a tool command's _Process (and change the state).
    """

    def __init__(
        self, sid='sb-1', *, state='RUNNING', files=None, dirs=(), git=None, fail=None, script=None, home='/home/tenki'
    ):
        self.id, self.state = sid, state
        self.home, self.home_exit_code = home, 0
        self.files, self.dirs = dict(files or {}), {home, *dirs}
        self.git_outputs, self.fail, self.script = dict(git or {}), dict(fail or {}), script
        self.calls, self.deadlines, self.reads, self.runs = [], [], [], []
        self.paused_error = mod.InvalidStateError('session is paused')
        self.paused_start_error = None  # raised by start itself, as Sandbox.start raises a plain RuntimeError
        self.resume_refusals, self.ready_error, self.ready_gate, self.barrier = 0, None, None, None
        self.pause_lands = 'PAUSED'  # what a pause in flight ends as: PAUSED, RUNNING (reverted), or still PAUSING
        self.kill_tree_error = self.kill_tree_report = self.client = None
        self.fs, self.git = _FS(self), _Git(self)

    def _down(self):
        if self.state in ('PAUSING', 'PAUSED'):
            return self.paused_error
        if self.state == 'GONE':
            return mod.SessionNotFoundError('session not found')
        if self.state in ('TERMINATED', 'USER_SHUTDOWN'):
            return mod.SessionTerminatedError('session_terminated')
        return None

    def enter(self, operation):
        down = self._down()
        if down is not None:
            if self.barrier is not None:
                self.barrier.wait(timeout=5)
            raise down
        if operation in self.fail:
            raise self.fail[operation]

    def start(self, *argv, cwd=None, env=None, timeout=None, stdin=None, privileged=False):
        marker = None
        if argv[0] == 'env' and argv[1].startswith('TOOL_TENKI_RUN='):
            marker, argv = argv[1], argv[2:]
        self.calls.append(('start', argv, timeout))
        down = self._down()
        if down is not None:
            if self.paused_start_error is not None:
                raise self.paused_start_error
            return _Process(self, argv, start=down, pid=False, run_error=down)
        if argv[3:4] == ('tool_tenki-kill',):
            return self._kill_tree(argv[4])
        if argv == ('printenv', 'HOME'):
            result = _Result(argv=list(argv), exit_code=self.home_exit_code, stdout=f'{self.home}\n'.encode())
            return _Process(self, argv, result=result)
        process = _Process(self, argv, marker, **((self.script and self.script(argv)) or {}))
        self.runs.append(process)
        return process

    def _kill_tree(self, marker):
        self.calls.append('kill_tree')
        if self.kill_tree_error is not None:
            raise self.kill_tree_error
        hits = [p for p in self.runs if p.marker == marker and not p.escapes and not p._done.is_set()]
        for process in hits:
            process.killed.set()
        report = self.kill_tree_report or f'found={len(hits)} killed={len(hits)} left=0'
        return _Process(self, ('kill',), result=_Result(argv=['kill'], stdout=report.encode()))

    def refresh(self):
        self.calls.append('refresh')
        if self.state == 'GONE':
            raise mod.SessionNotFoundError('session not found')
        return SimpleNamespace(id=self.id, state=self.state)

    def resume(self):
        self.calls.append('resume')
        if self.resume_refusals:
            self.resume_refusals -= 1
            raise mod.SandboxError('paused source is still being torn down, retry shortly')
        self.state = 'RUNNING'

    def _reset_data_plane(self):
        self.calls.append('reset_data_plane')

    def wait_paused(self, timeout=None):
        """The SDK's wait for a pause in flight: it lands as ``pause_lands``, reverts, ends, or runs out of time."""
        self.calls.append(('wait_paused', timeout))
        if self.state == 'PAUSING':
            self.state = self.pause_lands
        if self.state == 'RUNNING':
            raise mod.PauseFailedError(f'pause failed: sandbox {self.id} reverted to RUNNING')
        if self.state in ('PAUSING', 'GONE'):
            raise TimeoutError(f'timeout waiting for sandbox {self.id} to pause')
        if self.state in ('TERMINATING', 'TERMINATED'):
            raise RuntimeError(f'sandbox entered terminal state: {self.state}')

    def wait_ready(self, timeout=None):
        self.calls.append(('wait_ready', timeout))
        if self.ready_gate is not None:
            self.ready_gate.wait(timeout=5)
        if self.ready_error is not None:
            raise self.ready_error

    def close(self):
        self.calls.append('close')
        if self.client is not None and self.client.closed:
            raise mod.SandboxError('Cannot invoke RPC on closed channel!')
        self.state = 'TERMINATED'

    def close_if_open(self):
        if self.state not in ('TERMINATING', 'TERMINATED'):
            self.close()

    def release(self):
        """Free the local data plane; the session runs on."""
        self.calls.append('release')

    def commands(self):
        """The argv of every tool command started, the node's no-op commands and kills left out."""
        return [process.argv for process in self.runs]


class _Client:
    """tenki.Client: creates the queued sessions in order; get answers a session it created, by id."""

    def __init__(self, *sessions, create_error=None, create_gate=None, close_error=None):
        self.sessions, self.created, self.fetched, self.known, self.got = list(sessions), [], {}, {}, []
        self.create_error, self.create_gate, self.close_error = create_error, create_gate, close_error
        self.closed = False

    def create(self, **kwargs):
        self.created.append(kwargs)
        if self.create_gate is not None:
            self.create_gate.wait(timeout=5)
        if self.closed:  # closing the channel cancels a create in flight
            raise mod.SandboxError('Cannot invoke RPC on closed channel!')
        if self.create_error is not None:
            raise self.create_error
        session = self.sessions.pop(0)
        session.client = self
        self.known[session.id] = session
        return session

    def get(self, sid):
        """The session by id: one this client knows, gone once Luxor discarded it; else a record of its own."""
        self.got.append(sid)
        session = self.known.get(sid)
        if session is None:
            session = self.fetched[sid] = _Session(sid)
        if session.state == 'GONE':
            raise mod.SessionNotFoundError('session not found')
        return session

    def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class _FakeState:
    """One caller's node state (``self.state``): JSON values with their ttl, and a lock per key."""

    def __init__(self):
        """Start empty."""
        self.values, self.ttls, self._locks, self._guard = {}, {}, {}, threading.Lock()

    def get(self, key, default=None):
        """The stored value, a fresh copy, or ``default``."""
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


@pytest.fixture
def logs(monkeypatch):
    captured = []
    for module in (mod, inst_mod):
        monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: captured.append(str(message)))
    monkeypatch.setattr(mod, 'debug', lambda *a, **kw: None)
    monkeypatch.setattr(mod, '_RESUME_RETRY_PAUSE_SECS', 0.01)
    return captured


class _ControlPlane(SimpleNamespace):
    """The node's control-plane connection in the faked-SDK tests: the kwargs it was built with, and a close."""

    closed = False

    def close(self) -> None:
        """Record the close a failed start makes."""
        self.closed = True


def _global(monkeypatch, cfg, client=None, connection=None):
    """An IGlobal over ``cfg`` (beginGlobal not yet run), and the kwargs of every Client it builds.

    The node's server serves its Luxor Sandbox connection: the test key, then ``connection``'s fields over it. The
    control-plane connection handed to the Client is the kwargs it was built with, so no SDK is needed.
    """
    from rocketlib.testing.credentials import StandInServer

    built = []
    monkeypatch.setattr(mod, 'Client', lambda **kwargs: built.append(kwargs) or client or _Client())
    monkeypatch.setattr(mod, 'control_plane_rpc', lambda **kwargs: _ControlPlane(**kwargs))
    # server is a read-only property on the base: replaced on the class, which monkeypatch restores
    monkeypatch.setattr(mod.IGlobal, 'server', StandInServer({'tenki': {'apikey': _KEY, **(connection or {})}}))
    glb = mod.IGlobal()
    # The stored config; self.config resolves it through the engine's schema for tool_tenki.
    glb.glb = SimpleNamespace(logicalType='rocketride.tool_tenki', connConfig={'connection': 'Luxor Sandbox', **cfg})
    return glb, built


def _started(monkeypatch, cfg=None, connection=None):
    glb, built = _global(monkeypatch, cfg or {}, connection=connection)
    glb.beginGlobal()
    return glb, built


def _request(glb, state=None):
    """One request's instance on ``glb`` with the caller's ``state``, begun as the engine begins it."""
    inst = type('_InstanceUnderTest', (inst_mod.IInstance,), {'state': None})()
    inst.IGlobal = glb
    inst.state = _FakeState() if state is None else state
    inst.beginInstance()
    return inst


def _instance(monkeypatch, *sessions, cfg=None, state=None, **client_kwargs):
    client = _Client(*sessions, **client_kwargs)
    glb, _ = _global(monkeypatch, cfg or {}, client)
    glb.beginGlobal()
    return _request(glb, state), client


def _used(monkeypatch, session, *more, cfg=None, **client_kwargs):
    """An instance whose session was created and used once, so it is warm."""
    inst, client = _instance(monkeypatch, session, *more, cfg=cfg, **client_kwargs)
    inst.list_files({})
    return inst, client


def _held(inst):
    """The session the request holds, or None."""
    return inst._caller_session.session if inst._caller_session is not None else None


def _key(glb):
    """The caller's state key for ``glb``'s session."""
    return f'tool_tenki.session.{glb.area}'


def _parallel(*calls):
    results = [None] * len(calls)
    threads = [threading.Thread(target=lambda i=i, c=c: results.__setitem__(i, c())) for i, c in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    return results


def _wait_for(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, 'timed out'
        time.sleep(0.01)


class _MeetAtTheFileLock:
    """Two changes of one file meeting at its lock, whatever order their threads run in.

    The first read a change makes is made under the file's lock and answers
    only once a second change has asked for that same lock, so the second
    change is seen waiting for the first rather than merely running after it.
    Without one lock across the two the ask never comes: the read answers
    after five seconds and ``met`` stays False.
    """

    def __init__(self, state, read_bytes):
        """Note who asks for each file lock of the caller's ``state``; read through the session's ``read_bytes``."""
        # Step 1: the state's own lock, behind a record of the threads that asked for each file's lock
        self._lock, self._read_bytes = state.lock, read_bytes
        self._asks, self._guard = {}, threading.Lock()
        state.lock = self._counted_lock

        # Step 2: set once the first change has read, and once a second thread has asked for one file's lock
        self.reading, self._asked_again = threading.Event(), threading.Event()
        self._reads = itertools.count()
        self.met = False

    def _counted_lock(self, key, *args, **kwargs):
        """The state's lock, after noting which thread asked for a file's lock: a second thread is a change waiting."""
        # Step 1: only file locks are counted, by thread, so a change that asks again (a retry after a recovery) is
        # not taken for a second change; the session id's own lock is taken as it is
        if key.startswith('tool_tenki.file.'):
            with self._guard:
                askers = self._asks.setdefault(key, set())
                askers.add(threading.get_ident())
                if len(askers) == 2:
                    self._asked_again.set()
        return self._lock(key, *args, **kwargs)

    def read(self, path):
        """Read; the first read then answers only once another change has asked for the same file's lock."""
        # Step 1: the read itself, as the session makes it
        text = self._read_bytes(path)

        # Step 2: the first read, made under the lock, waits for the other change's ask, and records whether it came
        if next(self._reads) == 0:
            self.reading.set()
            self.met = self._asked_again.wait(timeout=5)
        return text


def _pause_on_first_run(session, **process):
    """A session Tenki pauses while (or just after starting) its first tool command, as measured on real VMs."""

    def script(argv):
        if session.runs:
            return {}
        session.state = 'PAUSED'
        return process

    session.script = script
    return session


_CUT = 'session_terminated:terminate_requested: termination requested'


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_a_missing_connection_stops_startup_before_a_client_exists(monkeypatch, logs):
    # With no connection to be had the start stops saying so, before the SDK is given an empty key (it would read
    # one from the environment)
    from rocketlib.testing.credentials import StandInServer

    glb, built = _global(monkeypatch, {})
    monkeypatch.setattr(mod.IGlobal, 'server', StandInServer())
    with pytest.raises(ValueError, match='works on a Luxor Sandbox connection, but none could be had'):
        glb.beginGlobal()
    assert built == []


def test_the_client_gets_the_stripped_key_the_public_endpoint_and_a_deadline(monkeypatch, logs):
    _, built = _started(monkeypatch, {'exec_timeout_secs': 300}, connection={'apikey': f'  {_KEY} '})
    # The gateway is passed too, so the SDK never reads it from the environment; the control-plane connection is
    # the node's, built with the same key, endpoint and deadline
    assert built == [
        {
            'auth_token': _KEY,
            'base_url': 'https://api.luxor.ai',
            'gateway_url': 'wss://sandbox-gateway.luxor.ai',
            'timeout': 300,
            'rpc': SimpleNamespace(auth_token=_KEY, base_url='https://api.luxor.ai', timeout=300),
        }
    ]
    _, built = _started(monkeypatch, {'exec_timeout_secs': 5}, connection={'base_url': 'https://tenki.example'})
    assert built == [
        {
            'auth_token': _KEY,
            'base_url': 'https://tenki.example',
            'gateway_url': 'wss://sandbox-gateway.tenki.example',
            'timeout': 60,
            'rpc': SimpleNamespace(auth_token=_KEY, base_url='https://tenki.example', timeout=60),
        }
    ]


def test_a_client_that_refuses_its_urls_closes_the_nodes_control_plane_connection(monkeypatch, logs):
    """The node's connection is open before the Client resolves its URLs: a refusal there closes it, and is raised."""
    rpcs = []
    glb, _ = _global(monkeypatch, {})
    monkeypatch.setattr(mod, 'control_plane_rpc', lambda **kwargs: rpcs.append(_ControlPlane(**kwargs)) or rpcs[-1])

    def refused(**_kwargs):
        """A Client that refuses the gateway it was given."""
        raise ValueError('the gateway URL is not a websocket URL')

    monkeypatch.setattr(mod, 'Client', refused)
    with pytest.raises(ValueError, match='websocket'):
        glb.beginGlobal()
    (rpc,) = rpcs
    assert rpc.closed, 'the control-plane connection, which carries the key, was left open'
    assert not any('2027-01-01' in line for line in logs)


def test_a_close_that_fails_after_the_client_refused_keeps_the_clients_error(monkeypatch, logs):
    """Closing the connection raises too: the Client's refusal is still the error raised; the close is logged by type."""
    glb, _ = _global(monkeypatch, {})

    class _FailingClose(_ControlPlane):
        """A control-plane connection whose close raises."""

        def close(self):
            """Note the close, then fail it."""
            super().close()
            raise RuntimeError('channel already closed')

    monkeypatch.setattr(mod, 'control_plane_rpc', lambda **kwargs: _FailingClose(**kwargs))

    def refused(**_kwargs):
        """A Client that refuses the gateway it was given."""
        raise ValueError('the gateway URL is not a websocket URL')

    monkeypatch.setattr(mod, 'Client', refused)
    with pytest.raises(ValueError, match='websocket'):
        glb.beginGlobal()
    assert any('control-plane connection failed: RuntimeError' in line for line in logs)


@pytest.mark.parametrize(
    ('base_url', 'constructor'),
    [('https://api.luxor.ai', 'secure_channel'), ('http://api.localhost:9000', 'insecure_channel')],
)
def test_the_control_plane_channel_follows_no_environment_proxy_and_keeps_the_sdks_options(
    monkeypatch, logs, base_url, constructor
):
    """The channel that carries the key reaches grpc with the proxy lookup off (the SDK's data plane comes later)."""
    sdk = pytest.importorskip('tenki_sandbox')
    transport = pytest.importorskip('tenki_sandbox._transport')
    grpc = pytest.importorskip('grpc')

    # The network boundary only: grpc's channel constructors note what each channel was built with, and dial nothing
    built = []

    def recorder(name):
        def build(target, *args, options=(), **kwargs):
            built.append((name, tuple(options)))
            return MagicMock()

        return build

    for name in ('secure_channel', 'insecure_channel'):
        monkeypatch.setattr(grpc, name, recorder(name))

    # The real SDK client in place of the stub this module loads the node with; the node's own code builds the rest
    glb, _ = _global(monkeypatch, {}, connection={'base_url': base_url})
    monkeypatch.setattr(mod, 'Client', sdk.Client)
    monkeypatch.setattr(mod, 'control_plane_rpc', shims.control_plane_rpc)
    glb.beginGlobal()

    assert [name for name, _ in built] == [constructor]  # one channel: the control plane's
    options = built[0][1]
    assert ('grpc.enable_http_proxy', 0) in options
    assert set(transport.CHANNEL_OPTIONS) <= set(options)  # the SDK's keepalive, user agent and reply size kept


def test_an_unparseable_endpoint_stops_startup_naming_the_field_before_a_client_exists(monkeypatch, logs):
    # No retired-name check stands in the way; the gateway's derivation names the field, as the SDK would refuse it
    with pytest.raises(Exception, match="connection's API URL is not a valid URL: check it"):
        _started(monkeypatch, connection={'base_url': 'https://[api.tenki.cloud'})
    assert not any('2027-01-01' in line for line in logs)


@pytest.mark.parametrize(
    ('base_url', 'gateway'),
    [
        ('https://api.luxor.ai', 'wss://sandbox-gateway.luxor.ai'),
        ('https://app.luxor.ai', 'wss://sandbox-gateway.luxor.ai'),
        ('https://luxor.example:8443/path', 'wss://sandbox-gateway.luxor.example:8443'),
        ('http://api.localhost:9000', 'ws://sandbox-gateway.localhost:9000'),
        ('api.luxor.ai', 'wss://sandbox-gateway.luxor.ai'),
        ('API.Luxor.AI:443', 'wss://sandbox-gateway.luxor.ai:443'),
    ],
)
def test_the_gateway_is_the_one_the_sdk_derives_and_never_the_environments(monkeypatch, base_url, gateway):
    """The node's gateway equals luxor-ai's own derivation with no variable set, whatever the variables say."""
    monkeypatch.setenv('LUXORAI_SANDBOX_GATEWAY_URL', 'wss://elsewhere.example')
    monkeypatch.setenv('TENKI_SANDBOX_GATEWAY_URL', 'wss://elsewhere.example')
    assert mod._gateway_url(base_url) == gateway
    transport = pytest.importorskip('tenki_sandbox._transport')
    monkeypatch.delenv('LUXORAI_SANDBOX_GATEWAY_URL')
    monkeypatch.delenv('TENKI_SANDBOX_GATEWAY_URL')
    assert transport.resolve_gateway_url(None, base_url) == gateway


def test_a_connections_gateway_is_passed_as_given_stripped(monkeypatch, logs):
    # The connection's gateway is where LUXORAI_SANDBOX_GATEWAY_URL / TENKI_SANDBOX_GATEWAY_URL would point; the node
    # reads neither
    monkeypatch.setenv('LUXORAI_SANDBOX_GATEWAY_URL', 'wss://elsewhere.example')
    _, built = _started(monkeypatch, connection={'gateway_url': '  wss://gw.acme.example:8443/edge  '})
    assert built[0]['gateway_url'] == 'wss://gw.acme.example:8443/edge'
    assert not any('gateway' in line for line in logs)


@pytest.mark.parametrize('blank', [None, '', '   '])
def test_a_blank_gateway_is_derived_from_the_endpoint(monkeypatch, logs, blank):
    connection = {'base_url': 'https://api.luxor.example'} | ({} if blank is None else {'gateway_url': blank})
    _, built = _started(monkeypatch, connection=connection)
    assert built[0]['gateway_url'] == 'wss://sandbox-gateway.luxor.example'
    assert not any('gateway' in line for line in logs)


def test_the_gateway_does_not_change_which_session_a_caller_keeps(monkeypatch, logs):
    # It changes where a session is reached, not which sessions the account holds
    gateway = {'gateway_url': 'wss://gw.acme.example'}
    assert _started(monkeypatch)[0].area == _started(monkeypatch, connection=gateway)[0].area


@pytest.mark.parametrize(
    'gateway',
    ['https://gw.acme.example', 'gw.acme.example', 'wss://', 'wss://[gw.acme.example', 'wss://gw.acme.example:99999'],
)
def test_a_gateway_that_is_not_a_websocket_url_with_a_host_is_warned_about(monkeypatch, logs, gateway):
    # The pipeline still starts, passing the value as given
    _, built = _started(monkeypatch, connection={'gateway_url': gateway})
    assert built[0]['gateway_url'] == gateway
    # A URL can carry a credential: the sentence is the fixed one, never repeating the value (a bare "wss://"
    # is in the fixed sentence's own example, so the sentence is compared whole)
    warned = [line for line in logs if 'gateway' in line]
    assert warned == [
        "tool_tenki: the Luxor Sandbox connection's sandbox gateway URL is not a sandbox gateway address: it needs a "
        'wss:// (or ws://) URL with a host, such as wss://sandbox-gateway.luxor.ai; leave it blank to derive it from '
        "the connection's API URL"
    ]


@pytest.mark.parametrize('gateway', ['wss://gw.acme.example', 'ws://localhost:9000', 'WSS://GW.Acme.Example/edge'])
def test_nothing_is_said_about_a_websocket_gateway(monkeypatch, logs, gateway):
    _started(monkeypatch, connection={'gateway_url': gateway})
    assert logs == []


def _no_control_plane(monkeypatch):
    """Record each control-plane connection the node would build (the one that carries the key)."""
    opened = []
    monkeypatch.setattr(mod, 'control_plane_rpc', lambda **kwargs: opened.append(kwargs) or _ControlPlane(**kwargs))
    return opened


@pytest.mark.parametrize(
    ('connection', 'retired'),
    [
        ({'apikey': 'tk_mock-tenki-placeholder-for-tests'}, 'Tenki key (tk_)'),
        ({'base_url': 'https://eu.tenki.cloud'}, 'points at eu.tenki.cloud'),
        ({'base_url': 'https://tenki.cloud'}, 'points at tenki.cloud,'),
    ],
)
def test_a_tenki_key_or_host_still_works_and_is_warned_about_before_luxor_retires_it(
    monkeypatch, logs, connection, retired
):
    _, built = _started(monkeypatch, connection=connection)
    assert built and built[0]['auth_token'] == connection.get('apikey', _KEY)
    assert built[0]['base_url'] == connection.get('base_url', 'https://api.luxor.ai')
    assert any(retired in line and 'stops working on 2027-01-01' in line for line in logs), logs
    assert any("Luxor Sandbox connection's" in line for line in logs), logs


@pytest.mark.parametrize('base_url', ['https://api.tenki.cloud', 'API.Tenki.Cloud:443', 'https://api.tenki.cloud/'])
def test_tenkis_api_host_is_swapped_for_luxors_so_a_deployed_pipeline_survives_the_retirement(
    monkeypatch, logs, base_url
):
    _, built = _started(monkeypatch, connection={'base_url': base_url})
    assert built[0]['base_url'] == 'https://api.luxor.ai'
    assert any('api.tenki.cloud' in line and 'connects to https://api.luxor.ai' in line for line in logs), logs


@pytest.mark.parametrize('blank', ['', '   ', None])
def test_a_connection_naming_no_api_url_reaches_luxors_public_api(monkeypatch, logs, blank):
    """Never an empty endpoint: given one, the SDK would read TENKI_API_ENDPOINT from the environment."""
    _, built = _started(monkeypatch, connection={'base_url': blank})
    assert built[0]['base_url'] == 'https://api.luxor.ai'
    assert built[0]['rpc'].base_url == 'https://api.luxor.ai'


@pytest.mark.parametrize(
    ('field', 'configured'),
    [
        ('max_duration_minutes', 100000),
        ('pause_retention_hours', 100000),
        ('exec_timeout_secs', 99999),
        ('exec_timeout_secs', 0),
        ('exec_timeout_secs', 'soon'),
        ('max_output_chars', 10),
        ('max_output_chars', 10**9),
        ('cpu_cores', 64),
        ('disk_size_gb', -3),
    ],
)
def test_integer_settings_outside_the_schema_stop_startup(monkeypatch, logs, field, configured):
    """The schema's type and range checks replace the old clamps: the resolver names the leaf."""
    from rocketlib.config import ConfigError

    glb, built = _global(monkeypatch, {field: configured})
    with pytest.raises(ConfigError, match=f'"{field}"'):
        glb.beginGlobal()
    assert built == []


@pytest.mark.parametrize(('field', 'configured'), [('memory_mb', 128), ('disk_size_gb', 1), ('cpu_cores', 0)])
def test_sizes_below_the_sdk_floor_stop_startup_unless_left_to_tenki(monkeypatch, logs, field, configured):
    """The schema admits 0 (leave it to Tenki) up to the cap; a non-zero value under the SDK's floor is refused here."""
    if configured == 0:
        assert getattr(_started(monkeypatch, {field: configured})[0], field) == 0
        return
    glb, _ = _global(monkeypatch, {field: configured})
    with pytest.raises(ValueError, match=f'tenki.{field} must be 0'):
        glb.beginGlobal()


def test_an_odd_memory_size_is_rounded_down(monkeypatch, logs):
    assert _started(monkeypatch, {'memory_mb': 4097})[0].memory_mb == 4096  # Tenki rejects odd sizes


@pytest.mark.parametrize(('exec_timeout', 'minutes', 'warns'), [(120, 60, False), (60, 1, True), (59, 1, False)])
def test_a_command_allowed_to_outlive_the_session_is_warned_about(monkeypatch, logs, exec_timeout, minutes, warns):
    cfg = {'exec_timeout_secs': exec_timeout, 'max_duration_minutes': minutes}
    _started(monkeypatch, cfg)
    assert any('can never finish' in line for line in logs) is warns


def test_a_key_without_the_lx_or_tk_prefix_is_used_with_a_warning(monkeypatch, logs):
    _, built = _started(monkeypatch, connection={'apikey': 'mock-key'})
    assert built[0]['auth_token'] == 'mock-key'
    assert any('starts with lx_' in line for line in logs)


def test_luxor_names_are_warned_about_by_none(monkeypatch, logs):
    _started(monkeypatch, connection={'base_url': 'https://luxor.example'})
    assert logs == []


@pytest.mark.parametrize(
    ('configured', 'published'),
    [
        (None, {'execution', 'filesystem', 'git'}),
        ([], {'execution', 'filesystem', 'git'}),
        (['all'], {'execution', 'filesystem', 'git'}),
        (['git', 'filesystem'], {'git', 'filesystem'}),
    ],
)
def test_tool_groups_choose_what_is_published(monkeypatch, logs, configured, published):
    assert _started(monkeypatch, {'toolGroups': configured})[0].tool_groups == published


@pytest.mark.parametrize('configured', [['typo'], ['git', 'typo'], ['Git'], 'execution, git', {'git': True}])
def test_tool_groups_outside_the_schema_stop_startup_instead_of_publishing_everything(monkeypatch, logs, configured):
    """The schema pins every entry to the groups this node implements; a typo or the wrong shape is a hard error."""
    from rocketlib.config import ConfigError

    glb, built = _global(monkeypatch, {'toolGroups': configured})
    with pytest.raises(ConfigError, match='toolGroups'):
        glb.beginGlobal()
    assert built == []


_GROUP_TOOLS = {
    'execution': {'run_command', 'run_code'},
    'filesystem': {'write_file', 'edit_file', 'read_file', 'list_files', 'make_directory', 'delete_path'},
    'git': {'git_clone', 'git_checkout', 'git_diff', 'git_log'},
}


@pytest.mark.parametrize('group', sorted(_GROUP_TOOLS))
def test_each_group_publishes_exactly_its_own_tools(monkeypatch, logs, group):
    inst, _ = _instance(monkeypatch, cfg={'toolGroups': [group]})
    assert set(inst._collect_tool_methods()) == _GROUP_TOOLS[group]


def test_every_tool_is_in_a_group_the_editor_offers(monkeypatch, logs):
    inst, _ = _instance(monkeypatch)
    assert set(inst._collect_tool_methods()) == set().union(*_GROUP_TOOLS.values())
    offered = {value for value, _ in _SERVICES['propertyDefinitions']['tenki.toolGroups']['items']['enum']}
    assert offered == mod.TOOL_GROUPS | {'all'}


def test_the_label_names_the_session_and_rides_in_its_metadata(monkeypatch, logs):
    _, client = _used(monkeypatch, _Session(), cfg={'label': 'agent-2'})
    [create] = client.created
    assert create['name'].startswith('rocketride-tool-tenki-agent-2-')
    assert create['metadata'] == {'created_by': 'rocketride', 'node': 'tool_tenki', 'label': 'agent-2'}


@pytest.mark.parametrize('label', ['My_Agent', 'Agent', '-a', 'a' * 33, 'team*a'])
def test_a_label_outside_lowercase_letters_digits_and_hyphens_stops_startup(monkeypatch, logs, label):
    # Dylan's review of 67a0b2f6: the rule is what was measured to work in a session name, and it comes before the
    # value, because the engine cuts a startup error at its first asterisk.
    glb, _ = _global(monkeypatch, {'label': label})
    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()
    assert str(refused.value).startswith('tenki.label must be 1 to 32 lowercase letters, digits or "-", starting')


def test_allowed_domains_are_sent_as_tenki_normalizes_them(monkeypatch, logs):
    _, client = _used(monkeypatch, _Session(), cfg={'allow_domains': ['PyPI.org.', '*.github.com', 'pypi.org']})
    assert client.created[0]['allow_domains'] == ['pypi.org', '*.github.com']


@pytest.mark.parametrize(
    'entry', ['https://pypi.org', 'pypi.org:443', 'under_score.org', '*.*.org', '10.0.0.0/8', 'ｐypi.org']
)
def test_an_allowlist_entry_tenki_refuses_stops_startup_naming_the_rule_first(monkeypatch, logs, entry):
    with pytest.raises(ValueError) as refused:
        mod._allowed_domains(['ok.org', entry])
    assert str(refused.value).startswith('tenki.allow_domains has an entry Luxor refuses (entry 2). Use bare hostnames')


@pytest.mark.parametrize(
    'entry',
    ['1.1.1.1', '127.1', '0x7f000001', '127.0.0.0x1', '*.10.0.0.1', '*.127.0.0.0x1', '*.0x7f000001', '1.2.3.4.5'],
)
def test_an_ip_address_in_the_allowlist_stops_startup_saying_the_filter_matches_hostnames(monkeypatch, logs, entry):
    # Dylan's review of #2950: hex and short forms are addresses too, and the API takes them, so the node says why.
    with pytest.raises(ValueError) as refused:
        mod._allowed_domains(['ok.org', entry])
    assert str(refused.value) == (
        "tenki.allow_domains lists an IP address (entry 2), which the sandbox's egress filter never matches: it "
        f'matches hostnames only, so list the hostname instead. Refused: {entry.lower()}'
    )


@pytest.mark.parametrize('host', ['0x100000000', '0x.0x1', '1.0x.0x1', '0X7F000001', '127.0.0.0x1'])
def test_a_hex_address_is_an_address_whatever_the_platform_inet_aton_says(monkeypatch, host):
    # glibc's inet_aton refuses 0x100000000 and an empty 0x part that macOS's reads; the shape decides on both.
    def refuse(_host):
        raise OSError('illegal IP address string passed to inet_aton')

    monkeypatch.setattr(mod.socket, 'inet_aton', refuse)
    assert mod._is_ip_address(host)


@pytest.mark.parametrize('host', ['0x', 'a.0x', '0x.org', '0xg', 'pypi.org'])
def test_a_hostname_shaped_like_hex_is_not_an_address_whatever_the_platform_inet_aton_says(monkeypatch, host):
    def refuse(_host):
        raise OSError('illegal IP address string passed to inet_aton')

    monkeypatch.setattr(mod.socket, 'inet_aton', refuse)
    assert not mod._is_ip_address(host)


def test_an_allowlist_with_an_address_and_a_refused_entry_names_both_in_one_error(monkeypatch, logs):
    # Joshua's review of #2950: an operator with both kinds fixes the config in one pass.
    with pytest.raises(ValueError) as refused:
        mod._allowed_domains(['ok.org', '*.10.0.0.1', '*.*.org', '127.1'])
    assert str(refused.value) == (
        'tenki.allow_domains has an entry Luxor refuses (entry 3). Use bare hostnames such as pypi.org, '
        'optionally starting with one wildcard label (an asterisk and a dot), with no scheme, path or port. '
        "It also lists IP addresses (entries 2, 4), which the sandbox's egress filter never matches: it matches "
        'hostnames only, so list the hostname instead. Refused: *.*.org; IP addresses: *.10.0.0.1, 127.1'
    )
    # The engine shows a startup error only up to its first asterisk, so the positions must come before it.
    assert '(entries 2, 4)' in str(refused.value).split('*', 1)[0]


def test_one_address_beside_a_refused_entry_is_named_in_the_singular(monkeypatch, logs):
    with pytest.raises(ValueError) as refused:
        mod._allowed_domains(['*.*.org', '127.1'])
    assert str(refused.value).endswith(
        "It also lists an IP address (entry 2), which the sandbox's egress filter never matches: it matches "
        'hostnames only, so list the hostname instead. Refused: *.*.org; IP address: 127.1'
    )


def test_a_refused_entry_is_named_by_its_place_in_the_list_as_configured(monkeypatch, logs):
    """A blank or repeated entry before it still counts: the engine cuts the error before the entry's own text."""
    allow = ['ok.org', '', 'ok.org', '*.10.0.0.1', ' ', '*.*.org']
    with pytest.raises(ValueError) as refused:
        mod._allowed_domains(allow)
    shown = str(refused.value).split('*', 1)[0]
    assert 'has an entry Luxor refuses (entry 6)' in shown
    assert 'It also lists an IP address (entry 4)' in shown


def test_a_hostname_that_only_looks_numeric_is_allowed(monkeypatch, logs):
    domains = ['1password.com', '0x.org', 'a1.b2.io', '*.0x.org']
    _, client = _used(monkeypatch, _Session(), cfg={'allow_domains': domains})
    assert client.created[0]['allow_domains'] == domains


def test_an_allowlist_entry_that_may_carry_a_credential_is_not_repeated(monkeypatch, logs):
    with pytest.raises(ValueError) as refused:
        mod._allowed_domains(['https://user:hunter2@host.org'])
    assert 'hunter2' not in str(refused.value) and 'may hold a credential' in str(refused.value)


@pytest.mark.parametrize(
    'entry',
    [
        'https://pypi.org',
        'pypi.org:443',
        'under_score.org',
        '*.*.org',
        '10.0.0.0/8',
        'ｐypi.org',
        '10.0.0.5',
        '127.1',
        '0x7f000001',
        '*.10.0.0.1',
        'https://user:hunter2@host.org',
        'a.' * 127 + 'com',
    ],
)
def test_an_allowlist_entry_the_node_refuses_stops_the_pipeline_before_it_starts(monkeypatch, logs, entry):
    """The entries' pattern refuses it while the config resolves: validate, publish and a start check that, not a call."""
    glb, _ = _global(monkeypatch, {'allow_domains': ['ok.org', entry]})
    with pytest.raises(ValueError, match=r'"allow_domains\[1\]" must be a bare hostname') as refused:
        glb.beginGlobal()
    assert 'hunter2' not in str(refused.value)


@pytest.mark.parametrize(
    'value', [{'pypi.org': True}, ['pypi.org', None], [f'h{i}.org' for i in range(257)]], ids=['dict', 'none', '257']
)
def test_an_allowlist_in_the_wrong_shape_or_too_long_stops_startup(monkeypatch, logs, value):
    glb, _ = _global(monkeypatch, {'allow_domains': value})
    with pytest.raises(ValueError, match='allow_domains'):
        glb.beginGlobal()


def test_secret_policies_need_an_allowlist_and_only_their_names_are_sent(monkeypatch, logs):
    glb, _ = _global(monkeypatch, {'secret_policies': ['github']})
    with pytest.raises(ValueError, match='allow_domains is empty'):
        glb.beginGlobal()
    cfg = {'secret_policies': ['github'], 'allow_domains': ['github.com']}
    _, client = _used(monkeypatch, _Session(), cfg=cfg)
    assert client.created[0]['secret_policies'] == ['github'] and 'secret_files' not in client.created[0]


@pytest.mark.parametrize('image', ['', 'acme/node-env'])
def test_the_create_request_carries_exactly_the_options_the_node_means_to_send(monkeypatch, logs, image):
    # Dylan's review of 67a0b2f6: with an image Tenki keeps the image's disk unless disk_size_gb is sent, so unset
    # sizing is not sent at all. Without an image Tenki's defaults (2 vCPU, 4096 MB, 5 GB) apply, as before.
    inst, client = _used(monkeypatch, _Session(), cfg={'image': image, 'max_duration_minutes': 90})
    [create] = client.created
    expected = {'max_duration', 'pause_retention', 'allow_inbound', 'allow_outbound', 'name', 'tags', 'metadata'}
    assert set(create) == expected | ({'image'} if image else set())
    assert (create['max_duration'], create['pause_retention']) == (5400, 24 * 3600)
    assert create['allow_inbound'] is False and create['allow_outbound'] is True
    assert create['tags'] == ['rocketride'] and create.get('image', '') == image


def test_sizing_is_sent_when_set(monkeypatch, logs):
    cfg = {'cpu_cores': 4, 'memory_mb': 8193, 'disk_size_gb': 20, 'image': 'acme/node-env'}
    _, client = _used(monkeypatch, _Session(), cfg=cfg)
    sizing = {key: client.created[0][key] for key in ('cpu_cores', 'memory_mb', 'disk_size_gb')}
    assert sizing == {'cpu_cores': 4, 'memory_mb': 8192, 'disk_size_gb': 20}


def test_different_session_settings_keep_different_sessions(monkeypatch, logs):
    # A caller's pipelines share a session only when every creation argument and the account are the same
    assert _started(monkeypatch)[0].area == _started(monkeypatch)[0].area
    assert _started(monkeypatch)[0].area != _started(monkeypatch, {'max_duration_minutes': 90})[0].area
    assert _started(monkeypatch)[0].area != _started(monkeypatch, {'image': 'acme/node-env'})[0].area


# ---------------------------------------------------------------------------
# Private repositories (git_auth_url and git_auth_secret)
# ---------------------------------------------------------------------------

_PRIVATE = {'secret_policies': ['github'], 'allow_domains': ['github.com'], 'git_auth_secret': 'GITHUB_BASIC'}


@pytest.mark.parametrize(
    ('url', 'prefix'),
    [
        (None, 'https://github.com/'),
        ('HTTPS://GitHub.com/acme', 'https://github.com/acme/'),
        ('https://github.com', 'https://github.com/'),
    ],
)
def test_the_private_prefix_is_kept_in_the_form_git_matches(monkeypatch, logs, url, prefix):
    glb, _ = _started(monkeypatch, {**_PRIVATE, 'git_auth_url': url})
    assert (glb.git_auth_url, glb.git_auth_secret) == (prefix, 'GITHUB_BASIC')


@pytest.mark.parametrize(
    ('cfg', 'refusal'),
    [
        # The setting's pattern refuses these while the config resolves, in its own words (never the value)
        ({'git_auth_url': 'https://u:p@github.com/'}, '"git_auth_url" must be an https URL'),
        ({'git_auth_url': 'https://github.com:8443/'}, 'must be an https URL'),
        ({'git_auth_url': 'http://github.com/'}, 'must be an https URL'),
        (
            {'git_auth_url': 'https://10.0.0.5/acme/'},
            '"git_auth_url" must be an https URL on a hostname, not an IP address',
        ),
        ({'git_auth_url': 'https://github.com/a/../b'}, 'must be an https URL'),
        ({'git_auth_url': 7}, 'expects string'),
        ({'git_auth_secret': '9lives'}, 'must be the name of a Luxor secret'),
        ({'git_auth_secret': 'ghp_' + 'a' * 36}, 'looks like a credential value'),
        ({'git_auth_secret': 'sk-ant-api03-abcdefgh12345678'}, 'looks like a credential value'),
        ({'git_auth_secret': 'lx_' + 'a1' * 12}, 'looks like a credential value'),
        ({'secret_policies': []}, 'secret_policies is empty'),
        ({'allow_domains': ['gitlab.com']}, 'which tenki.allow_domains does not list'),
        ({'allow_domains': ['*.github.com']}, 'which tenki.allow_domains does not list'),  # one label only
    ],
)
def test_a_private_clone_setting_that_cannot_work_stops_startup(monkeypatch, logs, cfg, refusal):
    glb, _ = _global(monkeypatch, {**_PRIVATE, **cfg})
    with pytest.raises(ValueError, match=refusal) as refused:
        glb.beginGlobal()
    assert 'ghp_' not in str(refused.value) and 'abcdefgh' not in str(refused.value) and 'u:p' not in str(refused.value)


@pytest.mark.parametrize(
    'url', ['http://github.com/', 'https://git.example.com:8443/', 'https://10.0.0.5/acme/', 'https://github.com/a b/']
)
@pytest.mark.parametrize('secret', [None, '', '   '], ids=['absent', 'empty', 'blank'])
def test_a_prefix_is_refused_even_with_no_secret_named(monkeypatch, logs, url, secret):
    """
    The breaking change the CHANGELOG lists: the setting's pattern holds whatever the secret is.

    The node reads the prefix only when a secret is named, so a pipeline with such a prefix and no secret ran before;
    a schema rule cannot read a sibling setting, so it is refused at validate, publish and start now.
    """
    cfg = {'git_auth_url': url}
    if secret is not None:
        cfg['git_auth_secret'] = secret
    glb, _ = _global(monkeypatch, cfg)
    with pytest.raises(ValueError, match='"git_auth_url" must be an https URL on a hostname'):
        glb.beginGlobal()


@pytest.mark.parametrize('secret', [None, ''], ids=['absent', 'empty'])
def test_with_no_secret_an_empty_or_good_prefix_still_starts(monkeypatch, logs, secret):
    """The way out the CHANGELOG names: clear the prefix, or make it an https URL on a hostname."""
    for url in ['', '   ', 'https://git.example.com/acme/']:
        cfg = {'git_auth_url': url}
        if secret is not None:
            cfg['git_auth_secret'] = secret
        glb, _ = _global(monkeypatch, cfg)
        glb.beginGlobal()
        assert (glb.git_auth_url, glb.git_auth_secret) == ('', '')


@pytest.mark.parametrize(
    ('url', 'refusal'),
    [
        ('https://u:p@github.com/', 'not shown'),
        ('https://github.com:8443/', 'must be an https URL'),
        ('https://10.0.0.5/acme/', 'is on 10.0.0.5, an IP address'),
        ('https://127.1/', 'is on 127.1, an IP address'),
        ('https://0x7f000001/', 'is on 0x7f000001, an IP address'),
    ],
)
def test_the_nodes_own_reader_refuses_a_prefix_it_cannot_use(url, refusal):
    """The node's reader still refuses what the setting's pattern refuses first, should a value ever reach it."""
    with pytest.raises(ValueError, match=refusal) as refused:
        mod._git_auth_url(url)
    assert 'u:p' not in str(refused.value)


@pytest.mark.parametrize('name', ['lx_github_basic', 'tk_github_basic', 'sk-shared-github', 'AKIA_LEGACY_POLICY'])
def test_a_secret_name_that_merely_begins_like_a_token_is_accepted(monkeypatch, logs, name):
    assert _started(monkeypatch, {**_PRIVATE, 'git_auth_secret': name})[0].git_auth_secret == name


def test_the_clone_description_says_which_private_repositories_can_be_cloned(monkeypatch, logs):
    inst, _ = _instance(monkeypatch, cfg={'git_auth_url': 'https://github.com/acme/'})
    assert 'Private repositories cannot be cloned' in inst.git_clone.__tool_meta__['description'](inst)
    inst, _ = _instance(monkeypatch, cfg={**_PRIVATE, 'git_auth_url': 'https://github.com/acme/'})
    expected = 'Private repositories under https://github.com/acme/ can be cloned'
    assert expected in inst.git_clone.__tool_meta__['description'](inst)


# ---------------------------------------------------------------------------
# The session: creation, warm-up, recovery, shutdown
# ---------------------------------------------------------------------------


def test_the_session_is_created_on_first_use_and_reused(monkeypatch, logs):
    inst, client = _instance(monkeypatch, _Session())
    assert client.created == []  # beginGlobal never provisions: sessions bill
    assert inst.list_files({})['session'] == 'created'
    assert 'session' not in inst.list_files({}) and len(client.created) == 1


def test_parallel_first_calls_create_one_session(monkeypatch, logs):
    inst, client = _instance(monkeypatch, _Session(), _Session('sb-2'))
    results = _parallel(*[lambda: inst.list_files({})] * 6)
    assert len(client.created) == 1 and [r.get('session') for r in results].count('created') == 1


def test_a_new_session_runs_one_bounded_home_lookup_before_its_first_call(monkeypatch, logs):
    session = _Session()
    inst, _ = _used(monkeypatch, session)
    inst.list_files({})
    assert [call for call in session.calls if call[0] == 'start'] == [('start', ('printenv', 'HOME'), 10)]


def test_a_home_lookup_that_never_starts_is_reported_and_tried_again(monkeypatch, logs):
    session, stalls = _Session(), [True]
    start = session.start
    session.start = lambda *argv, **kw: (
        _Process(session, argv, start='stalls')
        if argv == ('printenv', 'HOME') and stalls and stalls.pop()
        else start(*argv, **kw)
    )
    inst, _ = _instance(monkeypatch, session)
    assert "did not start the node's first command in time" in inst.list_files({})['error']
    assert inst.list_files({})['entries'] == []


def test_a_home_lookup_times_out_without_caching_the_old_home(monkeypatch, logs):
    session = _Session(home='/home/sandbox')
    start = session.start

    def time_out_once(*argv, **kwargs):
        session.start = start
        assert argv == ('printenv', 'HOME')
        return _Process(session, argv, result=_Result(argv=list(argv), timed_out=True))

    session.start = time_out_once
    inst, _ = _instance(monkeypatch, session)
    first = inst.list_files({})
    assert inst.list_files({})['path'] == '/home/sandbox'
    assert 'in time' in first['error']


def test_a_session_replaced_before_the_home_lookup_retries_on_the_new_one(monkeypatch, logs):
    old, fresh = _Session(home='/home/sandbox'), _Session('sb-2', home='/home/sandbox')
    inst, _ = _used(monkeypatch, old, fresh)
    holder = inst._session()
    get_session = holder._get_session

    def another_call_replaces_it(events):
        session = get_session(events)
        holder._get_session = get_session
        old.state = 'TERMINATED'
        assert inst.write_file({'path': 'a', 'content': 'x'})['session'] == 'replaced'
        return session

    holder._get_session = another_call_replaces_it
    result = inst.write_file({'path': '/home/sandbox/b', 'content': 'y'})
    assert result['session'] == 'replaced' and fresh.files['/home/sandbox/b'] == 'y'


def test_a_paused_session_is_resumed_never_replaced_warmed_up_again_and_the_call_retried(monkeypatch, logs):
    session = _Session(files={'/home/tenki/notes.txt': 'kept'})
    inst, client = _used(monkeypatch, session)
    session.state = 'PAUSED'
    assert inst.read_file({'path': 'notes.txt'}) == {
        'path': '/home/tenki/notes.txt',
        'content': 'kept',
        'truncated': False,
        'session': 'resumed',
    }
    assert session.calls.count('resume') == 1 and len(client.created) == 1
    assert [call for call in session.calls if call[0] == 'start'][-1] == ('start', ('printenv', 'HOME'), 10)


def test_a_call_caught_by_a_pause_in_flight_waits_for_it_then_resumes_and_is_retried(monkeypatch, logs):
    """Luxor is pausing the session (its max duration ran out): the pause is waited for, the session resumed, the call
    sent again, never failed for the one call that landed during the pause.
    """
    session = _Session(files={'/home/tenki/notes.txt': 'kept'})
    inst, client = _used(monkeypatch, session)
    session.state = 'PAUSING'

    assert inst.read_file({'path': 'notes.txt'}) == {
        'path': '/home/tenki/notes.txt',
        'content': 'kept',
        'truncated': False,
        'session': 'resumed',
    }
    assert ('wait_paused', 180) in session.calls and session.calls.count('resume') == 1
    assert len(client.created) == 1 and session.state == 'RUNNING'


def test_a_pause_that_reverts_leaves_the_session_running_and_the_call_is_retried(monkeypatch, logs):
    """The pause in flight failed and the session runs on: nothing is resumed, the call is sent again on it."""
    session = _Session(files={'/home/tenki/notes.txt': 'kept'})
    inst, client = _used(monkeypatch, session)
    session.state, session.pause_lands = 'PAUSING', 'RUNNING'

    assert inst.read_file({'path': 'notes.txt'})['content'] == 'kept'
    assert 'resume' not in session.calls and len(client.created) == 1


def test_a_session_still_pausing_when_the_wait_runs_out_fails_the_call_saying_so(monkeypatch, logs):
    """A pause that never lands within the SDK's wait fails the call as unavailable, the session neither resumed nor
    replaced.
    """
    session = _Session(files={'/home/tenki/notes.txt': 'kept'})
    inst, client = _used(monkeypatch, session)
    session.state, session.pause_lands = 'PAUSING', 'PAUSING'

    result = inst.read_file({'path': 'notes.txt'})
    assert 'still pausing' in result['error']
    assert 'resume' not in session.calls and len(client.created) == 1


def test_a_request_that_reconnects_to_a_pausing_session_resumes_it_before_its_first_call(monkeypatch, logs):
    """The caller's next request finds the session pausing: it waits for the pause and resumes it before it uses it."""
    session = _Session('sb-1', files={'/home/tenki/notes.txt': 'kept'})
    inst, client = _used(monkeypatch, session)
    inst.endInstance()
    session.state = 'PAUSING'

    following = _request(inst.IGlobal, inst.state)
    assert following.read_file({'path': 'notes.txt'})['content'] == 'kept'
    assert ('wait_paused', 180) in session.calls and session.calls.count('resume') == 1
    assert len(client.created) == 1


def test_a_parallel_wave_over_a_pause_that_reverts_retries_every_call(monkeypatch, logs):
    """Calls that failed together while a pause was in flight are all sent again once it reverts, nothing resumed."""
    session = _Session(files={'/home/tenki/a': '1'})
    inst, _ = _used(monkeypatch, session)
    session.state, session.pause_lands, session.barrier = 'PAUSING', 'RUNNING', threading.Barrier(3)
    results = _parallel(*[lambda: inst.read_file({'path': 'a'})] * 3)
    assert [r['content'] for r in results] == ['1'] * 3
    assert 'resume' not in session.calls and sum(1 for c in session.calls if c[0] == 'wait_paused') == 1


def test_a_parallel_wave_on_a_paused_session_resumes_it_once_and_every_call_says_so(monkeypatch, logs):
    session = _Session(files={'/home/tenki/a': '1'})
    inst, _ = _used(monkeypatch, session)
    session.state, session.barrier = 'PAUSED', threading.Barrier(4)
    results = _parallel(*[lambda: inst.read_file({'path': 'a'})] * 4)
    assert [(r['content'], r['session']) for r in results] == [('1', 'resumed')] * 4
    assert session.calls.count('resume') == 1


@pytest.mark.parametrize(
    'paused_error',
    [
        mod.SandboxError('dial guest-agent stream: failed to connect to vsock'),
        mod.TenkiFileNotFoundError('failed to read vsock CONNECT response: connect: no such file or directory'),
        mod.SessionNotFoundError('session not found'),
    ],
    ids=['unclassified', 'vsock-missing-file', 'not-found'],
)
def test_a_pause_reported_in_any_measured_form_is_resumed(monkeypatch, logs, paused_error):
    session = _Session(files={'/home/tenki/a': '1'})
    inst, _ = _used(monkeypatch, session)
    session.state, session.paused_error = 'PAUSED', paused_error
    assert inst.read_file({'path': 'a'})['session'] == 'resumed'


@pytest.mark.parametrize('state', ['TERMINATED', 'USER_SHUTDOWN', 'GONE'])
def test_an_ended_session_is_replaced_for_a_call_that_can_start_fresh(monkeypatch, logs, state):
    dead, fresh = _Session(), _Session('sb-2')
    inst, client = _used(monkeypatch, dead, fresh)
    dead.state = state
    result = inst.write_file({'path': 'a.txt', 'content': 'x'})
    assert (result['success'], result['session']) == (True, 'replaced')
    assert fresh.files == {'/home/tenki/a.txt': 'x'} and len(client.created) == 2
    assert ('close' in dead.calls) is (state != 'TERMINATED')  # closed even when reported not found: it may bill
    assert any('the next call starts a new, empty session' in line for line in logs)


@pytest.mark.parametrize(
    ('tool', 'args'),
    [
        ('read_file', {'path': 'a'}),
        ('list_files', {}),
        ('edit_file', {'path': 'a', 'old_text': 'x', 'new_text': 'y'}),
        ('delete_path', {'path': 'a'}),
        ('git_checkout', {'ref': 'main'}),
        ('git_diff', {}),
        ('git_log', {}),
    ],
)
def test_a_call_a_fresh_session_cannot_serve_says_the_session_ended_and_creates_nothing(monkeypatch, logs, tool, args):
    dead = _Session()
    inst, client = _used(monkeypatch, dead)
    dead.state = 'TERMINATED'
    result = getattr(inst, tool)(args)
    assert result['session'] == 'ended' and 'its files are gone' in result['error'] and len(client.created) == 1


def test_a_failure_the_state_does_not_explain_is_reported_as_it_is(monkeypatch, logs):
    session = _Session(fail={'list': mod.InvalidStateError('directory not empty')})
    inst, _ = _instance(monkeypatch, session)
    assert inst.list_files({})['error'] == 'directory not empty'
    assert session.calls.count('refresh') == 1 and 'resume' not in session.calls


def test_an_error_the_sdk_did_classify_costs_no_look_at_the_session(monkeypatch, logs):
    session = _Session()
    inst, _ = _instance(monkeypatch, session)
    assert inst.read_file({'path': 'vsock.txt'})['error'] == 'no such file or directory: /home/tenki/vsock.txt'
    assert 'refresh' not in session.calls
    assert inst.write_file({'path': 'vsock/a', 'content': 'x'})['success'] and '/home/tenki/vsock' in session.dirs


def test_a_plain_runtime_error_from_a_paused_sessions_start_goes_through_recovery(monkeypatch, logs):
    # Dylan's review of 67a0b2f6: Sandbox.start raises "sandbox data-plane endpoint unavailable" as a plain
    # RuntimeError, which used to be wrapped without a look at the session.
    session = _Session()
    inst, _ = _used(monkeypatch, session)
    session.state, session.paused_start_error = 'PAUSED', RuntimeError('sandbox data-plane endpoint unavailable')
    result = inst.run_command({'command': 'ls'})
    assert (result['exit_code'], result['session']) == (0, 'resumed')


def test_a_plain_runtime_error_on_a_running_session_is_an_error_result(monkeypatch, logs):
    inst, _ = _instance(monkeypatch, _Session(fail={'list': RuntimeError('sandbox run stream closed before exit')}))
    assert inst.list_files({})['error'] == 'sandbox run stream closed before exit'
    assert any('failed with RuntimeError' in line for line in logs)


def test_a_refused_resume_is_asked_again_while_the_session_still_waits(monkeypatch, logs):
    session = _Session(files={'/home/tenki/a': '1'})
    inst, _ = _used(monkeypatch, session)
    session.state, session.resume_refusals = 'PAUSED', 2
    assert inst.read_file({'path': 'a'})['session'] == 'resumed' and session.calls.count('resume') == 3


@pytest.mark.full
def test_a_resume_refused_for_the_whole_budget_is_reported_and_the_session_kept(monkeypatch, logs):
    monkeypatch.setattr(mod, '_RESUME_RETRY_SECS', 0.1)
    session = _Session()
    inst, client = _used(monkeypatch, session)
    session.state, session.resume_refusals = 'PAUSED', 10**6
    assert 'still being torn down' in inst.list_files({})['error']
    assert _held(inst) is session and len(client.created) == 1
    assert any('still being torn down' in line and 'not asked again' in line for line in logs)


@pytest.mark.full
def test_calls_queued_behind_a_resume_refused_for_the_whole_budget_ask_once_each(monkeypatch, logs):
    # Found in review of the rework: each queued call waited out a budget of its own, one after another under the
    # lock (four calls, eight minutes at the real 120 s).
    monkeypatch.setattr(mod, '_RESUME_RETRY_SECS', 1.0)
    session = _Session()
    inst, _ = _used(monkeypatch, session)
    session.state, session.resume_refusals, session.barrier = 'PAUSED', 10**6, threading.Barrier(4)
    budgets = []
    resume = mod.CallerSession._resume

    def recording_resume(self, session, budget):
        budgets.append(budget)
        return resume(self, session, budget)

    monkeypatch.setattr(mod.CallerSession, '_resume', recording_resume)
    results = _parallel(*[lambda: inst.list_files({})] * 4)
    assert all('still being torn down' in result['error'] for result in results)
    assert sorted(budgets) == [0, 0, 0, 1.0]
    assert session.calls.count('resume') <= 1.0 / 0.01 + 4


@pytest.mark.full
def test_calls_queued_behind_a_given_up_resume_that_tenki_carried_out_are_resumed(monkeypatch, logs):
    # Found in the second review: the last refused ask was carried out (the session went on to RESUMING), and the calls
    # queued behind it failed with the pause instead of waiting for the resume.
    monkeypatch.setattr(mod, '_RESUME_RETRY_SECS', 0.1)
    session = _Session()
    inst, _ = _used(monkeypatch, session)
    session.state, session.resume_refusals, session.barrier = 'PAUSED', 10**6, threading.Barrier(3)
    refresh = session.refresh

    def carried_out_after_all():
        if session.state == 'PAUSED' and any('not asked again' in line for line in logs):
            session.state = 'RESUMING'
        return refresh()

    session.refresh = carried_out_after_all
    results = _parallel(*[lambda: inst.list_files({})] * 3)
    assert sorted(result.get('session', 'error') for result in results) == ['error', 'resumed', 'resumed']


@pytest.mark.full
def test_a_pause_after_one_whose_resume_was_given_up_gets_a_budget_of_its_own(monkeypatch, logs):
    # Found in the second review: the give-up mark outlived a session that came back without the node's resume.
    monkeypatch.setattr(mod, '_RESUME_RETRY_SECS', 0.1)
    session = _Session()
    inst, _ = _used(monkeypatch, session)
    session.state, session.resume_refusals = 'PAUSED', 10**6
    assert 'still being torn down' in inst.list_files({})['error']
    session.state, session.resume_refusals = 'RUNNING', 0  # resumed from outside the node
    assert inst.list_files({})['entries'] == []
    session.state, session.resume_refusals = 'PAUSED', 2
    # The real budget: in 0.1 s a busy CI runner ran out of time for two refusals. A stale give-up mark still fails here,
    # since it leaves a budget of 0.
    monkeypatch.setattr(mod, '_RESUME_RETRY_SECS', 120)
    assert inst.list_files({})['session'] == 'resumed'


@pytest.mark.parametrize(('after', 'event'), [('RUNNING', 'resumed'), ('TERMINATED', 'replaced')])
def test_the_state_after_a_refused_resume_decides_what_happens(monkeypatch, logs, after, event):
    session = _Session(files={'/home/tenki/a': '1'})
    inst, _ = _used(monkeypatch, session, _Session('sb-2'))
    session.state = 'PAUSED'

    def refused():
        session.calls.append('resume')
        session.state = after
        raise mod.SandboxError('snapshot not yet durable on a reachable host')

    session.resume = refused
    assert inst.make_directory({'path': 'd'})['session'] == event and session.calls.count('resume') == 1


def test_a_resumed_session_that_does_not_come_up_is_reported_and_kept(monkeypatch, logs):
    session = _Session()
    inst, client = _used(monkeypatch, session)
    session.state, session.ready_error = 'PAUSED', TimeoutError('timeout waiting for sandbox')
    assert 'did not finish resuming' in inst.list_files({})['error'] and _held(inst) is session
    session.ready_error = None
    assert inst.list_files({})['entries'] == [] and len(client.created) == 1


@pytest.mark.parametrize(
    ('tool', 'args', 'event'),
    [('write_file', {'path': 'a', 'content': 'x'}, 'replaced'), ('read_file', {'path': 'a'}, 'ended')],
)
def test_a_session_that_ends_while_it_resumes_is_dropped(monkeypatch, logs, tool, args, event):
    session = _Session()
    inst, _ = _used(monkeypatch, session, _Session('sb-2'))
    session.state = 'PAUSED'
    session.wait_ready = lambda timeout=None: (
        setattr(session, 'state', 'TERMINATED'),
        _raise(RuntimeError('sandbox entered terminal state')),
    )
    assert getattr(inst, tool)(args)['session'] == event


@pytest.mark.parametrize(('tool', 'args'), [('read_file', {'path': 'a'}), ('run_command', {'command': 'ls'})])
def test_a_resumed_session_dropped_before_the_retry_is_not_swapped_for_a_fresh_one(monkeypatch, logs, tool, args):
    # Found in review of the rework: the retry fetched the session again, so it could run on a fresh, empty one, or
    # create one for a read, and still say "resumed".
    session = _Session(files={'/home/tenki/a': '1'})
    inst, client = _used(monkeypatch, session, _Session('sb-2'))
    session.state = 'PAUSED'
    holder = inst._session()
    recover = holder._recover

    def another_call_drops_it_right_after(*args):
        event = recover(*args)
        session.state, holder.session = 'TERMINATED', None  # between this call's recovery and its retry
        return event

    holder._recover = another_call_drops_it_right_after
    result = getattr(inst, tool)(args)
    assert 'error' in result and result['session'] == 'resumed' and len(client.created) == 1


def test_a_look_at_the_session_that_runs_past_its_deadline_is_not_the_calls_timeout(monkeypatch, logs):
    session = _Session()
    inst, _ = _used(monkeypatch, session)
    session.state = 'PAUSED'
    session.refresh = lambda: _raise(mod.CommandTimeoutError('Deadline Exceeded'))
    result = inst.run_command({'command': 'ls'})
    assert result['timed_out'] is False and 'recovering the sandbox ran past the deadline' in result['error']


def test_a_resume_that_runs_past_its_deadline_is_not_the_calls_timeout(monkeypatch, logs):
    # luxor-ai 1.5.2 raises ResumeWaitTimeoutError, not CommandTimeoutError, for a resume past the client deadline.
    session = _Session()
    inst, _ = _used(monkeypatch, session)
    session.state = 'PAUSED'
    monkeypatch.setattr(mod, '_RESUME_RETRY_SECS', 0)
    session.resume = lambda: _raise(mod.ResumeWaitTimeoutError('timeout waiting for sandbox sb-1 to resume'))
    result = inst.run_command({'command': 'ls'})
    assert result['timed_out'] is False and 'recovering the sandbox ran past the deadline' in result['error']
    assert 'reset_data_plane' in session.calls


def test_a_resume_past_its_deadline_that_lands_is_warmed_up_on_a_fresh_data_plane(monkeypatch, logs):
    # luxor-ai 1.5.2 raises ResumeWaitTimeoutError before it drops the pre-pause data-plane connection, though the
    # resume may still land (on another host), so the node drops it.
    session = _Session()
    inst, _ = _used(monkeypatch, session)
    session.state = 'PAUSED'

    def lands_late():
        session.calls.append('resume')
        session.state = 'RUNNING'
        raise mod.ResumeWaitTimeoutError('timeout waiting for sandbox sb-1 to resume')

    session.resume = lands_late
    assert inst.read_file({'path': 'notes.txt'})['session'] == 'resumed'
    after = session.calls[session.calls.index('resume') :]
    assert after.index('reset_data_plane') < after.index(('start', ('printenv', 'HOME'), 10))


def test_end_global_closes_the_client_and_no_callers_session(monkeypatch, logs):
    # A caller's session outlives the configuration's global: Luxor's max_duration and pause retention end it
    session = _Session()
    inst, client = _used(monkeypatch, session)
    inst.IGlobal.endGlobal()
    assert client.closed and inst.IGlobal.client is None
    assert session.state == 'RUNNING' and 'close' not in session.calls
    mod.IGlobal().endGlobal()  # endGlobal of a node that never started (config mode) is harmless


def test_end_global_logs_a_failed_client_close(monkeypatch, logs):
    inst, client = _instance(monkeypatch, close_error=mod.SandboxError('channel busy'))
    inst.IGlobal.endGlobal()
    assert client.closed and inst.IGlobal.client is None
    assert any('client close failed: channel busy' in line for line in logs)


# ---------------------------------------------------------------------------
# The caller's session on a shared IGlobal
# ---------------------------------------------------------------------------


def test_two_callers_on_one_global_get_two_sessions_and_never_each_others(monkeypatch, logs):
    # Step 1: one IGlobal, two callers, each with the state the server keeps for them
    client = _Client(_Session('sb-a'), _Session('sb-b'))
    glb, _ = _global(monkeypatch, {}, client)
    glb.beginGlobal()
    alice_state, bob_state = _FakeState(), _FakeState()
    alice, bob = _request(glb, alice_state), _request(glb, bob_state)

    # Step 2: each writes a file; each file lands in that caller's session only
    assert alice.write_file({'path': 'who.txt', 'content': 'alice'})['session'] == 'created'
    assert bob.write_file({'path': 'who.txt', 'content': 'bob'})['session'] == 'created'
    assert client.known['sb-a'].files == {'/home/tenki/who.txt': 'alice'}
    assert client.known['sb-b'].files == {'/home/tenki/who.txt': 'bob'}

    # Step 3: each caller's state names its own session, and each reads back its own file
    assert alice_state.get(_key(glb)) == 'sb-a' and bob_state.get(_key(glb)) == 'sb-b'
    assert alice.read_file({'path': 'who.txt'})['content'] == 'alice'
    assert bob.read_file({'path': 'who.txt'})['content'] == 'bob'


def test_a_callers_next_request_reconnects_to_the_same_session_and_creates_nothing(monkeypatch, logs):
    # Step 1: the first request creates the session and leaves a file; its end releases only the handle
    session = _Session('sb-1')
    inst, client = _instance(monkeypatch, session, _Session('sb-unused'))
    state = inst.state
    inst.write_file({'path': 'notes.txt', 'content': 'kept'})
    inst.endInstance()
    assert session.calls.count('release') == 1 and 'close' not in session.calls and session.state == 'RUNNING'

    # Step 2: the next request reconnects by the saved id: the same VM, no new session, no session change reported
    second = _request(inst.IGlobal, state)
    assert second.read_file({'path': 'notes.txt'}) == {
        'path': '/home/tenki/notes.txt',
        'content': 'kept',
        'truncated': False,
    }
    assert len(client.created) == 1 and client.got == ['sb-1'] and _held(second) is session


def test_a_reconnected_session_luxor_paused_is_resumed_through_the_recovery(monkeypatch, logs):
    # Luxor paused the caller's session at max_duration between two requests: the next request resumes it
    session = _Session('sb-1', files={'/home/tenki/notes.txt': 'kept'})
    inst, client = _used(monkeypatch, session)
    inst.endInstance()
    session.state = 'PAUSED'
    second = _request(inst.IGlobal, inst.state)
    result = second.read_file({'path': 'notes.txt'})
    assert (result['content'], result['session']) == ('kept', 'resumed')
    assert session.calls.count('resume') == 1 and len(client.created) == 1


def _ready_once_resumed(session):
    """Make ``session``'s wait for readiness end when a resume another request of the caller asked for lands."""

    def wait_ready(timeout=None):
        """Record the wait, which ends with the session running."""
        session.calls.append(('wait_ready', timeout))
        session.state = 'RUNNING'

    session.wait_ready = wait_ready


def test_a_reconnected_session_another_request_is_resuming_is_waited_for_before_its_first_command(monkeypatch, logs):
    """A request that reconnects while another request of the caller resumes the session waits for it to run."""
    # Step 1: the caller's session, which another request of the caller is resuming as this one reconnects
    session = _Session('sb-1', files={'/home/tenki/notes.txt': 'kept'})
    inst, client = _used(monkeypatch, session)
    inst.endInstance()
    session.state = 'RESUMING'
    _ready_once_resumed(session)

    # Step 2: while the session still resumes there is no data plane to start a command on
    start = session.start

    def start_once_running(*argv, **kwargs):
        """Start a command, refused as the SDK refuses it while the session still resumes."""
        if session.state == 'RESUMING':
            raise RuntimeError('sandbox data-plane endpoint unavailable')
        return start(*argv, **kwargs)

    session.start = start_once_running

    # Step 3: the call waits for the resume, then warms the session up and reads; it asks for no resume of its own
    second = _request(inst.IGlobal, inst.state)
    result = second.read_file({'path': 'notes.txt'})
    assert (result['content'], result['session']) == ('kept', 'resumed')
    waited = session.calls.index(('wait_ready', mod._READY_WAIT_SECS))
    assert ('start', ('printenv', 'HOME'), 10) in session.calls[waited:]
    assert 'resume' not in session.calls and len(client.created) == 1


def test_a_call_that_failed_while_another_request_resumes_the_session_waits_for_that_resume(monkeypatch, logs):
    """A call that failed in a pause another request of the caller is resuming waits for that resume and runs again."""
    # Step 1: this request's warm session, paused; by the time the failed call looks, another request of the caller
    # has asked for the resume
    session = _Session(files={'/home/tenki/a': '1'})
    inst, _ = _used(monkeypatch, session)
    session.state = 'PAUSED'
    refresh = session.refresh

    def resumed_by_another_request():
        """The session's state, which the other request's resume has moved on from paused."""
        if session.state == 'PAUSED':
            session.state = 'RESUMING'
        return refresh()

    session.refresh = resumed_by_another_request
    _ready_once_resumed(session)

    # Step 2: the call runs again once the resume landed, on a fresh data plane and after a new warm-up; this request
    # asks for no resume of its own
    result = inst.read_file({'path': 'a'})
    assert (result['content'], result['session']) == ('1', 'resumed')
    waited = session.calls.index(('wait_ready', mod._READY_WAIT_SECS))
    assert (
        'reset_data_plane' in session.calls[:waited] and ('start', ('printenv', 'HOME'), 10) in session.calls[waited:]
    )
    assert 'resume' not in session.calls


@pytest.mark.full
def test_a_parallel_call_waits_while_its_request_recovers_the_session_it_reconnected_to(monkeypatch, logs):
    """A call that comes in while its request recovers the reconnected session waits until the session runs."""
    # Step 1: the caller's session, which another request of the caller is resuming as this request reconnects
    session = _Session('sb-1', files={'/home/tenki/a': '1'})
    inst, client = _used(monkeypatch, session)
    inst.endInstance()
    session.state = 'RESUMING'
    _ready_once_resumed(session)

    # Step 2: every command start and every file read is noted with the state it met; a start is refused while the
    # session still resumes, as the SDK refuses it, while a read is not, so only its note shows when it ran
    start, met, started = session.start, [], threading.Event()
    read_bytes, read_met = session.fs.read_bytes, []

    def start_noting_the_state(*argv, **kwargs):
        """Note the state the start met, then start, refused while the session still resumes."""
        met.append(session.state)
        started.set()
        if session.state == 'RESUMING':
            raise RuntimeError('sandbox data-plane endpoint unavailable')
        return start(*argv, **kwargs)

    def read_noting_the_state(path):
        """Note the state the read met, then read."""
        read_met.append(session.state)
        return read_bytes(path)

    session.start, session.fs.read_bytes = start_noting_the_state, read_noting_the_state

    # Step 3: as the first call turns to the recovery, a second call of the request comes in. The recovery goes on only
    # once that call has asked for the session, so the two overlap however the threads are scheduled, and after
    # giving it a second in which a call that did not wait would start a command on the resuming session
    second = _request(inst.IGlobal, inst.state)
    holder = second._session()
    recover, get_session = holder._recover, holder._get_session
    parallel, results, overlapped, asked = [], {}, [], threading.Event()

    def asking_for_the_session(events):
        """Note that the second call asks for the session, then ask for it."""
        if parallel and threading.current_thread() is parallel[0]:
            asked.set()
        return get_session(events)

    def with_a_second_call_coming_in(*args):
        """Start the second call, wait until it asks for the session, give it a second to start a command, recover."""
        if not parallel:
            parallel.append(threading.Thread(target=lambda: results.update(b=second.read_file({'path': 'a'}))))
            parallel[0].start()
            overlapped.append(asked.wait(timeout=5))
            started.wait(timeout=1)
        return recover(*args)

    holder._get_session, holder._recover = asking_for_the_session, with_a_second_call_coming_in
    first = second.read_file({'path': 'a'})
    parallel[0].join(timeout=10)

    # Step 4: the second call asked for the session before the recovery went on; both calls read the file once it
    # ran, the one warm-up ran once the resume landed, and nothing asked for a resume
    assert overlapped == [True]
    assert (first['content'], first['session']) == ('1', 'resumed')
    assert results['b']['content'] == '1'
    assert read_met == ['RUNNING', 'RUNNING']
    assert met == ['RUNNING']
    assert 'resume' not in session.calls and len(client.created) == 1


@pytest.mark.parametrize('state', ['TERMINATED', 'USER_SHUTDOWN', 'GONE'])
def test_a_session_luxor_ended_or_discarded_is_recreated_and_the_new_id_saved(monkeypatch, logs, state):
    # Step 1: the caller's saved session was terminated, or discarded after the pause retention
    old, new = _Session('sb-old'), _Session('sb-new')
    inst, client = _used(monkeypatch, old, new)
    inst.endInstance()
    old.state = state

    # Step 2: the next request creates a new session and saves its id in place of the old one
    second = _request(inst.IGlobal, inst.state)
    assert second.list_files({})['session'] == 'created'
    assert len(client.created) == 2 and inst.state.get(_key(inst.IGlobal)) == 'sb-new'


def test_the_saved_id_is_kept_for_one_running_stretch_plus_the_pause_retention(monkeypatch, logs):
    inst, _ = _used(monkeypatch, _Session(), cfg={'max_duration_minutes': 30, 'pause_retention_hours': 2})
    assert inst.state.ttls[_key(inst.IGlobal)] == 30 * 60 + 2 * 3600
    # A retention longer than node state keeps a value is cut to its seven days
    inst, _ = _used(monkeypatch, _Session(), cfg={'pause_retention_hours': 24 * 30})
    assert inst.state.ttls[_key(inst.IGlobal)] == 7 * 24 * 3600


@pytest.mark.parametrize('held', [True, False])
def test_a_resume_saves_the_id_again_for_the_new_running_stretch(monkeypatch, logs, held):
    """A resume starts a new running stretch, so the saved id is saved again after it, not only when the request began.

    ``held``: Luxor paused the session during a request that already holds it, or between two requests, so the
    next one reconnects (saving the id) and then resumes it.
    """
    # Step 1: the caller's session, created and used, then paused at max_duration during this request or after it
    session = _Session('sb-1', files={'/home/tenki/a': '1'})
    inst, _ = _used(monkeypatch, session, cfg={'max_duration_minutes': 1, 'pause_retention_hours': 1})
    if not held:
        inst.endInstance()
        inst = _request(inst.IGlobal, inst.state)
    session.state = 'PAUSED'

    # Step 2: every save of the id is noted in the session's own record, so it is ordered against the resume
    put = inst.state.put

    def put_noting_the_save(key, value, ttl=None):
        """Note the save among the session's calls, then save."""
        session.calls.append(('saved', value, ttl))
        put(key, value, ttl)

    inst.state.put = put_noting_the_save

    # Step 3: the call resumes the session, and the id is saved after the resume for a whole lifetime from it
    result = inst.read_file({'path': 'a'})
    assert (result['content'], result['session']) == ('1', 'resumed')
    resumed = session.calls.index('resume')
    assert ('saved', 'sb-1', 60 + 3600) in session.calls[resumed:]
    assert inst.state.get(_key(inst.IGlobal)) == 'sb-1'
    assert not any('could not keep' in line for line in logs)


def test_a_resume_given_up_on_that_lands_after_all_saves_the_id_again(monkeypatch, logs):
    """R97: the next call finds the session running and only warms it up; the landed resume still renews the id."""
    # A pause the node's resume gives up on (the SDK's wait times out and the session still reads RESUMING)
    session = _Session('sb-1', files={'/home/tenki/a': '1'})
    inst, _ = _used(monkeypatch, session, cfg={'max_duration_minutes': 1, 'pause_retention_hours': 1})
    session.state = 'PAUSED'
    monkeypatch.setattr(mod, '_RESUME_RETRY_SECS', 0)

    def slow_resume():
        session.calls.append('resume')
        session.state = 'RESUMING'
        raise mod.ResumeWaitTimeoutError('timeout waiting for sandbox sb-1 to resume')

    session.resume = slow_resume
    put = inst.state.put

    def noting(key, value, ttl=None):
        session.calls.append(('saved', value, ttl))
        put(key, value, ttl)

    inst.state.put = noting
    assert 'error' in inst.read_file({'path': 'a'})

    # Luxor finishes the resume; the next call warms the session up and reads the file
    session.state = 'RUNNING'
    session.calls.append('landed')
    assert inst.read_file({'path': 'a'})['content'] == '1'

    # The id is saved for a lifetime from the landed resume (max duration plus pause retention)
    landed = session.calls.index('landed')
    assert ('saved', 'sb-1', 60 + 3600) in session.calls[landed:]


def test_two_first_requests_of_one_caller_keep_one_session(monkeypatch, logs):
    # Step 1: while this request creates its session, a concurrent request of the same caller saves one first
    state = _FakeState()
    other = _Session('sb-other')
    holder = {}

    def created_while_another_request_saved_first():
        holder['client'].known['sb-other'] = other
        state.put(_key(holder['glb']), 'sb-other')

    mine = _Session('sb-mine')
    original_create = _Client.create

    def create(self, **kwargs):
        created_while_another_request_saved_first()
        return original_create(self, **kwargs)

    monkeypatch.setattr(_Client, 'create', create)
    inst, client = _instance(monkeypatch, mine, state=state)
    holder['client'], holder['glb'] = client, inst.IGlobal

    # Step 2: this request uses the winner and closes its own
    assert inst.write_file({'path': 'a.txt', 'content': 'x'})['success'] is True
    assert other.files == {'/home/tenki/a.txt': 'x'} and mine.state == 'TERMINATED'
    assert state.get(_key(inst.IGlobal)) == 'sb-other'


class _RefusingState(_FakeState):
    """A caller's state whose save of a session id fails, after storing it or before."""

    def __init__(self, *, stores):
        """Fail every put; ``stores`` says whether the value lands first (an answer lost after the write)."""
        super().__init__()
        self.stores = stores

    def put(self, key, value, ttl=None):
        """Store the value only when the failure comes after the write, then fail."""
        if self.stores:
            super().put(key, value, ttl)
        raise RuntimeError('state.put: the server did not answer')


@pytest.mark.parametrize('stores', [False, True])
def test_a_session_whose_claim_failed_is_closed_unless_its_id_was_saved(monkeypatch, logs, stores):
    """A created session no saved id names is closed when its claim fails; one the failed save stored keeps running."""
    # Step 1: a first request whose save of the new session's id raises
    session = _Session('sb-new')
    inst, _ = _instance(monkeypatch, session, state=_RefusingState(stores=stores))

    # Step 2: the call fails with the save's error, and the request holds no session
    assert 'did not answer' in inst.list_files({}).get('error', '')
    assert _held(inst) is None

    # Step 3: unsaved, the session is closed at once; saved, it is the caller's and keeps running, without this
    # request's handle on it
    assert session.state == ('RUNNING' if stores else 'TERMINATED')
    assert session.calls.count('release') == (1 if stores else 0)

    # Step 4: the cleanup leaves the caller's state as the save left it: naming the session that keeps running, or
    # naming none
    assert inst.state.get(_key(inst.IGlobal)) == ('sb-new' if stores else None)


class _UnreadableState(_RefusingState):
    """A caller's state that stops answering once a save fails, so the saved id cannot be read either."""

    def __init__(self):
        """Answer until the first save, which fails without storing."""
        super().__init__(stores=False)
        self.down = False

    def put(self, key, value, ttl=None):
        """Fail, and stop answering reads from now on."""
        self.down = True
        super().put(key, value, ttl)

    def get(self, key, default=None):
        """The stored value, until a save has failed."""
        if self.down:
            raise RuntimeError('state.get: the server did not answer')
        return super().get(key, default)


def test_a_session_whose_claim_cannot_be_read_back_keeps_running_without_the_requests_handle(monkeypatch, logs):
    """A created session whose save failed, and whose saved id cannot be read, is left to its lifetime, its handle freed."""
    # Step 1: a first request whose save fails, after which the caller's state cannot be read
    session = _Session('sb-new')
    inst, _ = _instance(monkeypatch, session, state=_UnreadableState())

    # Step 2: the call fails with the save's own error, not the failed read-back's; the session runs on, and this
    # request let go of its handle
    assert inst.list_files({}).get('error') == 'state.put: the server did not answer'
    assert session.state == 'RUNNING' and session.calls.count('release') == 1 and _held(inst) is None


def test_a_late_renewal_never_writes_back_an_id_another_request_replaced(monkeypatch, logs):
    """A reconnect's renewal of the saved id writes only while the id still names the session it reconnected to."""
    # Step 1: the caller's session S, saved; a reconnect finds it running
    session = _Session('sb-1')
    inst, _ = _used(monkeypatch, session)
    state, glb = inst.state, inst.IGlobal
    holder = mod.CallerSession(glb, state, _key(glb))

    # Step 2: before the renewal, another request of the caller saved its new session T in S's place
    get = glb.client.get

    def replaced_meanwhile(sid):
        """Answer S, as it was running when looked up, once T has been saved in its place."""
        found = get(sid)
        state.put(_key(glb), 'sb-2')
        return found

    glb.client.get = replaced_meanwhile
    assert holder._reconnect('sb-1') is session

    # Step 3: the late renewal left T in place
    assert state.get(_key(glb)) == 'sb-2'


def test_edits_of_one_file_from_two_requests_of_the_caller_keep_both_changes(monkeypatch, logs):
    """Two requests of one caller on one session take the same lock for one file, so neither edit drops the other."""
    # Step 1: the caller's session with one file; a second request reconnects to it
    session = _Session('sb-1', files={'/home/tenki/a': 'x = 1\ny = 1\n'})
    first, _ = _used(monkeypatch, session)
    second = _request(first.IGlobal, first.state)
    second.list_files({})
    assert _held(second) is session

    # Step 2: the first edit to read holds its read until the other edit asks for the same file's lock, so the two
    # meet at the lock however the threads are scheduled
    meeting = _MeetAtTheFileLock(first.state, session.fs.read_bytes)
    session.fs.read_bytes = meeting.read
    results = _parallel(
        lambda: first.edit_file({'path': 'a', 'old_text': 'x = 1', 'new_text': 'x = 10'}),
        lambda: second.edit_file({'path': 'a', 'old_text': 'y = 1', 'new_text': 'y = 10'}),
    )

    # Step 3: the second edit waited for the first's lock, both succeeded, and the file holds both changes
    assert meeting.met
    assert all(result['success'] for result in results), results
    assert session.files['/home/tenki/a'] == 'x = 10\ny = 10\n'


def test_nothing_of_a_caller_is_left_on_the_global(monkeypatch, logs):
    # After two callers' calls, the IGlobal holds only its configuration's client and settings
    client = _Client(_Session('sb-a'), _Session('sb-b'))
    glb, _ = _global(monkeypatch, {}, client)
    glb.beginGlobal()
    before = dict(vars(glb))
    for _ in range(2):
        inst = _request(glb)
        inst.write_file({'path': 'a.txt', 'content': 'x'})
        inst.endInstance()
    assert vars(glb) == before
    assert not any(isinstance(value, _Session) for value in vars(glb).values())
    assert not hasattr(glb, 'session') and not hasattr(glb, 'path_locks') and not hasattr(glb, '_resumes')


def test_end_of_a_failed_request_releases_its_handle(monkeypatch, logs):
    session = _Session(fail={'list': mod.InvalidStateError('directory not empty')})
    inst, _ = _instance(monkeypatch, session)
    assert inst.list_files({})['error'] == 'directory not empty'
    inst.endInstance()
    assert session.calls.count('release') == 1 and session.state == 'RUNNING' and inst._caller_session is None


def test_a_request_that_never_used_the_session_looks_nothing_up(monkeypatch, logs):
    inst, client = _instance(monkeypatch)
    inst.endInstance()
    assert client.got == [] and client.created == [] and inst.state.values == {}


def test_the_node_passes_its_lints():
    lint_script = _ROOT / 'scripts' / 'lint-node-code.py'
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_tenki', lint_script)
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    assert [str(finding) for finding in lint.lint_node(_NODES_SRC / 'nodes' / 'tool_tenki')] == []


def test_a_create_that_left_a_sandbox_running_closes_it(monkeypatch, logs):
    carried = _Session('sb-half')
    inst, _ = _instance(monkeypatch, create_error=mod.WaitReadyFailedError('not ready', carried))
    assert 'not ready' in inst.list_files({})['error'] and carried.state == 'TERMINATED'
    record = SimpleNamespace(id='sb-t', state='RUNNING')
    inst, client = _instance(monkeypatch, create_error=mod.TemplateRuntimeFailedError('runtime failed', record))
    inst.list_files({})
    assert client.fetched['sb-t'].state == 'TERMINATED'


@pytest.mark.parametrize(
    ('error', 'cfg', 'says', 'logged'),
    [
        (mod.PermissionDeniedError('API key requires Secrets access'), _PRIVATE, 'needs Secrets access', 'Secrets'),
        (mod.QuotaExceededError('max concurrent jobs reached (limit: 5)'), {}, 'limit of the Luxor', "workspace's"),
        (mod.PermissionDeniedError('API key requires Secrets access'), {}, 'API key requires Secrets access', None),
    ],
)
def test_a_refused_create_is_explained_to_the_agent_and_logged_once(monkeypatch, logs, error, cfg, says, logged):
    inst, _ = _instance(monkeypatch, create_error=error, cfg=cfg)
    assert says in inst.list_files({})['error']
    inst.list_files({})
    assert sum(1 for line in logs if logged and logged in line) == (1 if logged else 0)


def test_every_file_call_is_sent_with_the_deadline(monkeypatch, logs):
    session = _Session(files={'/home/tenki/a': 'x'})
    inst, _ = _instance(monkeypatch, session, cfg={'exec_timeout_secs': 90})
    inst.read_file({'path': 'a'})
    inst.write_file({'path': 'b', 'content': 'y'})
    inst.list_files({})
    inst.make_directory({'path': 'd'})
    inst.delete_path({'path': 'd'})
    assert {name for name, _ in session.deadlines} == shims.UNARY_FILE_CALLS
    # A change made under its file's lock ends before the lock's lease does, which is shorter than the deadline
    locked = [timeout for name, timeout in session.deadlines if name in ('write_file', 'remove')]
    assert {timeout for name, timeout in session.deadlines if name not in ('write_file', 'remove')} == {90}
    # The 0.1 allows for rounding: the timeout is a deadline minus the clock, which can come out a hair over
    cap = mod.STATE_LOCK_LEASE - mod._LEASE_MARGIN_SECS + 0.1
    assert locked and all(0 < timeout <= cap for timeout in locked)


def test_a_locked_call_on_a_clock_that_has_not_moved_gets_the_lease_bound_and_no_more(monkeypatch, logs):
    # A coarse clock (Windows) reads the same value at the lock and at the call; at this reading
    # ``now + lease - margin - now`` rounds above the bound, so the time left is counted from the start
    monkeypatch.setattr(time, 'monotonic', lambda: 131068.679244633)
    session = _Session()
    inst, _ = _instance(monkeypatch, session, cfg={'exec_timeout_secs': 90})
    inst.write_file({'path': 'b', 'content': 'y'})
    locked = [timeout for name, timeout in session.deadlines if name == 'write_file']
    assert locked == [mod.STATE_LOCK_LEASE - mod._LEASE_MARGIN_SECS]


def test_a_session_whose_file_calls_cannot_be_bounded_is_closed_instead_of_used(monkeypatch, logs):
    session = _Session()
    del session.fs._rpc
    inst, _ = _instance(monkeypatch, session)
    assert 'cannot put a deadline on file calls' in inst.list_files({})['error'] and session.state == 'TERMINATED'


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'args',
    [
        {},
        {'command': ''},
        {'command': '  '},
        {'command': 3},
        {'command': 'ls', 'cwd': 3},
        {'command': 'ls', 'cwd': '/tmp'},
    ],
)
def test_run_command_refuses_bad_input_without_touching_the_sandbox(monkeypatch, logs, args):
    inst, client = _instance(monkeypatch)
    with pytest.raises(ValueError):
        inst.run_command(args)
    assert client.created == []


def test_run_command_runs_a_login_shell_under_a_marker_of_its_own_with_the_timeout(monkeypatch, logs):
    session = _Session()
    inst, _ = _instance(monkeypatch, session, cfg={'exec_timeout_secs': 33})
    inst.run_command({'command': 'make', 'cwd': 'src/app'})
    inst.run_command({'command': 'ls'})
    assert session.commands() == [('bash', '-lc', 'cd /home/tenki/src/app || exit 1\nmake'), ('bash', '-lc', 'ls')]
    first, second = session.runs
    assert first.marker.startswith('TOOL_TENKI_RUN=') and first.marker != second.marker
    assert [call for call in session.calls if call[0] == 'start'][-1][2] == 33


_NEEDS_BASH = pytest.mark.skipif(sys.platform == 'win32' or not shutil.which('bash'), reason='runs in the Linux VM')


@_NEEDS_BASH
@pytest.mark.parametrize('command', ['true; echo ran', 'false || echo ran', 'true\necho ran'])
def test_a_cwd_that_does_not_exist_stops_the_whole_command(monkeypatch, logs, tmp_path, command):
    session = _Session()
    inst, _ = _instance(monkeypatch, session)
    inst.run_command({'command': command, 'cwd': 'no-such-folder'})
    ((_, _, script),) = session.commands()
    env = {**os.environ, 'LC_ALL': 'C'}  # bash's message in English
    done = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=60, cwd=tmp_path, env=env)
    assert (done.returncode, done.stdout) == (1, '')
    assert 'No such file or directory' in done.stderr


def test_a_command_result_reports_exit_code_output_and_timeout(monkeypatch, logs):
    result = _Result(argv=['bash'], exit_code=3, stdout=b'out', stderr=b'err', timed_out=True)
    inst, _ = _instance(monkeypatch, _Session(script=lambda argv: {'result': result}))
    assert inst.run_command({'command': 'x'}) == {
        'exit_code': 3,
        'stdout': 'out',
        'stderr': 'err',
        'timed_out': True,
        'truncated': False,
        'session': 'created',
    }


def test_both_streams_share_the_cap_and_stderr_keeps_half(monkeypatch, logs):
    result = _Result(argv=['bash'], stdout=b'o' * 5000, stderr=b'e' * 5000)
    inst, _ = _instance(monkeypatch, _Session(script=lambda argv: {'result': result}), cfg={'max_output_chars': 1000})
    output = inst.run_command({'command': 'x'})
    assert (len(output['stdout']), len(output['stderr']), output['truncated']) == (500, 500, True)


@pytest.mark.parametrize(
    ('process', 'timed_out', 'says'),
    [
        ({'stalls': True}, True, 'reported no result within 150s'),
        ({'start': 'stalls', 'pid': False}, False, 'did not start the command in time'),  # not its timeout (point F)
    ],
)
def test_a_command_with_no_start_or_no_result_in_time_is_cancelled(monkeypatch, logs, process, timed_out, says):
    session = _Session(script=lambda argv: process)
    inst, _ = _instance(monkeypatch, session)
    result = inst.run_command({'command': 'x'})
    assert (result['timed_out'], result['exit_code']) == (timed_out, -1) and says in result['error']
    assert ('kill', 'bash') in session.calls and len(session.commands()) == 1


def test_code_commands_and_files_use_the_sessions_home(monkeypatch, logs):
    session = _Session(home='/home/sandbox')
    inst, _ = _instance(monkeypatch, session)
    assert inst.run_code({'code': 'print(1)'})['exit_code'] == 0
    assert inst.run_code({'code': 'console.log(1)', 'language': 'javascript'})['exit_code'] == 0
    inst.run_command({'command': 'pwd', 'cwd': '/home/tenki/my app'})  # a saved path from the first image
    py, js, shell = session.commands()
    assert py[-1].startswith('/home/sandbox/.tenki-run-') and js[-1].startswith('/home/sandbox/.tenki-run-')
    assert session.files == {} and shell == ('bash', '-lc', "cd '/home/sandbox/my app' || exit 1\npwd")
    assert inst.write_file({'path': '~/a', 'content': 'kept'})['path'] == '/home/sandbox/a'
    assert inst.read_file({'path': '/home/sandbox/a'})['content'] == 'kept'
    for path in ('/home/sandbox', '/home/sandbox/a/..', '/home/tenki', '/home/sandboxX', '../sandbox/a'):
        with pytest.raises(ValueError):
            inst.delete_path({'path': path})


def test_the_new_home_is_not_a_second_root_on_the_first_image(monkeypatch, logs):
    session = _Session()
    inst, _ = _instance(monkeypatch, session)
    with pytest.raises(ValueError, match='/home/tenki'):
        inst.run_command({'command': 'pwd', 'cwd': '/home/sandbox/app'})
    assert session.commands() == []


@pytest.mark.parametrize(('home', 'exit_code'), [('/root', 0), ('', 0), ('/home/sandbox', 1)])
def test_a_custom_image_keeps_plain_commands_and_the_old_path_limit(monkeypatch, logs, home, exit_code):
    session = _Session(home=home)
    session.home_exit_code = exit_code
    inst, _ = _instance(monkeypatch, session, cfg={'image': 'acme/node-env'})
    assert inst.run_command({'command': 'ls'})['exit_code'] == 0
    assert session.commands()[-1] == ('bash', '-lc', 'ls')
    inst.run_command({'command': 'pwd', 'cwd': 'app'})
    assert session.commands()[-1] == ('bash', '-lc', 'cd /home/tenki/app || exit 1\npwd')
    with pytest.raises(ValueError):
        inst.delete_path({'path': '/root/a'})


def test_run_code_writes_the_code_to_a_fresh_file_runs_it_and_removes_it(monkeypatch, logs):
    session = _Session()
    inst, _ = _instance(monkeypatch, session)
    inst.run_code({'code': 'print(1)'})
    inst.run_code({'code': 'console.log(1)', 'language': 'javascript'})
    py, js = session.commands()
    assert py[:5] == ('bash', '-lc', 'exec "$@"', 'bash', 'python3') and py[5].endswith('.py')
    assert js[4] == 'node' and js[5].endswith('.js') and py[5] != js[5] and session.files == {}


@pytest.mark.parametrize(
    'args', [{}, {'code': ' '}, {'code': 'x', 'language': 'typescript'}, {'code': 'x', 'language': 3}]
)
def test_run_code_refuses_bad_input_without_touching_the_sandbox(monkeypatch, logs, args):
    inst, client = _instance(monkeypatch)
    with pytest.raises(ValueError):
        inst.run_code(args)
    assert client.created == []


def test_run_code_returns_its_result_even_if_the_cleanup_fails(monkeypatch, logs):
    inst, _ = _instance(monkeypatch, _Session(fail={'remove': mod.SandboxError('remove failed')}))
    assert inst.run_code({'code': 'print(1)'})['exit_code'] == 0


@pytest.mark.parametrize(
    ('tool', 'args'), [('run_command', {'command': 'git push'}), ('run_code', {'code': 'print(1)'})]
)
@pytest.mark.parametrize(
    'process',
    [
        {'run_error': mod.SessionTerminatedError(_CUT)},
        # Dylan's review of 67a0b2f6: the run failed right after its started frame, so close_stdin raised.
        {'start': mod.SessionTerminatedError(_CUT)},
    ],
    ids=['cut-mid-run', 'failed-right-after-start'],
)
def test_a_command_that_started_before_a_pause_is_not_run_again(monkeypatch, logs, tool, args, process):
    session = _pause_on_first_run(_Session(), **process)
    inst, client = _instance(monkeypatch, session)
    result = getattr(inst, tool)(args)
    assert len(session.commands()) == 1 and session.calls.count('resume') == 1
    assert (result['session'], result['exit_code'], result['timed_out']) == ('resumed', -1, False)
    assert 'cut off part-way and was not run again, so part of its work may be done' in result['error']
    assert inst.run_command({'command': 'ls'})['exit_code'] == 0 and len(client.created) == 1


@pytest.mark.parametrize(
    'retry',
    [
        {'run_error': mod.SessionTerminatedError(_CUT)},  # started by the retry and cut again (seen on a real VM)
        {'run_error': mod.PermissionDeniedError('data-plane credential expired')},  # an error that is not a pause
    ],
    ids=['cut-again', 'other-error'],
)
def test_a_started_command_whose_call_fails_any_other_way_says_part_of_its_work_may_be_done(monkeypatch, logs, retry):
    # Found in review of the rework: these came back as the bare error, so an agent could run the command again.
    session = _Session()
    inst, _ = _used(monkeypatch, session)
    session.state, session.script = 'PAUSED', lambda argv: retry
    result = inst.run_command({'command': 'make deploy'})
    assert result['session'] == 'resumed' and len(session.commands()) == 1
    assert 'while this command was running' in result['error'] and 'part of its work may be done' in result['error']


def test_a_command_a_paused_session_never_started_is_run_after_the_resume(monkeypatch, logs):
    session = _Session()
    inst, _ = _used(monkeypatch, session)
    session.state = 'PAUSED'
    result = inst.run_command({'command': 'make'})
    assert (result['exit_code'], result['session']) == (0, 'resumed') and len(session.commands()) == 1


def test_a_command_cut_off_by_an_ended_session_is_not_run_again_and_nothing_is_created(monkeypatch, logs):
    session = _Session()
    session.script = lambda argv: (
        setattr(session, 'state', 'TERMINATED') or {'run_error': mod.SessionTerminatedError(_CUT)}
    )
    inst, client = _instance(monkeypatch, session, _Session('sb-2'))
    result = inst.run_command({'command': 'deploy'})
    assert (
        result['session'] == 'ended' and 'Anything the command did outside the sandbox is still done' in result['error']
    )
    assert len(client.created) == 1


@pytest.mark.full
def test_a_started_command_whose_recovery_fails_says_part_of_its_work_may_be_done(monkeypatch, logs):
    monkeypatch.setattr(mod, '_RESUME_RETRY_SECS', 0.05)
    session = _pause_on_first_run(_Session(), run_error=mod.SessionTerminatedError(_CUT))
    session.resume_refusals = 10**6
    inst, _ = _instance(monkeypatch, session)
    result = inst.run_command({'command': 'git push'})
    assert 'the call lost the sandbox while this command was running (paused source' in result['error']


def test_a_denied_secret_injection_is_explained_and_other_output_left_alone(monkeypatch, logs):
    denied = _Result(argv=['bash'], stdout=b'{"error":"secret_injection_denied"}')
    inst, _ = _instance(monkeypatch, _Session(script=lambda argv: {'result': denied}))
    assert 'the policy is for the operator of this pipeline to change' in inst.run_command({'command': 'x'})['stderr']
    inst, _ = _instance(monkeypatch, _Session())
    assert inst.run_command({'command': 'x'})['stderr'] == ''


# ---------------------------------------------------------------------------
# The output limit, which bounds the engine's memory
# ---------------------------------------------------------------------------

_CHUNK = b'y' * 4096


@pytest.fixture
def small_limit(monkeypatch):
    monkeypatch.setattr(inst_mod, '_OUTPUT_LIMIT_BYTES', 64 * 1024)


def test_a_flooding_command_is_killed_by_its_marker_and_the_agent_told(monkeypatch, logs, small_limit):
    session = _Session(script=lambda argv: {'flood': (_CHUNK, 100 * 1024 * 1024)})
    inst, _ = _instance(monkeypatch, session, cfg={'max_output_chars': 1000})
    result = inst.run_command({'command': 'cat /dev/urandom | base64'})
    assert result['truncated'] is True and 'the command was killed before it finished' in result['stderr']
    assert session.runs[0].killed.is_set() and 'kill_tree' in session.calls and ('kill', 'bash') in session.calls


def test_a_finite_command_just_past_the_limit_is_cut_not_reported_killed(monkeypatch, logs, small_limit):
    session = _Session(script=lambda argv: {'flood': (_CHUNK, 80 * 1024)})
    session.kill_tree_report = 'found=0 killed=0 left=0'
    inst, _ = _instance(monkeypatch, session)
    stderr = inst.run_command({'command': 'cat big.log'})['stderr']
    assert 'could not confirm that it stopped the command' in stderr and 'killed before it finished' not in stderr


@pytest.mark.full
def test_a_flood_out_of_the_kills_reach_is_cut_and_logged_not_reported_killed(monkeypatch, logs, small_limit):
    monkeypatch.setattr(inst_mod, '_KILL_SETTLE_SECS', 0.05)
    # About 0.5 s of flood after the cut, so a kill that a busy runner slows still lands well before it ends.
    session = _Session(script=lambda argv: {'flood': (_CHUNK, 1024 * 1024), 'escapes': True})
    inst, _ = _instance(monkeypatch, session)
    result = inst.run_command({'command': 'sudo make'})
    assert 'could not confirm' in result['stderr'] and len(result['stdout']) <= 64 * 1024
    assert any("out of the kill's reach" in line for line in logs)


def test_a_kill_that_could_not_run_is_logged_and_the_sandboxs_kill_still_sent(monkeypatch, logs, small_limit):
    session = _Session(script=lambda argv: {'flood': (_CHUNK, 256 * 1024)})
    session.kill_tree_error = mod.SandboxError('start refused')
    inst, _ = _instance(monkeypatch, session)
    assert 'could not confirm' in inst.run_command({'command': 'yes'})['stderr'] and ('kill', 'bash') in session.calls
    assert any('could not stop all the processes' in line for line in logs)


def test_output_arriving_after_the_node_gave_up_on_a_command_is_not_kept(monkeypatch, logs):
    session = _Session(script=lambda argv: {'stalls': True})
    inst, _ = _instance(monkeypatch, session)
    inst.run_command({'command': 'x'})
    process = session.runs[0]
    process.stdout.push(b'late output')
    assert isinstance(process.stdout, shims.DiscardStream) and process.stdout.read() == b''


def _run_the_kill_script(tmp_path, processes, marker, survivors=()):
    """The kill script under bash over a fake /proc: its report, its exit code and the pids left."""
    proc = tmp_path / 'proc'
    for pid, environ in processes.items():
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / 'environ').write_bytes(b''.join(entry.encode() + b'\0' for entry in environ))
    stub = (  # a bash function wins over the builtin: -KILL removes the pid, except a survivor's
        'kill() { [ -d "$FAKE_PROC/$2" ] || return 1; '
        'if [ "$1" = -KILL ]; then case " $SURVIVORS " in *" $2 "*) ;; *) rm -r "$FAKE_PROC/$2";; esac; fi; }'
    )
    script = f'{stub}\n' + inst_mod._KILL_TREE_SCRIPT.replace('/proc/', f'{proc}/')
    env = {**os.environ, 'FAKE_PROC': str(proc), 'SURVIVORS': ' '.join(map(str, survivors))}
    done = subprocess.run(['bash', '-c', script, 'k', marker], capture_output=True, text=True, timeout=60, env=env)
    return done.stdout.strip(), done.returncode, sorted(int(path.name) for path in proc.iterdir())


@_NEEDS_BASH
def test_the_kill_script_kills_only_the_commands_marked_processes(tmp_path):
    mine = 'TOOL_TENKI_RUN=aaaa'
    processes = {
        101: ['HOME=/home/tenki', mine],  # the command
        102: [mine],  # a background job it started
        201: ['TOOL_TENKI_RUN=bbbb'],  # another command's
        301: ['HOME=/home/tenki'],  # the sandbox's agent
        401: [f'NOTE={mine}', f'{mine}0'],  # the marker as a value, and a longer marker
        501: [],  # a zombie
    }
    assert _run_the_kill_script(tmp_path, processes, mine) == ('found=2 killed=2 left=0', 0, [201, 301, 401, 501])


@_NEEDS_BASH
def test_the_kill_script_exits_non_zero_when_a_marked_process_outlives_it(tmp_path):
    mine = 'TOOL_TENKI_RUN=aaaa'
    report = _run_the_kill_script(tmp_path, {101: [mine], 102: [mine]}, mine, [102])
    assert report == ('found=2 killed=1 left=1', 1, [102])


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('given', 'resolved'),
    [
        ('a.txt', '/home/tenki/a.txt'),
        ('~/a', '/home/tenki/a'),
        ('~', '/home/tenki'),
        ('//home//tenki/./a/../b', '/home/tenki/b'),
    ],
)
def test_paths_resolve_under_home(given, resolved):
    assert inst_mod._normalize_path(given) == resolved


@pytest.mark.parametrize('given', ['/tmp/a', '../etc/passwd', '/home/tenkiX', '', None, 3])
def test_paths_outside_home_are_refused_with_a_message_naming_home(given):
    with pytest.raises(ValueError, match='/home/tenki|"path" is required'):
        inst_mod._normalize_path(given)


def test_write_file_writes_verbatim_and_creates_missing_parents(monkeypatch, logs):
    session = _Session()
    inst, _ = _instance(monkeypatch, session)
    text = 'line 1\r\n\ttabbed  \n'
    result = inst.write_file({'path': 'a/b/c.txt', 'content': text})
    assert result == {'success': True, 'path': '/home/tenki/a/b/c.txt', 'session': 'created'}
    assert session.files['/home/tenki/a/b/c.txt'] == text and '/home/tenki/a/b' in session.dirs


def test_write_file_refuses_content_read_file_could_not_read_back(monkeypatch, logs):
    # Dylan's review of 67a0b2f6. Measured 2026-10-26: Tenki took writes up to 16 MB, but reading 4.5 MB back failed
    # with QuotaExceededError ("Received message larger than max"), so a larger write could not be read back.
    inst, client = _instance(monkeypatch)
    with pytest.raises(ValueError, match='"content" is 4,000,002 bytes, more than the 4,000,000 write_file sends'):
        inst.write_file({'path': 'a', 'content': 'é' * 2_000_001})
    assert client.created == []


@pytest.mark.parametrize('args', [{'path': 'a'}, {'path': 'a', 'content': 3}, {'path': '/tmp/a', 'content': 'x'}])
def test_write_file_refuses_bad_input_without_touching_the_sandbox(monkeypatch, logs, args):
    inst, client = _instance(monkeypatch)
    with pytest.raises(ValueError):
        inst.write_file(args)
    assert client.created == []


def test_a_refused_path_is_explained(monkeypatch, logs):
    inst, _ = _instance(monkeypatch, _Session(fail={'write_file': mod.PermissionDeniedError('permission denied')}))
    assert inst.write_file({'path': 'a', 'content': 'x'})['error'] == (
        'permission denied (file operations are limited to paths under /home/tenki)'
    )


def test_edit_file_replaces_the_one_exact_occurrence(monkeypatch, logs):
    session = _Session(files={'/home/tenki/app.py': 'a = 1\r\nb = 1\n'})
    inst, _ = _instance(monkeypatch, session)
    assert inst.edit_file({'path': 'app.py', 'old_text': 'a = 1\r\n', 'new_text': ''})['success']
    assert session.files['/home/tenki/app.py'] == 'b = 1\n'


@pytest.mark.parametrize(
    ('text', 'old', 'new', 'says'),
    [
        ('x x', 'x', 'z', 'found 2 times'),
        ('aaa', 'aa', 'z', 'found 2 times'),  # overlapping matches count
        ('x', 'y', 'z', 'found 0 times'),
        ('x' * 4_000_001, 'x', 'z', 'more than the 4,000,000 edit_file reads'),
        ('a' + 'x' * 3_999_998, 'a', 'zzz', 'the edited file would be more than'),
        (None, 'x', 'z', 'no such file or directory: /home/tenki/f'),
    ],
    ids=['twice', 'overlapping', 'absent', 'too-big', 'would-grow-too-big', 'missing'],
)
def test_edit_file_refuses_and_writes_nothing(monkeypatch, logs, text, old, new, says):
    files = {} if text is None else {'/home/tenki/f': text}
    session = _Session(files=files)
    inst, _ = _instance(monkeypatch, session)
    result = inst.edit_file({'path': 'f', 'old_text': old, 'new_text': new})
    assert not result['success'] and says in result['error'] and session.files == files
    assert session.reads == ([] if says.startswith('more than') or text is None else ['/home/tenki/f'])


def test_edit_file_refuses_a_directory_and_text_that_is_not_utf8(monkeypatch, logs):
    session = _Session(dirs={'/home/tenki/d'}, files={'/home/tenki/b': 'x'})
    session.fs.read_bytes = lambda path: b'\xff\xfe'
    inst, _ = _instance(monkeypatch, session)
    assert 'is a directory' in inst.edit_file({'path': 'd', 'old_text': 'x', 'new_text': ''})['error']
    assert 'not UTF-8' in inst.edit_file({'path': 'b', 'old_text': 'x', 'new_text': ''})['error']


@pytest.mark.parametrize('args', [{'path': 'f', 'old_text': '', 'new_text': 'x'}, {'path': 'f', 'old_text': 'x'}])
def test_edit_file_refuses_bad_input_without_touching_the_sandbox(monkeypatch, logs, args):
    inst, client = _instance(monkeypatch)
    with pytest.raises(ValueError):
        inst.edit_file(args)
    assert client.created == []


def test_a_write_sent_with_an_edit_of_the_same_file_is_not_lost(monkeypatch, logs):
    """A write sent while an edit of the same file has read it waits for the edit's lock, so the edit never overwrites it."""
    # Step 1: the edit holds its read until the write asks for the file's lock, so the two meet at the lock however
    # the threads are scheduled
    session = _Session(files={'/home/tenki/app.py': 'a = 1\n'})
    inst, _ = _instance(monkeypatch, session)
    meeting = _MeetAtTheFileLock(inst.state, session.fs.read_bytes)
    session.fs.read_bytes = meeting.read

    def write():
        """Write the file once the edit has read it."""
        meeting.reading.wait(timeout=5)
        return inst.write_file({'path': 'app.py', 'content': 'rewritten\n'})

    # Step 2: the write waited for the edit's lock, both succeeded, and the write, sent last, is what the file holds
    edit, write = _parallel(lambda: inst.edit_file({'path': 'app.py', 'old_text': 'a = 1', 'new_text': 'a = 2'}), write)
    assert meeting.met
    assert edit['success'] and write['success'] and session.files['/home/tenki/app.py'] == 'rewritten\n'


def test_an_edit_that_held_its_lock_for_most_of_the_lease_does_not_send_its_write(monkeypatch, logs):
    """A read that ran nearly to the end of the lock's lease stops the edit before its write, so no later change is lost."""
    # Step 1: a clock the test moves, for the node and its file calls alike
    clock = [1000.0]
    moved = SimpleNamespace(monotonic=lambda: clock[0], sleep=time.sleep)
    monkeypatch.setattr(mod, 'time', moved)
    monkeypatch.setattr(shims, 'time', moved)

    # Step 2: a read that answers only when the lease has nearly run out, as a stalled read does
    session = _Session(files={'/home/tenki/app.py': 'a = 1\n'})
    inst, _ = _used(monkeypatch, session)
    read_bytes = session.fs.read_bytes

    def slow_read(path):
        """Read the file, then let most of the lock's lease pass before answering."""
        # The read itself is sent in time; the answer comes back with a second of the lease left
        text = read_bytes(path)
        clock[0] += mod.STATE_LOCK_LEASE - 1
        return text

    session.fs.read_bytes = slow_read

    # Step 3: the write is never sent, the file is as it was, and the agent is told why
    result = inst.edit_file({'path': 'app.py', 'old_text': 'a = 1', 'new_text': 'a = 2'})
    assert not result['success'] and 'stopped before its write_file call was sent' in result['error']
    assert session.files['/home/tenki/app.py'] == 'a = 1\n'
    assert 'write_file' not in [name for name, _ in session.deadlines]


def test_edits_of_different_files_run_together_and_edits_of_one_file_keep_both_changes(monkeypatch, logs):
    """Edits of two files read at once; two edits of one file take turns at its lock and keep both changes."""
    # Step 1: edits of different files both read before either goes on, so neither waits for the other's lock
    session = _Session(files={'/home/tenki/a': 'x = 1\ny = 1\n', '/home/tenki/b': 'z = 1\n'})
    inst, _ = _instance(monkeypatch, session)
    read_bytes = session.fs.read_bytes
    together = threading.Barrier(2, timeout=5)  # broken, failing both edits, if one waits for the other's lock

    def read_together(path):
        """Read once the other edit has reached its read as well."""
        together.wait()
        return read_bytes(path)

    session.fs.read_bytes = read_together
    results = _parallel(
        lambda: inst.edit_file({'path': 'a', 'old_text': 'x = 1', 'new_text': 'x = 2'}),
        lambda: inst.edit_file({'path': 'b', 'old_text': 'z = 1', 'new_text': 'z = 2'}),
    )
    assert all(result['success'] for result in results), results

    # Step 2: two edits of one file meet at its lock however the threads are scheduled, and both changes are kept
    meeting = _MeetAtTheFileLock(inst.state, read_bytes)
    session.fs.read_bytes = meeting.read
    edits = [{'path': 'a', 'old_text': old, 'new_text': old + '0'} for old in ('x = 2', 'y = 1')]
    _parallel(*[lambda args=args: inst.edit_file(args) for args in edits])
    assert meeting.met
    assert session.files == {'/home/tenki/a': 'x = 20\ny = 10\n', '/home/tenki/b': 'z = 2\n'}


@pytest.mark.parametrize(
    ('tool', 'args', 'what'),
    [
        ('write_file', {'path': 'a', 'content': 'x'}, 'file write'),
        ('edit_file', {'path': 'a', 'old_text': 'o', 'new_text': 'n'}, 'edit'),
        ('make_directory', {'path': 'd'}, 'directory creation'),
        ('delete_path', {'path': 'a'}, 'delete'),
        ('git_checkout', {'ref': 'main'}, 'checkout'),
        ('git_clone', {'repo': 'https://github.com/o/r.git'}, 'clone'),
    ],
)
def test_a_change_in_flight_when_the_session_was_paused_is_not_sent_again(monkeypatch, logs, tool, args, what):
    session = _Session(files={'/home/tenki/a': 'o'})
    inst, _ = _used(monkeypatch, session)
    sent, enter = [], session.enter

    def pause_as_it_is_sent(operation):
        if operation in ('write_file', 'mkdir', 'remove', 'checkout', 'clone') and not sent:
            sent.append(operation)
            session.state = 'PAUSED'
        enter(operation)

    session.enter = pause_as_it_is_sent
    result = getattr(inst, tool)(args)
    assert result['session'] == 'resumed' and len(sent) == 1
    assert f'this {what} found the sandbox paused, and the sandbox has been resumed' in result['error']


def test_an_edit_paused_before_its_write_reads_again_and_edits_after_the_resume(monkeypatch, logs):
    session = _Session(files={'/home/tenki/a': 'old'})
    inst, _ = _used(monkeypatch, session)
    session.state = 'PAUSED'
    result = inst.edit_file({'path': 'a', 'old_text': 'old', 'new_text': 'new'})
    assert (result['success'], result['session']) == (True, 'resumed') and session.files['/home/tenki/a'] == 'new'


def test_read_file_checks_the_size_then_reads_the_text_and_cuts_it_by_characters(monkeypatch, logs):
    session = _Session(files={'/home/tenki/a': 'héllo ' * 500})
    inst, _ = _instance(monkeypatch, session, cfg={'max_output_chars': 1000})
    result = inst.read_file({'path': 'a'})
    assert (len(result['content']), result['truncated']) == (1000, True)
    assert [name for name, _ in session.deadlines] == ['stat', 'read_file']


@pytest.mark.parametrize(
    ('files', 'dirs', 'says'),
    [
        ({'/home/tenki/a': 'x' * 4_000_001}, (), 'more than the 4,000,000 read_file fetches'),
        ({}, ('/home/tenki/a',), 'is a directory; use list_files'),
        ({}, (), 'no such file or directory: /home/tenki/a'),
    ],
)
def test_read_file_refuses_without_fetching(monkeypatch, logs, files, dirs, says):
    session = _Session(files=files, dirs=dirs)
    inst, _ = _instance(monkeypatch, session)
    result = inst.read_file({'path': 'a'})
    assert says in result['error'] and result['content'] == '' and session.reads == []


def test_read_file_reads_a_file_exactly_at_the_limit(monkeypatch, logs):
    inst, _ = _instance(monkeypatch, _Session(files={'/home/tenki/a': 'x' * 4_000_000}), cfg={'max_output_chars': 1000})
    assert inst.read_file({'path': 'a'})['truncated'] is True


def test_list_files_lists_by_name_hides_dot_files_unless_asked_and_caps_the_listing(monkeypatch, logs):
    files = {'/home/tenki/b.txt': 'xy', '/home/tenki/.env': 'k'}
    inst, _ = _instance(monkeypatch, _Session(files=files, dirs={'/home/tenki/a'}))
    assert inst.list_files({})['entries'] == [
        {'name': 'a', 'is_dir': True, 'size': 0},
        {'name': 'b.txt', 'is_dir': False, 'size': 2},
    ]
    assert [entry['name'] for entry in inst.list_files({'include_hidden': True})['entries']] == ['.env', 'a', 'b.txt']
    assert inst.list_files({'path': 'nope'})['error'] == 'no such file or directory: /home/tenki/nope'
    many = _Session(files={f'/home/tenki/{i:04}': '' for i in range(200)})
    inst, _ = _instance(monkeypatch, many, cfg={'max_output_chars': 1000})
    listed = inst.list_files({})
    assert listed['truncated'] and len(json.dumps(listed['entries'])) <= 1000


def test_make_directory_and_delete_path(monkeypatch, logs):
    session = _Session()
    inst, _ = _instance(monkeypatch, session)
    assert inst.make_directory({'path': 'a/b'})['success'] and '/home/tenki/a/b' in session.dirs
    inst.write_file({'path': 'a/b/c', 'content': 'x'})
    assert inst.delete_path({'path': 'a'})['success'] and session.dirs == {'/home/tenki'} and session.files == {}
    assert inst.delete_path({'path': 'a'})['error'] == 'no such file or directory: /home/tenki/a'
    for home in ('/home/tenki', '~', '.'):
        with pytest.raises(ValueError, match='refusing to delete /home/tenki itself'):
            inst.delete_path({'path': home})


# ---------------------------------------------------------------------------
# Git
# ---------------------------------------------------------------------------


def test_git_arguments_are_stripped_absent_or_refused(monkeypatch, logs):
    session = _Session(git={'log': 'commit 1'})
    inst, _ = _instance(monkeypatch, session)
    assert inst.git_log({'range': ' main..fix ', 'path': '', 'directory': 'repo'})['output'] == 'commit 1'
    assert session.calls[-1] == (
        'log',
        {'max_count': 20, 'range': 'main..fix', 'path': None, 'directory': '/home/tenki/repo'},
    )
    for args in ({'ref': '--orphan'}, {'ref': ''}, {}, {'ref': 3}, {'ref': 'main', 'directory': '/tmp'}):
        with pytest.raises(ValueError):
            inst.git_checkout(args)
    with pytest.raises(ValueError, match='not both'):
        inst.git_diff({'range': 'a..b', 'base': 'a'})
    with pytest.raises(ValueError):
        inst.git_log({'max_count': 5000})


def test_git_checkout_and_diff_pass_their_arguments_through_and_are_capped(monkeypatch, logs):
    session = _Session(git={'diff': 'd' * 5000})
    inst, _ = _used(monkeypatch, session, cfg={'max_output_chars': 1000})
    inst.git_checkout({'ref': 'fix', 'create': True})
    assert session.calls[-1] == ('checkout', {'ref': 'fix', 'create': True, 'directory': None})
    assert inst.git_diff({'base': 'a', 'head': 'b', 'path': 'src'}) == {'output': 'd' * 1000, 'truncated': True}
    assert session.calls[-1] == ('diff', {'range': None, 'base': 'a', 'head': 'b', 'path': 'src', 'directory': None})


def test_git_errors_reach_the_agent_and_a_denied_injection_is_explained(monkeypatch, logs):
    denied = mod.SandboxError('remote: {"error":"secret_injection_denied"}')
    inst, _ = _instance(monkeypatch, _Session(fail={'checkout': mod.PermissionDeniedError('no'), 'diff': denied}))
    assert inst.git_checkout({'ref': 'x'})['error'] == 'no'
    assert 'the policy is for the operator' in inst.git_diff({})['error']


def test_git_clone_passes_its_arguments_through_into_a_folder_named_after_the_repository(monkeypatch, logs):
    session = _Session(git={'clone': "Cloning into 'Hello-World'..."})
    inst, _ = _instance(monkeypatch, session)
    repo = 'https://github.com/octocat/Hello-World.git'
    result = inst.git_clone({'repo': repo, 'branch': 'dev', 'depth': 1})
    assert result == {
        'directory': '/home/tenki/Hello-World',
        'output': "Cloning into 'Hello-World'...",
        'truncated': False,
        'session': 'created',
    }
    assert session.calls[-1][1] == {'repo': repo, 'branch': 'dev', 'depth': 1, 'directory': '/home/tenki/Hello-World'}
    with pytest.raises(ValueError, match='pass "directory"'):
        inst.git_clone({'repo': 'https://github.com/o/..'})


@pytest.mark.parametrize(
    'repo',
    [
        'git@github.com:o/r.git',
        'ssh://github.com/o/r',
        'file:///etc',
        'https://ghp_secret@github.com/o/r',
        'https://github.com/o/r?token=ghp_secret',
        'https://github.com/o/r#ghp_secret',
        'https:///o/r',
    ],
)
def test_git_clone_refuses_a_repository_url_it_cannot_or_must_not_clone(monkeypatch, logs, repo):
    inst, client = _instance(monkeypatch)
    with pytest.raises(ValueError, match='"repo" must') as refused:
        inst.git_clone({'repo': repo})
    assert 'ghp_secret' not in str(refused.value) and client.created == []


def test_git_clone_on_an_ended_session_clones_into_a_fresh_one(monkeypatch, logs):
    dead, fresh = _Session(), _Session('sb-2')
    inst, _ = _used(monkeypatch, dead, fresh)
    dead.state = 'TERMINATED'
    assert inst.git_clone({'repo': 'https://github.com/o/r'})['session'] == 'replaced' and fresh.calls[-1][0] == 'clone'


def _private(monkeypatch, process=None, **cfg):
    session = _Session(script=(lambda argv: process) if process else None)
    inst, _ = _instance(monkeypatch, session, cfg={**_PRIVATE, 'git_auth_url': 'https://github.com/acme/', **cfg})
    return inst, session


def test_git_uses_the_new_home_even_when_a_session_is_replaced(monkeypatch, logs):
    old, fresh = _Session(), _Session('sb-2', home='/home/sandbox')
    inst, _ = _used(monkeypatch, old, fresh, cfg={**_PRIVATE, 'git_auth_url': 'https://github.com/acme/'})
    old.state = 'TERMINATED'
    assert inst.git_clone({'repo': 'https://github.com/other/app.git'})['directory'] == '/home/sandbox/app'
    assert fresh.calls[-1][1]['directory'] == '/home/sandbox/app'
    inst.git_clone({'repo': 'https://github.com/acme/app.git', 'directory': '~/private'})
    assert fresh.commands()[-1][-1] == '/home/sandbox/private'
    inst.git_checkout({'directory': 'app', 'ref': 'main'})
    inst.git_diff({'directory': '/home/tenki/app'})
    inst.git_log({'directory': '/home/sandbox/app'})
    assert [args['directory'] for op, args in fresh.calls[-3:]] == ['/home/sandbox/app'] * 3


def test_a_clone_under_the_private_prefix_runs_git_with_only_the_placeholder(monkeypatch, logs):
    inst, session = _private(monkeypatch)
    result = inst.git_clone({'repo': 'https://github.com:443/acme/app.git', 'branch': 'main', 'depth': 2})
    assert result['directory'] == '/home/tenki/app' and 'error' not in result
    header = 'http.https://github.com/acme/.extraHeader=Authorization: Basic secrets://GITHUB_BASIC'
    assert session.commands() == [
        ('env', 'GIT_TERMINAL_PROMPT=0', 'git', 'clone', '--config', header, '--branch', 'main', '--depth', '2')
        + ('--', 'https://github.com:443/acme/app.git', '/home/tenki/app')
    ]


@pytest.mark.parametrize(
    'repo', ['https://github.com/acme-evil/app', 'https://github.com/other/app', 'http://github.com/acme/app']
)
def test_a_clone_outside_the_private_prefix_uses_tenkis_helper_without_a_credential(monkeypatch, logs, repo):
    inst, session = _private(monkeypatch)
    inst.git_clone({'repo': repo})
    assert session.commands() == [] and session.calls[-1][0] == 'clone'


@pytest.mark.parametrize(
    ('result', 'says'),
    [
        (_Result(['env'], 128, stderr=b'remote: secret_injection_denied'), 'git clone failed (exit code 128): remote'),
        (_Result(['env'], -1, timed_out=True), 'the clone did not finish within 120s'),
        (_Result(['env'], 1, stderr=b'e' * 5000), 'git clone failed (exit code 1): eee'),
    ],
    ids=['denied', 'timed-out', 'long'],
)
def test_a_failed_private_clone_returns_gits_output_to_the_agent(monkeypatch, logs, result, says):
    inst, _ = _private(monkeypatch, {'result': result}, max_output_chars=1000)
    output = inst.git_clone({'repo': 'https://github.com/acme/app'})
    assert says in output['error'] and output['output'] == ''
    assert ('the policy is for the operator' in output['error']) is (b'denied' in result.stderr)
    assert output['truncated'] is (len(result.stderr) > 1000)


def test_a_private_clone_killed_for_its_output_says_so_first(monkeypatch, logs, small_limit):
    inst, _ = _private(monkeypatch, {'flood': (_CHUNK, 100 * 1024 * 1024)})
    assert inst.git_clone({'repo': 'https://github.com/acme/app'})['error'].startswith(
        '[tool_tenki: the command was killed'
    )


def test_a_private_clone_a_paused_session_never_started_is_sent_after_the_resume(monkeypatch, logs):
    inst, session = _private(monkeypatch)
    inst.list_files({})
    session.state = 'PAUSED'
    assert inst.git_clone({'repo': 'https://github.com/acme/app'})['session'] == 'resumed'
    assert len(session.commands()) == 1


# ---------------------------------------------------------------------------
# What the agent and the editor are offered
# ---------------------------------------------------------------------------


def test_tool_descriptions_state_the_configured_limits_and_that_a_lifetime_pauses(monkeypatch, logs):
    inst, _ = _instance(monkeypatch, cfg={'exec_timeout_secs': 77, 'max_output_chars': 1234})
    tools = inst._collect_tool_methods()
    descriptions = {name: method.__tool_meta__['description'](inst) for name, method in tools.items()}
    assert 'Execution timeout: 77s.' in descriptions['run_command'] and '1234 characters' in descriptions['read_file']
    assert all('Luxor pauses a session that reaches its maximum lifetime' in text for text in descriptions.values())


def test_the_session_field_lists_every_value_the_node_reports():
    assert inst_mod._SESSION_EVENT['enum'] == ['created', 'resumed', 'replaced', 'ended']


def test_every_field_the_editor_offers_is_read_by_the_node_and_none_is_secret():
    source = (_NODES_SRC / 'nodes' / 'tool_tenki' / 'IGlobal.py').read_text()
    # The node's own settings; the connection's fields (tenki_connection.*) are checked in test_tool_tenki_connection.py
    fields = {name: field for name, field in _SERVICES['propertyDefinitions'].items() if name.startswith('tenki.')}
    unread = [
        name
        for name in fields
        if f'cfg.{name.removeprefix("tenki.")}' not in source and f"'{name.removeprefix('tenki.')}'" not in source
    ]
    assert unread == []
    assert [name for name, field in fields.items() if field.get('secret')] == []
    arrays = {name for name, field in fields.items() if field['type'] == 'array'}
    assert arrays == {'tenki.secret_policies', 'tenki.allow_domains', 'tenki.toolGroups'}
    assert set(_SERVICES['properties']) == {'type', *fields}


# ---------------------------------------------------------------------------
# The settings' schema patterns take exactly what the node takes
# ---------------------------------------------------------------------------

_DOMAIN_ATOMS = [
    '',
    ' ',
    '\u3000',
    '*.',
    '.',
    '-',
    'a',
    'Z9',
    'pypi',
    'org',
    '0',
    '10',
    '255',
    '0x7f',
    '0X1',
    '0x',
    '_',
    ':443',
    '/',
    '@',
    'https://',
    'ｐ',
]
#: A hostname of exactly 253 characters, four labels
_LONG_253 = ('a' * 63 + '.') * 3 + 'a' * 61
_ENTRIES = sorted(
    {''.join(parts) for size in (1, 2, 3) for parts in itertools.product(_DOMAIN_ATOMS, repeat=size)}
    | {
        'pypi.org',
        'PyPI.org.',
        'pypi.org..',
        '*.github.com',
        '1password.com',
        '0x.org',
        '*.0x.org',
        'a1.b2.io',
        '127.1',
        '10.0.0.5',
        '0x7f000001',
        '127.0.0.0x1',
        '*.10.0.0.1',
        '1.2.3.4.5',
        '0x7f.1',
        '017.0.0.1',
        '\tpypi.org\n',
        'a' * 63 + '.org',
        'a' * 64 + '.org',
        '-a.org',
        'a-.org',
        'a--b.org',
        '*.*.org',
        '0x100000000',
        '*.0x100000000',
        # The node's 253-character limit, counted with a leading *. and without trailing dots
        _LONG_253,
        _LONG_253 + 'b',
        _LONG_253 + '.',
        _LONG_253 + '...',
        ' ' + _LONG_253 + '.\t',
        '*.' + _LONG_253[2:],
        '*.' + _LONG_253[1:],
        'a.' * 127 + 'com',
        'a.' * 125 + 'com',
        '0x.0x1',
        '1.0x.0x1',
        'a.0x',
    }
)
_URL_ATOMS = [
    '',
    ' ',
    'https://',
    'HTTPS://',
    'http://',
    'github.com',
    'GitHub.com',
    '10.0.0.5',
    '127.1',
    '0x7f000001',
    '0x.org',
    ':',
    ':8443',
    '/',
    '/acme',
    '/..',
    '/.',
    '/a.b',
    '?',
    '#',
    'u:p@',
    '*.',
]
_URLS = sorted(
    {''.join(parts) for size in (1, 2, 3) for parts in itertools.product(_URL_ATOMS, repeat=size)}
    | {
        'https://github.com/a/../b',
        'https://github.com/a/..b/',
        'https://github.com/~x/_y-z.',
        ' https://github.com/acme/ ',
        'https://github.com./',
        'https://[::1]/',
        'https://git hub.com/',
        'https://github.com/a b',
        'https://0x100000000/',
        'https://0x.0x1/acme/',
        'https://0x/',
    }
)


def _tenki_pattern(setting: str) -> str:
    text = (_NODES_SRC / 'nodes' / 'tool_tenki' / 'services.json').read_text(encoding='utf-8')
    leaf = json.loads('\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('//')))[
        'propertyDefinitions'
    ][setting]
    return leaf.get('pattern') or leaf['items']['pattern']


def _taken(read) -> bool:
    try:
        read()
    except ValueError:
        return False
    return True


def test_the_allowlist_entry_pattern_takes_exactly_the_entries_the_node_takes():
    """Every entry the node refuses at its first call is refused at validate, publish and start, and no other.

    Empty text is no value to the resolver, and the node skips a blank entry, so the two agree on it too.
    """
    pattern = re.compile(_tenki_pattern('tenki.allow_domains'))
    apart = [e for e in _ENTRIES if (pattern.search(e) is not None) is not _taken(lambda: mod._allowed_domains([e]))]
    assert apart == []


def test_the_private_prefix_pattern_takes_exactly_the_prefixes_the_node_takes():
    """A blank prefix is the default one; any other the node refuses is refused before a start, and no other."""
    pattern = re.compile(_tenki_pattern('tenki.git_auth_url'))
    apart = [
        u
        for u in _URLS
        if (u == '' or pattern.search(u) is not None)
        is not _taken(lambda: mod._git_auth_url(u.strip() or mod._DEFAULT_GIT_AUTH_URL))
    ]
    assert apart == []
