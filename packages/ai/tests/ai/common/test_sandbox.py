"""
Unit tests for ai.common.sandbox.execute_sandboxed.

execute_sandboxed compiles agent code through RestrictedPython, executes it
inside a guarded namespace (limited builtins, allowlist-only ``__import__``,
PrintCollector for stdout, watchdog thread for timeout), and returns a
dict with stdout / stderr / exit_code / timed_out / optional result.

RestrictedPython is bundled with the engine via ai/common/requirements.txt,
so the real library is exercised here — no mocking needed for the happy
paths. Tests are written so they finish well before the default 20-second
timeout.
"""

from __future__ import annotations

import builtins
import importlib
import sys
import types

import pytest

from ai.common.sandbox import (
    _DEFAULT_ALLOWED_MODULES,
    _ModuleViews,
    _script_getattr,
    execute_sandboxed,
)


# ---------------------------------------------------------------------------
# Happy path — code execution + result capture
# ---------------------------------------------------------------------------


def test_simple_code_runs_and_collects_stdout():
    """A plain ``print`` call is captured into ``stdout`` and exit_code is 0."""
    result = execute_sandboxed('print("hello world")')
    assert result['exit_code'] == 0
    assert result['timed_out'] is False
    assert 'hello world' in result['stdout']
    assert result['stderr'] == ''


def test_result_variable_is_returned_for_primitive_values():
    """A ``result`` variable in the script is round-tripped in the return dict."""
    result = execute_sandboxed('result = 1 + 2')
    assert result['exit_code'] == 0
    assert result['result'] == 3


@pytest.mark.parametrize(
    'code, expected',
    [
        ('result = 42', 42),
        ('result = 3.14', 3.14),
        ('result = "hello"', 'hello'),
        ('result = True', True),
        ('result = [1, 2, 3]', [1, 2, 3]),
        ('result = {"a": 1, "b": 2}', {'a': 1, 'b': 2}),
        ('result = None', None),  # None is allowed but the dict will omit the key
    ],
)
def test_result_captures_primitive_types(code, expected):
    """All JSON-serialisable primitives in ``result`` are returned as-is."""
    out = execute_sandboxed(code)
    if expected is None:
        assert 'result' not in out  # None result is dropped by the source
    else:
        assert out['result'] == expected


def test_complex_object_falls_back_to_repr():
    """Non-primitive ``result`` values are stringified via ``repr``.

    Sets are not in the primitive allowlist for the ``result`` field
    (``str | int | float | bool | list | dict | None``), so they take the
    ``repr(...)`` fallback path.
    """
    out = execute_sandboxed('result = frozenset([1, 2, 3])')
    assert out['exit_code'] == 0
    assert isinstance(out['result'], str)
    assert 'frozenset' in out['result']


# ---------------------------------------------------------------------------
# Compilation errors
# ---------------------------------------------------------------------------


def test_syntax_error_is_returned_in_stderr():
    """A SyntaxError during compile yields exit_code=1 and the message in stderr."""
    out = execute_sandboxed('def : pass')  # invalid syntax
    assert out['exit_code'] == 1
    assert out['timed_out'] is False
    assert 'invalid' in out['stderr'].lower() or 'syntax' in out['stderr'].lower()


def test_restricted_python_policy_violation_is_blocked():
    """RestrictedPython rejects dunder name access at compile time."""
    out = execute_sandboxed('result = (1).__class__')
    # Compilation either returns None (policy violation) or raises a
    # SyntaxError-shaped message; either way the function exits non-zero.
    assert out['exit_code'] == 1
    assert out['timed_out'] is False
    assert out['stderr']  # non-empty


# ---------------------------------------------------------------------------
# Import allowlist
# ---------------------------------------------------------------------------


def test_allowed_default_module_can_be_imported():
    """``math`` is in the default allowlist; ``math.sqrt`` works inside the sandbox."""
    out = execute_sandboxed('import math\nresult = math.sqrt(16)')
    assert out['exit_code'] == 0
    assert out['result'] == 4.0


