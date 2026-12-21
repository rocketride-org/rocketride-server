# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Engine stand-ins shared by the tool_masky unit tests.

The node imports ``rocketlib`` and ``ai.common.*``, which only exist inside the
engine. ``scoped_stubs`` installs light stand-ins for them, points a ``tool_masky``
package at the node source, and on exit restores every ``sys.modules`` entry it
touched (including ``tool_masky.*`` imported by another test file), so file order
does not matter. Use it only around the node import; the stubs do not outlive it.

Taken from the real source rather than copied, so the tests cannot drift from the
engine:

* ``ai.common.utils.parse_bool`` (``config_utils.py``) and the ``tool_args``
  helpers (``normalize_tool_input``, ``require_*``, ``optional_*``).
* ``ai.common.tools.ToolsBase``, only with ``real_tools_base=True``; by default it is
  a plain base class. The ``rocketlib.filters`` stub (``APERR``, ``Ec``) exists so the
  real ``ToolsBase`` imports.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .._avi_descriptor_stub import avi_descriptor_stub

_REPO_ROOT = Path(__file__).resolve().parents[3]
_COMMON = _REPO_ROOT / 'packages' / 'ai' / 'src' / 'ai' / 'common'
NODE_DIR = _REPO_ROOT / 'nodes' / 'src' / 'nodes' / 'tool_masky'

STUB_MODULE_NAMES = (
    'rocketlib',
    'rocketlib.filters',
    'ai',
    'ai.common',
    'ai.common.utils',
    'ai.common.utils.connection_origin',
    'ai.common.tools',
    'ai.common.avi',
    'ai.common.avi.descriptor',
    'depends',
    'requests',
    'tool_masky',
)

BEGIN, WRITE, END = 'BEGIN', 'WRITE', 'END'

# Recorders the lanes tests read; clear them in a fixture.
WARNINGS: list = []
FORWARDS: list = []

_TOOL_ARGS_NAMES = (
    'normalize_tool_input',
    'require_str',
    'require_int',
    'require_bool',
    'optional_bool',
    'optional_str',
    'optional_int',
)


class PreventDefault(Exception):
    """Raised by the stub ``IInstanceBase.preventDefault`` (the engine's version stops the chain)."""


class FakeState:
    """One caller's node state (``self.state``): JSON values with their ttl, and a lock per key.

    Values pass through JSON, as the server stores them; ``lock`` serializes a
    read-modify-write the way the server's lease does.
    """

    def __init__(self):
        """Start empty."""
        self.values = {}
        self.ttls = {}
        self.locked = []
        self._locks = {}
        self._guard = threading.Lock()

    def get(self, key, default=None):
        """The stored value, a fresh copy, or ``default``."""
        raw = self.values.get(key)
        return default if raw is None else json.loads(raw)

    def put(self, key, value, ttl=None):
        """Store a value and the ttl it was written with."""
        self.values[key] = json.dumps(value)
        self.ttls[key] = ttl

    def delete(self, key):
        """Remove a value; whether one was there."""
        return self.values.pop(key, None) is not None

    @contextmanager
    def lock(self, key, timeout=10.0):
        """Hold ``key`` for a read-modify-write, recording that it was locked."""
        with self._guard:
            held = self._locks.setdefault(key, threading.RLock())
        with held:
            self.locked.append(key)
            yield


class APERR(Exception):
    """Stand-in for ``rocketlib.filters.APERR``: ``APERR(ec, message)``."""

    def __init__(self, ec, message=''):
        super().__init__(message)
        self.ec = ec
        self.message = message


class Ec:
    PreventDefault = 'PreventDefault'


