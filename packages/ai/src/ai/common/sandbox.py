# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
Restricted Python execution sandbox.

Runs agent-supplied code via RestrictedPython inside a controlled namespace with:

1. **RestrictedPython compilation** — ``compile_restricted`` transforms the AST
   to inject runtime guard calls that prevent attribute/item access escapes.

2. **Safe builtins** — RestrictedPython's ``safe_builtins`` replaces the full
   ``__builtins__``, removing dangerous functions by default.

3. **Allowlist-only ``__import__``** — a gated ``__import__`` is injected that
   only permits modules explicitly listed in ``allowed_modules``.  Everything
   else raises ``ImportError``.  A default module comes as a view
   (``_ModuleViews``): its public members, without withheld members and
   without modules outside the allowlist.

4. **stdout capture** via a ``StringIO``-backed ``print()`` override.

5. **Timeout enforcement** via a daemon thread with ``thread.join(timeout)``.
"""

from __future__ import annotations

import importlib
import subprocess
import operator
import sys
import threading
import traceback
import types
import warnings
from typing import Any, Callable, Dict, Set

from RestrictedPython import compile_restricted, safe_builtins, PrintCollector
from RestrictedPython.Eval import default_guarded_getiter
from RestrictedPython.Guards import (
    full_write_guard,
    guarded_unpack_sequence,
    safer_getattr,
)

from hosting import is_shared_host

_TIMEOUT = 20
_MAX_OUTPUT = 51200  # 50 KB

# ── Default allowed modules ─────────────────────────────────────────────────
# Safe, pure-computation modules with no filesystem, network, or OS access.
# Not copy or dataclasses: both act on a script's own classes in ways the
# guards do not see.
_DEFAULT_ALLOWED_MODULES = frozenset(
    {
        'math',
        'cmath',
        'decimal',
        'fractions',
        'statistics',
        'random',
        'string',
        'textwrap',
        're',
        'json',
        'csv',
        'collections',
        'itertools',
        'functools',
        'operator',
        'enum',
        'typing',
        'datetime',
        'time',
        'calendar',
        'base64',
        'hashlib',
        'hmac',
        'struct',
        'difflib',
        'pprint',
        'bisect',
        'heapq',
        'array',
        'numbers',
        'unicodedata',
    }
)


# ── Extra builtins added on top of RestrictedPython's safe_builtins ───────
# safe_builtins is intentionally minimal (no dict, list, enumerate, etc.).
# These are non-dangerous builtins agents need for everyday data work.
_EXTRA_SAFE_BUILTINS = frozenset(
    {
        'all',
        'any',
        'ascii',
        'bin',
        'bytearray',
        'dict',
        'enumerate',
        'filter',
        'format',
        'frozenset',
        'hasattr',
        'iter',
        'list',
        'map',
        'max',
        'min',
        'next',
        'object',
        'print',
        'reversed',
        'set',
        'sum',
        'super',
        'type',
    }
)


_INPLACE_OPS = {
    '+=': operator.iadd,
    '-=': operator.isub,
    '*=': operator.imul,
    '/=': operator.itruediv,
    '%=': operator.imod,
    '**=': operator.ipow,
    '<<=': operator.ilshift,
    '>>=': operator.irshift,
    '|=': operator.ior,
    '^=': operator.ixor,
    '&=': operator.iand,
    '//=': operator.ifloordiv,
    '@=': operator.imatmul,
}


def _guarded_getitem(obj: Any, key: Any) -> Any:
    """Allow subscript access — RestrictedPython requires this guard."""
    return obj[key]


# Members of default modules a script does not get, under any name: each one
# gets past the guards, changes state the whole process shares, or reads
# sys.argv and files.
_WITHHELD_MEMBERS: Dict[str, frozenset[str]] = {
    'base64': frozenset({'main'}),
    'calendar': frozenset(
        {'main', 'c', 'mdays', 'setfirstweekday', 'different_locale', 'LocaleTextCalendar', 'LocaleHTMLCalendar'}
    ),
    'collections': frozenset({'UserDict'}),
    'csv': frozenset({'register_dialect', 'unregister_dialect', 'field_size_limit'}),
    'decimal': frozenset({'DefaultContext'}),
    'enum': frozenset({'global_enum', 'pickle_by_enum_name'}),
    'functools': frozenset({'singledispatch', 'singledispatchmethod', 'update_wrapper', 'wraps'}),
    'operator': frozenset({'attrgetter', 'methodcaller'}),
    'string': frozenset({'Formatter'}),
    'time': frozenset({'tzset', 'clock_settime', 'clock_settime_ns'}),
    'typing': frozenset({'get_type_hints'}),
}
_WITHHELD_SUBMODULES = frozenset({'json.tool'})


def _withheld_objects() -> tuple[Any, ...]:
    found = []
    for module_name, members in _WITHHELD_MEMBERS.items():
        module = importlib.import_module(module_name)
        found.extend(getattr(module, member) for member in members if hasattr(module, member))
    return tuple(found)


# Matched by identity, because another module can re-export one under its own
# name; the tuple keeps them alive, so their ids stay theirs.
_WITHHELD_OBJECTS = _withheld_objects()
_WITHHELD_IDS = frozenset(map(id, _WITHHELD_OBJECTS))


def _is_withheld_submodule(name: str) -> bool:
    return any(name == sub or name.startswith(sub + '.') for sub in _WITHHELD_SUBMODULES)


class _ModuleViews:
    """
    What one run's imports hand the script.

    A default module comes as a view: a new module holding its public members,
    minus the withheld ones and minus every module outside the allowlist; both
    ``<module>.<name>`` and ``from <module> import <name>`` read the view. An
    extra module the pipeline allowed comes as it is: its owner chose to give
    the script that module's full reach.
    """

    def __init__(self, allowlist: Set[str]) -> None:
        self._allowlist = allowlist
        self._views: Dict[str, types.ModuleType] = {}
        self._view_ids: Set[int] = set()

    def allows(self, name: Any) -> bool:
        return isinstance(name, str) and name.split('.')[0] in self._allowlist and not _is_withheld_submodule(name)

    def is_extra(self, name: Any) -> bool:
        return self.allows(name) and name.split('.')[0] not in _DEFAULT_ALLOWED_MODULES

    def is_view(self, obj: Any) -> bool:
        return id(obj) in self._view_ids

    def give(self, module: types.ModuleType, *, refresh: bool = False) -> types.ModuleType:
        """The object the script gets for *module*; *refresh* adds members loaded since the view was made."""
        name = getattr(module, '__name__', None)
        if not self.allows(name):
            raise AttributeError(f"Module '{name}' is not available in the sandbox")
        if name.split('.')[0] not in _DEFAULT_ALLOWED_MODULES or self.is_view(module):
            return module
        view = self._views.get(name)
        if view is None:
            view = self._views[name] = types.ModuleType(name, module.__doc__)
            self._view_ids.add(id(view))
        elif not refresh:
            return view
        for member, value in list(vars(module).items()):
            if member.startswith('_') or id(value) in _WITHHELD_IDS or member in vars(view):
                continue
            if isinstance(value, types.ModuleType):
                if not self.allows(getattr(value, '__name__', None)):
                    continue
                value = self.give(value)
            setattr(view, member, value)
        return view


def _script_getattr(views: _ModuleViews) -> Callable[..., Any]:
    """
    RestrictedPython's ``safer_getattr`` that never returns a withheld member.

    A name a view lacks is an error, not ``None``. A module it returns goes
    through *views*, unless it was read off an extra module the pipeline
    allowed (``os.path`` is ``posixpath`` or ``ntpath``, not part of ``os``).
    The identity check is a second line behind the views: it catches a
    withheld member held by any other object.
    """

    def getattr_(obj: Any, name: str, default: Any = None) -> Any:
        if views.is_view(obj) and isinstance(name, str) and not name.startswith('_') and name not in vars(obj):
            raise AttributeError(f"'{obj.__name__}.{name}' is not available in the sandbox")
        value = safer_getattr(obj, name, default)
        if id(value) in _WITHHELD_IDS:
            raise AttributeError(f"'{name}' is not available in the sandbox")
        from_extra = isinstance(obj, types.ModuleType) and views.is_extra(getattr(obj, '__name__', None))
        if isinstance(value, types.ModuleType) and not from_extra:
            return views.give(value)
        return value

    return getattr_


# warnings.catch_warnings() swaps the interpreter-GLOBAL filter list, so two
# concurrent compiles would race on it (one thread's restore can clobber the
# other's filter mid-compile). The compile step is fast — one lock serializes
# it without meaningfully gating sandbox throughput.
_COMPILE_LOCK = threading.Lock()


def execute_sandboxed(
    code: str,
    *,
    allowed_modules: Set[str] | None = None,
    timeout: int | None = None,
) -> Dict[str, Any]:
    """Run *code* in a RestrictedPython sandbox and return the result.

    Returns a dict with ``stdout``, ``stderr``, ``exit_code``, ``timed_out``,
    and ``result`` (the value of a variable named ``result`` if set by the
    code).

    *allowed_modules*, if provided, is merged with ``_DEFAULT_ALLOWED_MODULES``
    to form the full allowlist.  Only modules in this set can be imported.
    """
    # ── 0. Compile with RestrictedPython ───────────────────────────────
    try:
        # compile_restricted emits a SyntaxWarning ("Prints, but never reads
        # 'printed' variable") for ANY code that prints without reading the
        # collector variable. Stdout is collected via PrintCollector below,
        # so the hint is meaningless noise for every sandboxed script —
        # suppress exactly that message around the compile; any OTHER
        # SyntaxWarning a script provokes still surfaces. The lock makes
        # the global-filter swap safe under concurrent executions.
        with _COMPILE_LOCK, warnings.catch_warnings():
            warnings.filterwarnings(
                'ignore', category=SyntaxWarning, message=r".*Prints, but never reads 'printed' variable"
            )
            compiled = compile_restricted(
                code,
                filename='<agent_script>',
                mode='exec',
            )
    except SyntaxError as exc:
        return {
            'stdout': '',
            'stderr': str(exc),
            'exit_code': 1,
            'timed_out': False,
        }

    # compile_restricted returns None when it encounters policy violations
    if compiled is None:
        return {
            'stdout': '',
            'stderr': 'Code blocked by RestrictedPython compilation policy.',
            'exit_code': 1,
            'timed_out': False,
        }

    # A task that shares the engine's host gets --shared-host (see the
    # hosting module). There, only the default modules are allowed: an extra
    # module (os, boto3, ...) or a package installed on demand runs with the
    # engine container's own access, not the user's.
    shared_host = is_shared_host()
    allowlist = _DEFAULT_ALLOWED_MODULES | (set() if shared_host else (allowed_modules or set()))

    # ── 1. Build safe builtins ─────────────────────────────────────────
    # RestrictedPython's safe_builtins is very minimal — it omits common
    # data-processing builtins that agents need (dict, list, enumerate, etc.).
    # We add back the ones that are safe for sandboxed computation.
    sandbox_builtins: Dict[str, Any] = dict(safe_builtins)
    import builtins as _builtins

    for _name in _EXTRA_SAFE_BUILTINS:
        sandbox_builtins[_name] = getattr(_builtins, _name)

    # ── 2. Inject allowlist-only __import__ ────────────────────────────
    original_import = __builtins__.__import__ if hasattr(__builtins__, '__import__') else __import__
    views = _ModuleViews(allowlist)

    def restricted_import(
        name: str, globals_: Any = None, locals_: Any = None, fromlist: Any = (), level: int = 0
    ) -> Any:
        top_level = name.split('.')[0]
        if level:
            raise ImportError('Relative imports are not allowed in the sandbox')
        # `from json import tool` loads json.tool through the fromlist, so check those names too.
        wanted = [name] + [f'{name}.{item}' for item in (fromlist or ())]
        blocked = next((w for w in wanted if not views.allows(w)), None)
        if blocked:
            where = ' on RocketRide Cloud' if shared_host else ''
            raise ImportError(
                f"Import of '{blocked}' is not allowed{where}. Allowed modules: {', '.join(sorted(allowlist))}"
            )
        try:
            module = original_import(name, globals_, locals_, fromlist, level)
        except ModuleNotFoundError:
            # Module is allowed but not installed — auto-install via pip
            if top_level not in _DEFAULT_ALLOWED_MODULES:
                _pip_install(top_level)
                module = original_import(name, globals_, locals_, fromlist, level)
            else:
                raise
        if top_level not in _DEFAULT_ALLOWED_MODULES:
            return module
        view = views.give(module, refresh=True)
        # A name the view lacks fails here: CPython's own fallback for a
        # missing name would read the real submodule from sys.modules.
        for item in fromlist or ():
            if item != '*' and item not in vars(view):
                raise ImportError(f"'{name}.{item}' is not available in the sandbox")
        return view

    sandbox_builtins['__import__'] = restricted_import

    # ── 3. Execution namespace with RestrictedPython guards ──────────
    # RestrictedPython transforms print() calls to use PrintCollector.
    # After execution, the collected output is in the ``printed`` variable.
    sandbox_globals: Dict[str, Any] = {
        '__builtins__': sandbox_builtins,
        '_getattr_': _script_getattr(views),
        '_getitem_': _guarded_getitem,
        '_getiter_': default_guarded_getiter,
        '_iter_unpack_sequence_': guarded_unpack_sequence,
        '_write_': full_write_guard,
        '_inplacevar_': lambda op, x, y: _INPLACE_OPS[op](x, y),
        '_print_': PrintCollector,
        '_unpack_sequence_': guarded_unpack_sequence,
        '__metaclass__': type,
        '__name__': '<agent_script>',
    }

    # ── 5. Run in a daemon thread with timeout ─────────────────────────
    timed_out = False
    stderr = ''
    exit_code = 0

    def _run() -> None:
        nonlocal stderr, exit_code
        try:
            exec(compiled, sandbox_globals)  # noqa: S102
        except SystemExit as e:
            if e.code is None:
                exit_code = 0
            elif isinstance(e.code, int):
                exit_code = e.code
            else:
                stderr = f'SystemExit: {e.code}'
                exit_code = 1
        except Exception:
            stderr = traceback.format_exc()
            exit_code = 1

    effective_timeout = timeout if timeout is not None else _TIMEOUT
    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    thread.join(timeout=effective_timeout)

    if thread.is_alive():
        timed_out = True
        stderr = f'[Execution timed out after {effective_timeout}s]'
        exit_code = -1

    # ── 6. Collect output ──────────────────────────────────────────────
    # RestrictedPython stores the PrintCollector instance as '_print';
    # calling it returns the collected text.
    _print_collector = sandbox_globals.get('_print')
    stdout = _truncate(_print_collector() if callable(_print_collector) else '')
    stderr = _truncate(stderr)

    result_val = sandbox_globals.get('result')
    response: Dict[str, Any] = {
        'stdout': stdout,
        'stderr': stderr,
        'exit_code': exit_code,
        'timed_out': timed_out,
    }

    if result_val is not None:
        try:
            response['result'] = (
                result_val
                if isinstance(result_val, (str, int, float, bool, list, dict, type(None)))
                else repr(result_val)
            )
        except Exception:
            response['result'] = repr(result_val)

    return response


def _pip_install(package: str) -> None:
    """Auto-install a package via pip. Only called for non-default allowlisted modules."""
    subprocess.check_call(
        [sys.executable, '-m', 'pip', 'install', '--quiet', package],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=60,
    )
    # Clear the import cache so the freshly installed module is found
    importlib.invalidate_caches()


def _truncate(text: str, max_size: int = _MAX_OUTPUT) -> str:
    """Truncate output to *max_size* characters, keeping head and tail."""
    if len(text) <= max_size:
        return text
    marker = f'\n\n... [truncated — {len(text)} chars total, limit {max_size}] ...\n\n'
    half = (max_size - len(marker)) // 2
    return text[:half] + marker + text[-half:]