def test_disallowed_import_raises_import_error():
    """``os`` is not in the default allowlist; the import is rejected."""
    out = execute_sandboxed('import os\nresult = os.getcwd()')
    assert out['exit_code'] == 1
    assert 'not allowed' in out['stderr']


def test_custom_allowed_modules_extend_the_allowlist():
    """A caller-supplied ``allowed_modules`` set is merged with the defaults.

    Uses ``os``, which is **not** in the default allowlist, so the test
    actually exercises the merge path: the import fails without
    ``allowed_modules`` and succeeds once ``os`` is added.
    """
    # Without the extension, importing ``os`` is blocked.
    blocked = execute_sandboxed('import os\nresult = os.name')
    assert blocked['exit_code'] == 1
    assert 'not allowed' in blocked['stderr']

    # With ``os`` explicitly added, the import succeeds and runs.
    import os as _os

    allowed = execute_sandboxed('import os\nresult = os.name', allowed_modules={'os'})
    assert allowed['exit_code'] == 0
    assert allowed['result'] == _os.name


def test_submodule_top_level_check():
    """The allowlist is enforced on the top-level package, not the dotted submodule."""
    # ``json.decoder`` should be importable because ``json`` is allowed at the top.
    out = execute_sandboxed('import json.decoder\nresult = 1')
    assert out['exit_code'] == 0


# ---------------------------------------------------------------------------
# SystemExit handling
# ---------------------------------------------------------------------------


def test_sys_exit_with_int_code_is_captured():
    """Raise SystemExit(2) becomes exit_code=2 without stderr."""
    out = execute_sandboxed('raise SystemExit(2)')
    assert out['exit_code'] == 2
    assert out['timed_out'] is False
    assert out['stderr'] == ''


def test_sys_exit_with_no_arg_is_treated_as_zero():
    """Raise SystemExit() (no arg) sets exit_code=0."""
    out = execute_sandboxed('raise SystemExit()')
    assert out['exit_code'] == 0


def test_sys_exit_with_message_string_is_captured_in_stderr():
    """Raise SystemExit('msg') captures 'SystemExit: msg' in stderr and exit_code=1."""
    out = execute_sandboxed('raise SystemExit("explicit error")')
    assert out['exit_code'] == 1
    assert 'SystemExit' in out['stderr']
    assert 'explicit error' in out['stderr']


# ---------------------------------------------------------------------------
# Exception handling
# ---------------------------------------------------------------------------


def test_runtime_exception_lands_in_stderr_with_exit_one():
    """An unhandled exception during execution sets exit_code=1 and fills stderr."""
    out = execute_sandboxed('result = 1 / 0')
    assert out['exit_code'] == 1
    assert out['timed_out'] is False
    assert 'ZeroDivisionError' in out['stderr']


# ---------------------------------------------------------------------------
# Timeout
# ---------------------------------------------------------------------------


def test_timeout_exits_with_minus_one_and_timed_out_flag():
    """A long-running script (much longer than the configured timeout) is killed."""
    # 1-second budget; the loop spins for far longer than that.
    out = execute_sandboxed(
        """
total = 0
for i in range(100_000_000):
    total += i
result = total
""",
        timeout=1,
    )
    assert out['timed_out'] is True
    assert out['exit_code'] == -1
    assert '1s' in out['stderr']


# ---------------------------------------------------------------------------
# On the engine's host (--shared-host): default modules only, never an install
# ---------------------------------------------------------------------------


def test_shared_host_ignores_extra_modules(monkeypatch):
    import ai.common.sandbox as sandbox

    installs = []
    monkeypatch.setattr(sandbox, '_pip_install', lambda pkg: installs.append(pkg))
    monkeypatch.setattr(sandbox.sys, 'argv', [*sandbox.sys.argv, '--shared-host'])

    blocked = execute_sandboxed('import os\nresult = os.name', allowed_modules={'os'})
    assert blocked['exit_code'] != 0
    assert 'not allowed on RocketRide Cloud' in str(blocked)

    missing = execute_sandboxed('import some_uninstalled_pkg_xyz', allowed_modules={'some_uninstalled_pkg_xyz'})
    assert missing['exit_code'] != 0
    assert installs == []

    fine = execute_sandboxed('import math\nresult = math.floor(2.5)', allowed_modules={'os'})
    assert fine['exit_code'] == 0