def _load_source(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# config_utils has no engine imports, so it loads standalone.
parse_bool = _load_source('_tool_masky_test_config_utils', _COMMON / 'utils' / 'config_utils.py').parse_bool


def make_requests() -> types.ModuleType:
    req = types.ModuleType('requests')
    req.RequestException = type('RequestException', (Exception,), {})
    req.Timeout = type('Timeout', (req.RequestException,), {})

    def around_the_session(*_a, **_k):
        raise AssertionError('a request went around the client session')

    # The module-level calls fail: the client sends only through its session
    req.request = around_the_session
    req.get = around_the_session
    # What a session's request / get answers with; a test replaces these
    req.session_request = lambda *a, **k: None
    req.session_get = lambda *a, **k: None

    class _Cookies:
        """Stand-in for the session's cookie jar: records the policy set on it."""

        policy = None

        def set_policy(self, policy):
            self.policy = policy

    class Session:
        """Stand-in for ``requests.Session``: its requests go to this module's ``session_request`` / ``session_get``."""

        trust_env = True
        closed = False

        def __init__(self):
            self.cookies = _Cookies()

        def request(self, *a, **k):
            return req.session_request(*a, **k)

        def get(self, *a, **k):
            return req.session_get(*a, **k)

        def close(self):
            self.closed = True

    req.Session = Session
    return req


def make_depends() -> types.ModuleType:
    dep = types.ModuleType('depends')
    dep.calls = []
    dep.load_depends = lambda path=None, *a, **k: dep.calls.append(path)
    return dep


def _next_stream_index(owner, lane):
    """Stand in for ``descriptor.next_stream_index``: the stream's number on its lane, from 0.

    The real one keeps the count on the caller and starts it again when the caller's
    current object changes. These cases drive one call on one instance and have no engine
    object at all, so the per-object reset has nothing to key on and is left out: what the
    node needs from this is a number per lane that advances, and what a case can read is
    the number the forwarder was handed.

    Args:
        owner: The node instance to keep the count on.
        lane (str): ``'image'``, ``'audio'`` or ``'video'``.

    Returns:
        int: The stream's number, 0 for the first on that lane.
    """
    counts = getattr(owner, '_stream_counts', None)
    if counts is None:
        counts = {}
        setattr(owner, '_stream_counts', counts)
    index = counts.get(lane, 0)
    counts[lane] = index + 1
    return index


def _forwarder(kind):
    def forward(instance, descriptor, mime, data, **kwargs):
        FORWARDS.append((kind, instance, descriptor, mime, data, kwargs))
        write = getattr(instance, f'write{kind}')
        write(BEGIN, mime, json.dumps({'size': len(data)}).encode())
        write(WRITE, mime, data)
        write(END, mime, b'')

    return forward


def rocketlib_package() -> types.ModuleType:
    """An empty ``rocketlib`` stand-in shaped like the real package.

    It searches the real package's directory, so a submodule nobody imported yet
    (``rocketlib.process``, which IGlobalBase's begin/end hook imports) loads the
    real one instead of failing with "'rocketlib' is not a package".
    """
    rl = types.ModuleType('rocketlib')
    rl.__path__ = [str(Path(importlib.import_module('rocketlib.engine').__file__).parent)]
    rl.__package__ = 'rocketlib'
    return rl


def _make_rocketlib() -> types.ModuleType:
    rl = rocketlib_package()

    class IInstanceBase:
        def preventDefault(self):
            raise PreventDefault()

        @property
        def state(self):
            """The binding's node state: its own empty one unless a test gave it a caller's."""
            # One door per instance, as the engine's base builds it; a test sets one to share a caller's state
            if '_state' not in self.__dict__:
                self.__dict__['_state'] = FakeState()
            return self.__dict__['_state']

        @state.setter
        def state(self, door):
            """Give the instance a caller's state, shared by that caller's requests."""
            self.__dict__['_state'] = door

    # The real base: its ``config`` property resolves self.glb.connConfig against
    # the engine's schema for tool_masky. Imported before this stub shadows
    # rocketlib.filters below; the real engine/config submodules stay in sys.modules.
    from rocketlib.filters import IGlobalBase

    rl.IInstanceBase = IInstanceBase
    rl.IGlobalBase = IGlobalBase
    rl.engine = importlib.import_module('rocketlib.engine')
    rl.config = importlib.import_module('rocketlib.config')
    rl.AVI_ACTION = type('AVI_ACTION', (), {'BEGIN': BEGIN, 'WRITE': WRITE, 'END': END})
    rl.debug = rl.error = lambda *a, **k: None
    rl.warning = lambda msg, *a, **k: WARNINGS.append(msg)

    filters = types.ModuleType('rocketlib.filters')
    filters.APERR = APERR
    filters.Ec = Ec
    rl.filters = filters
    sys.modules['rocketlib.filters'] = filters
    return rl


def install_stubs(*, real_tools_base: bool = False, stub_network: bool = True) -> types.SimpleNamespace:
    """Install the stand-ins into ``sys.modules`` and return handles the tests need."""
    sys.modules['rocketlib'] = _make_rocketlib()

    for name in ('ai', 'ai.common', 'ai.common.utils', 'ai.common.tools', 'ai.common.avi'):
        sys.modules[name] = types.ModuleType(name)
    for name in ('ai', 'ai.common', 'ai.common.utils', 'ai.common.avi'):
        sys.modules[name].__path__ = []

    # tool_args binds ``from rocketlib import warning`` at load, so it loads after rocketlib is installed.
    utils = sys.modules['ai.common.utils']
    utils.parse_bool = parse_bool
    tool_args = _load_source('_tool_masky_test_tool_args', _COMMON / 'utils' / 'tool_args.py')
    for name in _TOOL_ARGS_NAMES:
        setattr(utils, name, getattr(tool_args, name))
    connection_origin = _load_source('_tool_masky_test_connection_origin', _COMMON / 'utils' / 'connection_origin.py')
    utils.connection_origin = connection_origin
    sys.modules['ai.common.utils.connection_origin'] = connection_origin

    if real_tools_base:
        tools_base = _load_source('_tool_masky_test_tools', _COMMON / 'tools.py').ToolsBase
    else:
        tools_base = type('ToolsBase', (), {})
    sys.modules['ai.common.tools'].ToolsBase = tools_base

    # Built from the real module's own public names (see nodes/test/_avi_descriptor_stub),
    # so a function the node starts importing is here without an edit. This stub lacked
    # `next_stream_index` the day the producers started asking for it, and 19 cases died at
    # import on the name rather than on anything they assert
    desc = avi_descriptor_stub(
        forward_enriched_audio=_forwarder('Audio'),
        forward_enriched_video=_forwarder('Video'),
        forward_enriched_image=_forwarder('Image'),
        next_stream_index=_next_stream_index,
    )
    sys.modules['ai.common.avi.descriptor'] = desc

    if stub_network:
        sys.modules['depends'] = make_depends()
        sys.modules['requests'] = make_requests()

    pkg = types.ModuleType('tool_masky')
    pkg.__path__ = [str(NODE_DIR)]
    sys.modules['tool_masky'] = pkg
    return types.SimpleNamespace(descriptor=desc, tools_base=tools_base)


def _node_modules() -> list[str]:
    return [k for k in sys.modules if k.startswith('tool_masky.')]


@contextmanager
def scoped_stubs(*, real_tools_base: bool = False, stub_network: bool = True) -> Iterator[types.SimpleNamespace]:
    """Install the stubs for the duration of the block, then restore ``sys.modules`` exactly.

    ``real_tools_base=True`` binds ``ai.common.tools.ToolsBase`` to the engine's real class.
    ``stub_network=False`` leaves ``requests`` and ``depends`` untouched (the live tests use
    the real library; import it before entering). Yields a namespace with ``descriptor``
    (the ``ai.common.avi.descriptor`` stub, for tests that re-install it per test) and ``tools_base``.
    """
    saved = {name: sys.modules.get(name) for name in (*STUB_MODULE_NAMES, *_node_modules())}
    for name in _node_modules():
        del sys.modules[name]
    try:
        yield install_stubs(real_tools_base=real_tools_base, stub_network=stub_network)
    finally:
        for name in _node_modules():
            del sys.modules[name]
        for name in {*STUB_MODULE_NAMES, *saved}:
            module = saved.get(name)
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