def test_hosted_alone_keeps_extra_modules(monkeypatch):
    import ai.common.sandbox as sandbox

    argv = [a for a in sandbox.sys.argv if a != '--shared-host']
    monkeypatch.setattr(sandbox.sys, 'argv', [*argv, '--hosted'])

    allowed = execute_sandboxed('import os\nresult = os.name', allowed_modules={'os'})
    assert allowed['exit_code'] == 0


# ---------------------------------------------------------------------------
# A default module comes as a view: no module outside the allowlist, no withheld member
# ---------------------------------------------------------------------------

_UNSAFE_BUILTINS = tuple(
    getattr(builtins, name)
    for name in (
        'open',
        'eval',
        'exec',
        'compile',
        '__import__',
        'getattr',
        'setattr',
        'delattr',
        'globals',
        'vars',
        'locals',
        'breakpoint',
        'input',
    )
)

# Written out rather than read from sandbox.py, so that dropping one there fails here.
_WITHHELD = [
    ('base64', 'main'),
    ('calendar', 'LocaleHTMLCalendar'),
    ('calendar', 'LocaleTextCalendar'),
    ('calendar', 'c'),
    ('calendar', 'different_locale'),
    ('calendar', 'main'),
    ('calendar', 'mdays'),
    ('calendar', 'setfirstweekday'),
    ('collections', 'UserDict'),
    ('csv', 'field_size_limit'),
    ('csv', 'register_dialect'),
    ('csv', 'unregister_dialect'),
    ('decimal', 'DefaultContext'),
    ('enum', 'global_enum'),
    ('enum', 'pickle_by_enum_name'),
    ('functools', 'singledispatch'),
    ('functools', 'singledispatchmethod'),
    ('functools', 'update_wrapper'),
    ('functools', 'wraps'),
    ('operator', 'attrgetter'),
    ('operator', 'methodcaller'),
    ('string', 'Formatter'),
    ('time', 'clock_settime'),
    ('time', 'clock_settime_ns'),
    ('time', 'tzset'),
    ('typing', 'get_type_hints'),
]


def _real_member(module_name, member):
    module = importlib.import_module(module_name)
    if not hasattr(module, member):
        pytest.skip(f'{module_name}.{member} does not exist on this platform')
    return getattr(module, member)


def _foreign_modules():
    """(module, name) for each public member of a real default module that is a module outside the list."""
    return [
        (module_name, name)
        for module_name in sorted(_DEFAULT_ALLOWED_MODULES)
        for name, value in sorted(vars(importlib.import_module(module_name)).items())
        if not name.startswith('_')
        and isinstance(value, types.ModuleType)
        and value.__name__.split('.')[0] not in _DEFAULT_ALLOWED_MODULES
    ]


def test_some_default_module_holds_a_foreign_module():
    # pytest skips an empty parameter list instead of failing; this keeps the next test from going empty.
    assert _foreign_modules()


@pytest.mark.parametrize('module_name, name', _foreign_modules())
def test_a_default_module_hands_out_no_foreign_module(module_name, name):
    imported = execute_sandboxed(f'from {module_name} import {name}')
    assert imported['exit_code'] == 1 and 'not available in the sandbox' in imported['stderr']
    read = execute_sandboxed(f'import {module_name}\nresult = hasattr({module_name}, {name!r})')
    assert read['result'] is False


@pytest.mark.parametrize('module_name, member', _WITHHELD)
def test_a_withheld_member_is_not_offered(module_name, member):
    _real_member(module_name, member)
    imported = execute_sandboxed(f'from {module_name} import {member}')
    assert imported['exit_code'] == 1 and 'not available in the sandbox' in imported['stderr']
    read = execute_sandboxed(f'import {module_name}\nvalue = {module_name}.{member}')
    assert read['exit_code'] == 1 and 'not available in the sandbox' in read['stderr']


@pytest.mark.parametrize('module_name, member', _WITHHELD)
def test_the_guard_refuses_a_withheld_member_on_any_object(module_name, member):
    holder = types.SimpleNamespace(member=_real_member(module_name, member))
    getattr_ = _script_getattr(_ModuleViews(set(_DEFAULT_ALLOWED_MODULES)))
    with pytest.raises(AttributeError, match='not available in the sandbox'):
        getattr_(holder, 'member')


@pytest.mark.parametrize('code', ['import json.tool', 'from json import tool'])
def test_a_withheld_submodule_is_not_importable_even_when_loaded(code):
    importlib.import_module('json.tool')
    out = execute_sandboxed(code)
    assert out['exit_code'] == 1 and "'json.tool' is not allowed" in out['stderr']
    assert execute_sandboxed("import json\nresult = hasattr(json, 'tool')")['result'] is False


@pytest.mark.parametrize('module_name', ['copy', 'dataclasses'])
def test_a_module_off_the_default_list_needs_the_pipeline(module_name):
    refused = execute_sandboxed(f'import {module_name}')
    assert refused['exit_code'] == 1 and 'is not allowed' in refused['stderr']
    allowed = execute_sandboxed(f'import {module_name}', allowed_modules={module_name})
    assert allowed['exit_code'] == 0, allowed['stderr']


def test_a_relative_import_is_refused():
    out = execute_sandboxed('from . import json')
    assert out['exit_code'] == 1 and 'Relative imports are not allowed' in out['stderr']


@pytest.mark.filterwarnings('ignore::DeprecationWarning')
def test_two_steps_through_the_guard_reach_nothing_outside_the_list():
    views = _ModuleViews(set(_DEFAULT_ALLOWED_MODULES))
    getattr_ = _script_getattr(views)
    modules = [importlib.import_module(module_name) for module_name, _ in _WITHHELD]
    withheld = [getattr(module, member) for module, (_, member) in zip(modules, _WITHHELD) if hasattr(module, member)]
    todo = [(views.give(importlib.import_module(name), refresh=True), 0) for name in sorted(_DEFAULT_ALLOWED_MODULES)]
    seen = {}  # id -> object, kept alive so an id is not reused while the walk runs
    while todo:
        obj, depth = todo.pop()
        if id(obj) in seen:
            continue
        seen[id(obj)] = obj
        if isinstance(obj, types.ModuleType):
            assert views.is_view(obj), obj.__name__
            assert obj.__name__.split('.')[0] in _DEFAULT_ALLOWED_MODULES
        assert not any(obj is unsafe for unsafe in (*_UNSAFE_BUILTINS, *withheld)), repr(obj)
        if depth == 2:
            continue
        for name in dir(obj):
            if name.startswith('_'):
                continue
            try:
                value = getattr_(obj, name)
            except Exception:
                continue
            todo.append((value, depth + 1))


def test_an_extra_module_keeps_its_own_modules():
    out = execute_sandboxed("import os\nresult = os.path.join('a', 'b')", allowed_modules={'os'})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == sys.modules['os'].path.join('a', 'b')


def test_everyday_code_keeps_working():
    code = """
import collections, datetime, enum, functools, json, math, operator, re, statistics
from typing import List

Point = collections.namedtuple('Point', ['x', 'y'])


class Color(enum.Enum):
    RED = 1


def total(values: List[int]) -> int:
    return functools.reduce(operator.add, values, 0)


result = {
    'json': json.dumps({'a': 1}),
    'point': {'x': Point(1, 2).x, 'y': Point(1, 2).y},
    'color': Color.RED.name,
    'total': total([1, 2, 3]),
    'top': collections.Counter('abca').most_common(1)[0][0],
    'match': re.match('([0-9]+)', '42x').group(1),
    'mean': statistics.mean([1, 2, 3]),
    'second': operator.itemgetter(1)([5, 6]),
    'year': datetime.date(2026, 1, 2).year,
    'floor': math.floor(2.5),
}
"""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == {
        'json': '{"a": 1}',
        'point': {'x': 1, 'y': 2},
        'color': 'RED',
        'total': 6,
        'top': 'a',
        'match': '42',
        'mean': 2,
        'second': 6,
        'year': 2026,
        'floor': 2,
    }
