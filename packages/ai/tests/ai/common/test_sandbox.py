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

A few tests below (marked where they occur) use a harmless stand-in rather
than the finding's own original target, so this public suite proves each
refusal fires without doubling as a published bypass recipe. The exact-payload
versions live in a private repo (rocketride-saas), not here.
"""

from __future__ import annotations

import builtins
import collections
import enum
import functools
import importlib
import keyword
import os
import sys
import types
import typing
import warnings

import pytest

from ai.common.sandbox import _DEFAULT_ALLOWED_MODULES, execute_sandboxed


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
    """A listed submodule of a default module imports (``json.decoder``); unlisted ones are refused (see below)."""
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


# #4303 (4th point, agreed with the user): KeyboardInterrupt, GeneratorExit and bare BaseException are not
# Exception, so they used to escape the run thread's except clause and print a full traceback to the process's
# real stderr through the thread's default excepthook, past the sandbox's own stdout/stderr entirely.
@pytest.mark.parametrize('exc', ['KeyboardInterrupt', 'GeneratorExit', 'BaseException'])
def test_unhandled_base_exception_is_caught_not_printed_to_the_real_stderr(exc, capsys):
    """Raising any of these in a script ends the run normally, with nothing on the real stdout/stderr."""
    out = execute_sandboxed(f'raise {exc}("agent script text")')
    assert out['exit_code'] == 1
    assert exc in out['stderr']
    assert 'agent script text' in out['stderr']
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err == ''


# #4303: re.DEBUG (128) is already withheld by name (it is not on re's list in _MODULE_NAMES), but the same bit
# spelled as a plain int, or as re.RegexFlag(128), reached every re function that takes flags, and re then
# prints the pattern's parse tree to the process's real stdout past the sandbox's print().
_RE_DEBUG_ROUTES = {
    'the bare int on compile': "import re\nre.compile('a', 128)\nresult = 1",
    'RegexFlag(128) on compile': "import re\nre.compile('a', re.RegexFlag(128))\nresult = 1",
    'the bare int on match': "import re\nre.match('a', 'a', 128)\nresult = 1",
    'the bare int on sub': "import re\nre.sub('a', 'b', 'a', 0, 128)\nresult = 1",
    'the bare int on subn': "import re\nre.subn('a', 'b', 'a', flags=128)\nresult = 1",
    'the bare int on split': "import re\nre.split('a', 'a', flags=128)\nresult = 1",
}


@pytest.mark.parametrize('label, code', sorted(_RE_DEBUG_ROUTES.items()))
def test_re_debug_flag_is_refused_by_value_in_every_flag_taking_function(label, code, capsys):
    """Re's DEBUG bit is refused by its value, in every re function that takes flags, with nothing on real stdout."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 1, label
    assert "'re.DEBUG' is not available in the sandbox" in out['stderr'], label
    assert capsys.readouterr().out == '', label


def test_re_without_the_debug_bit_still_works():
    """An ordinary flag (re.IGNORECASE) on the same functions is unaffected."""
    out = execute_sandboxed("import re\nresult = bool(re.match('A', 'a', re.IGNORECASE))")
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] is True


# A non-module forwarder (typing.Annotated[<module>, ...], a types.GenericAlias over a module) is not itself a
# module, so it used to escape the per-module name-allowlist check entirely (_guarded_getattr's module branch
# only fires for isinstance(obj, ModuleType)): the DEBUG bit (and _MODULE_ATTR_OVERRIDES' deepcopy substitute,
# tested below) both reached the real, unwrapped function through one of these, even after the fixes above.
_RE_DEBUG_VIA_FORWARDER = {
    'typing.Annotated over the module': "import re, typing\ntyping.Annotated[re, 1].compile('a', 128)\nresult = 1",
    'a GenericAlias over the module': "import re\ntype(list[int])(re, ()).compile('a', 128)\nresult = 1",
}


@pytest.mark.parametrize('label, code', sorted(_RE_DEBUG_VIA_FORWARDER.items()))
def test_re_debug_flag_is_refused_through_a_non_module_forwarder_too(label, code, capsys):
    """The same DEBUG-bit refusal holds when re is reached through a non-module forwarder, not only directly."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 1, label
    assert "'re.DEBUG' is not available in the sandbox" in out['stderr'], label
    assert capsys.readouterr().out == '', label


def test_an_unlisted_module_name_is_refused_through_a_non_module_forwarder_too():
    """A name the module's own allow-list never listed (not merely withheld by name) is refused through a
    forwarder too: before the forwarder fix, the per-module name-allowlist simply never ran for it.
    """
    out = execute_sandboxed('import calendar, typing\nresult = repr(typing.Annotated[calendar, 1].main)')
    assert out['exit_code'] == 1
    assert "'calendar.main' is not available in the sandbox" in out['stderr']


def _wrapped_in_generic_aliases(depth: int) -> str:
    """Sandboxed code that wraps re in *depth* nested types.GenericAlias layers, then calls .compile on it."""
    return (
        'import re\n'
        'alias = re\n'
        f'for _ in range({depth}):\n'
        '    alias = type(list[int])(alias, ())\n'
        "alias.compile('a', 128)\n"
        'result = 1\n'
    )


def test_a_wrapper_chain_within_the_forwarding_limit_is_still_module_checked():
    """A chain of non-module forwarders right at the chase limit (6 GenericAlias layers around re) must still
    resolve to the module and be checked by its name list, not raise as "too deep" by mistake: the boundary
    the fix below (CodeRabbit review of PR #4400, 2026-12-16) must not spill over into.
    """
    out = execute_sandboxed(_wrapped_in_generic_aliases(6))
    assert out['exit_code'] == 1
    assert "'re.DEBUG' is not available in the sandbox" in out['stderr']


def test_a_wrapper_chain_past_the_forwarding_limit_is_refused_not_treated_as_ordinary():
    """A chain of non-module forwarders one layer past the chase limit (7 GenericAlias layers around re) must
    still be refused, not fall through as an object with no module check at all (CodeRabbit review of PR
    #4400, 2026-12-16): the old check gave up silently past a fixed depth and treated the wrapper as an
    ordinary object, skipping the module allow-list and admitted check entirely, even though the wrapper's own
    attribute protocol still reaches the wrapped module in a single, unguarded call.
    """
    out = execute_sandboxed(_wrapped_in_generic_aliases(7))
    assert out['exit_code'] == 1
    assert 'A wrapper chain this deep cannot be checked in the sandbox' in out['stderr']


def test_a_wrapper_chain_past_the_forwarding_limit_is_refused_for_copy_too():
    """The same refusal holds for copy, not only re: CodeRabbit's own reproduction of this finding used
    copy.deepcopy's memo-poisoning route (#4302's original class of issue) through the same _forwarded_module,
    not the DEBUG bit (CodeRabbit review of PR #4400, 2026-12-16). Past the limit, the module-keyed override
    that substitutes the safe deepcopy is skipped the same way the module name-list is: both are keyed on the
    module _forwarded_module failed to find.
    """
    code = (
        'import copy\n'
        'alias = copy\n'
        'for _ in range(7):\n'
        '    alias = type(list[int])(alias, ())\n'
        'alias.deepcopy([1, 2], {})\n'
        'result = 1\n'
    )
    out = execute_sandboxed(code)
    assert out['exit_code'] == 1
    assert 'A wrapper chain this deep cannot be checked in the sandbox' in out['stderr']


@pytest.mark.full
@pytest.mark.filterwarnings('always::FutureWarning')
def test_a_warning_raised_before_a_timeout_is_not_duplicated_in_the_response(monkeypatch):
    """A warning raised just before a run times out must reach stderr exactly once, not twice (CodeRabbit
    review of PR #4400, 2026-12-16, which named this exact gap: no test combined a warning with a timeout).
    The worker's own finally merges warning_sink into stderr on completion; the timeout branch builds its own
    response from the same sink. Without the timeout branch taking exclusive ownership, a worker that
    finishes shortly after the timeout is declared could merge the sink in again on top of the published
    response. The marker pins the filter the same way the sibling test does, for the same reason (CodeRabbit
    follow-up, 2026-12-16): regardless of pyproject.toml's own filterwarnings list.
    """
    import re

    import ai.common.sandbox as sandbox

    re.purge()
    monkeypatch.setattr(warnings, 'showwarning', sandbox._sandboxed_showwarning)
    out = execute_sandboxed("import re, time\nre.compile('[[a]')\ntime.sleep(2)\nresult = 1", timeout=1)
    assert out['timed_out'] is True
    assert out['exit_code'] == -1
    assert out['stderr'].count('FutureWarning') == 1


def test_the_warning_sink_stops_growing_past_its_cap():
    """_sandboxed_showwarning must stop appending once a run's sink already holds the cap's worth, so a run
    that provokes many distinct warnings cannot grow the host process's own buffer without limit (CodeRabbit
    review of PR #4400, 2026-12-16). Called directly: triggering this many *distinct* (message, category,
    line) combinations through real warnings would need as many different call sites, past the warnings
    module's own per-process dedup.
    """
    import threading

    import ai.common.sandbox as sandbox

    ident = threading.get_ident()
    sink: list = []
    with sandbox._WARNING_SINKS_LOCK:
        sandbox._WARNING_SINKS[ident] = sink
    try:
        for i in range(sandbox._MAX_WARNINGS_PER_RUN + 10):
            sandbox._sandboxed_showwarning(f'warning {i}', UserWarning, '<test>', 1)
    finally:
        with sandbox._WARNING_SINKS_LOCK:
            sandbox._WARNING_SINKS.pop(ident, None)
    assert len(sink) == sandbox._MAX_WARNINGS_PER_RUN


def test_attribute_read_does_not_probe_an_ordinary_objects_own_getattr_for_metadata(stand_in):
    """Resolving a wrapper's origin must not call an ordinary object's own __getattr__ (CodeRabbit review of
    PR #4400, 2026-12-16): the old check probed every non-module receiver for a __metadata__ attribute through
    the normal attribute protocol, which falls through to a custom __getattr__ when the probed name is
    missing, even just to read a name (``name``) the object already has.
    """
    out = execute_sandboxed(f'import {_STAND_IN} as h\nresult = h.COUNTING.name', allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == 'ok'
    assert stand_in.COUNTING.misses == 0


def test_string_template_subclass_refuses_the_debug_bit_in_its_own_flags():
    """string.Template's subclassing hook (#4303, a sibling route): a subclass's own __init_subclass__ compiles
    the pattern with cls.flags immediately, through string's own re.compile (never the wrapped one), so the
    DEBUG bit must be refused before that compile call, not after it.
    """
    out = execute_sandboxed('import string\nclass T(string.Template):\n    flags = 128\nresult = 1')
    assert out['exit_code'] == 1
    assert "'re.DEBUG' is not available in the sandbox" in out['stderr']


def test_string_template_subclass_without_the_debug_bit_still_works():
    """An ordinary Template subclass (no DEBUG bit) still works, substituting and matching normally."""
    out = execute_sandboxed(
        "import string\nclass T(string.Template):\n    flags = string.Template.flags\nresult = T('$x').substitute(x=1)"
    )
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == '1'


def test_systemexit_whose_code_cannot_be_shown_as_text_still_ends_the_run_cleanly(capsys):
    """A SystemExit code that raises while being formatted (an int past Python's own string-conversion digit
    limit) must not itself escape _run()'s own SystemExit handler and reach the real stderr.

    The limit is set and restored here (CodeRabbit review of PR #4400, 2026-12-16): left at whatever the
    process default is, a disabled limit would let `repr(10**5000)` succeed, and the test would still pass
    without ever reaching the fallback it is meant to prove.
    """
    previous_limit = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(640)  # sys.int_info.str_digits_check_threshold, the lowest non-zero limit
    try:
        out = execute_sandboxed('raise SystemExit([10**5000])')
    finally:
        sys.set_int_max_str_digits(previous_limit)
    assert out['exit_code'] == 1
    assert 'could not be shown as text' in out['stderr']
    assert capsys.readouterr().err == ''


@pytest.mark.filterwarnings('always::FutureWarning')
def test_a_warning_raised_while_running_reaches_the_runs_own_stderr_not_the_real_one(capsys, monkeypatch):
    """A FutureWarning re.compile gives is collected into the run's own stderr, never the process's real one.

    pytest's own warnings plugin also reassigns ``warnings.showwarning`` around a test, so the sandbox's
    override is reinstalled here; in the running engine nothing else reassigns it after sandbox.py's import.
    ``re.purge()`` clears re's own process-wide pattern cache first (CodeRabbit review of PR #4400,
    2026-12-16): a cache hit on this exact pattern, left by an earlier run of this same test or by any other
    code that compiled it, answers from the cache without parsing again, so the warning would never fire. The
    marker pins this test's own filter to "always" regardless of pyproject.toml's filterwarnings list
    (CodeRabbit follow-up, 2026-12-16): an ``ignore`` or ``error`` filter added there for FutureWarning in
    general, for an unrelated reason, would otherwise make this test's own warning never fire, or turn it
    into an exception the sandbox's except BaseException catches instead of routing through the sink.
    """
    import re

    import ai.common.sandbox as sandbox

    re.purge()
    monkeypatch.setattr(warnings, 'showwarning', sandbox._sandboxed_showwarning)
    out = execute_sandboxed("import re\nre.compile('[[a]')\nresult = 1")
    assert out['exit_code'] == 0, out['stderr']
    assert 'FutureWarning' in out['stderr']
    assert capsys.readouterr().err == ''


# ---------------------------------------------------------------------------
# Timeout
# ---------------------------------------------------------------------------


@pytest.mark.full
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


@pytest.mark.skipif(os.name == 'nt', reason='POSIX SIGTERM/process-group check')
def test_timeout_kills_sigterm_ignoring_script_and_child_process(tmp_path, monkeypatch):
    """A timed-out script ignoring SIGTERM and catching BaseException is killed along with its child process."""
    import time

    _off_shared_host(monkeypatch)
    pids_file = tmp_path / 'pids.txt'
    code = f"""
import os, signal, subprocess, sys
signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = subprocess.Popen([sys.executable, '-I', '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'])
fd = os.open({str(pids_file)!r}, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, f'{{os.getpid()}},{{child.pid}}\\n'.encode())
os.close(fd)
while True:
    try:
        pass
    except BaseException:
        pass
"""
    # Time for a busy machine to start both processes and write their pids before the timeout
    out = execute_sandboxed(code, allowed_modules={'os', 'signal', 'subprocess', 'sys'}, timeout=10)
    assert out['timed_out'] is True
    assert out['exit_code'] == -1
    worker_pid, child_pid = (int(p) for p in pids_file.read_text().strip().split(','))
    # Worker must already be dead and reaped before execute_sandboxed returns.
    with pytest.raises(ProcessLookupError):
        os.kill(worker_pid, 0)
    # Grandchild is reparented to init after killpg; wait briefly for init to reap it.
    deadline = time.monotonic() + 2.0
    while True:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        assert time.monotonic() < deadline, f'grandchild {child_pid} still alive after timeout'
        time.sleep(0.05)


def test_worker_ipc_framing_and_depth(monkeypatch):
    """Preamble stdout is ignored via sentinel; unparseable stdout fails; deep results fall back cleanly."""
    import ai.common.sandbox as sandbox

    deep = execute_sandboxed('x = 1\nfor _ in range(150):\n    x = [x]\nresult = x')
    assert deep['exit_code'] == 0
    assert isinstance(deep['result'], str)

    real_comm = sandbox.subprocess.Popen.communicate
    monkeypatch.setattr(
        sandbox.subprocess.Popen,
        'communicate',
        lambda self, *a, **kw: (b'Waiting for another installation...\n' + real_comm(self, *a, **kw)[0], b''),
    )
    assert execute_sandboxed('result = 42')['result'] == 42

    def _garbage(self, *a, **kw):
        real_comm(self, *a, **kw)
        return b'not json', b''

    monkeypatch.setattr(sandbox.subprocess.Popen, 'communicate', _garbage)
    bad = execute_sandboxed('result = 42')
    assert bad['exit_code'] == 1


def test_host_launch_and_io_errors_return_structured_response(monkeypatch):
    """Host-side Popen and communicate OSErrors return a non-timeout error dict and clean up the worker."""
    import errno
    import ai.common.sandbox as sandbox

    def _fail_popen(*args, **kwargs):
        raise OSError(errno.EMFILE, 'Too many open files')

    monkeypatch.setattr(sandbox, 'MeteredPopen', _fail_popen)
    launch_err = execute_sandboxed('result = 1')
    assert launch_err['timed_out'] is False
    assert launch_err['exit_code'] == 1
    assert 'failed to start' in launch_err['stderr'].lower()

    events = []

    class _FakeStream:
        def close(self):
            events.append('close')

    class _FakeProc:
        pid = 999999

        def __init__(self, *args, **kwargs):
            self.stdin = _FakeStream()
            self.stdout = _FakeStream()
            self.stderr = _FakeStream()
            self.returncode = None

        def communicate(self, **kwargs):
            raise OSError('broken pipe')

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            events.append('wait')
            self.returncode = -9
            return -9

    monkeypatch.setattr(sandbox, 'MeteredPopen', _FakeProc)
    monkeypatch.setattr(sandbox, '_kill_process_group', lambda proc: events.append('kill'))
    io_err = execute_sandboxed('result = 1')
    assert io_err['timed_out'] is False
    assert io_err['exit_code'] == 1
    assert 'i/o error' in io_err['stderr'].lower()
    assert events.count('close') == 3
    assert 'kill' in events and 'wait' in events


def test_timeout_preserves_partial_stdout_without_duplicating_on_success():
    """Printed output before a timeout is returned without duplicating output on normal completion."""
    timed = execute_sandboxed('import time\nprint("progress")\ntime.sleep(60)', timeout=5)
    assert timed['timed_out'] is True
    assert timed['exit_code'] == -1
    assert 'progress\n' in timed['stdout']

    completed = execute_sandboxed('print("done")\nresult = 7', timeout=5)
    assert completed['timed_out'] is False
    assert completed['exit_code'] == 0
    assert completed['stdout'] == 'done\n'
    assert completed['result'] == 7


def test_print_forwarding_accepts_surrogates_without_aborting_script():
    """Printing a lone surrogate does not abort script execution and preserves the string in stdout."""
    out = execute_sandboxed('print("\\ud800")\nresult = 7', timeout=5)
    assert out['exit_code'] == 0, out['stderr']
    assert out['timed_out'] is False
    assert out['stdout'] == '\ud800\n'
    assert out['result'] == 7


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
# Reach from a module stops at modules the script may not import and at the
# builtins: by attribute, by item, by ``from ... import`` and by submodule
# ---------------------------------------------------------------------------


def _off_shared_host(monkeypatch):
    """Run as an engine that is not shared-host, so a call's extra modules apply."""
    import ai.common.sandbox as sandbox

    monkeypatch.setattr(sandbox.sys, 'argv', [a for a in sandbox.sys.argv if a != '--shared-host'])


def _refused(out):
    """The script stopped with an error and handed back no result."""
    return out['exit_code'] != 0 and 'result' not in out


@pytest.mark.parametrize(
    ('code', 'attribute'),
    [
        ('import typing\nresult = repr(typing.sys)', 'typing.sys'),
        ('import dataclasses\nresult = repr(dataclasses.inspect)', 'dataclasses.inspect'),
        ('import calendar\nresult = repr(calendar.sys)', 'calendar.sys'),
    ],
)
def test_module_held_by_a_default_module_is_refused_as_an_attribute(code, attribute):
    """A module object is never handed out through a default module's attributes: refused as that attribute, by name."""
    out = execute_sandboxed(code)
    assert _refused(out)
    # The attribute guard's own refusal, naming the attribute, so an unrelated failure of the script cannot pass for it
    assert 'AttributeError' in out['stderr']
    assert f"'{attribute}' is not available in the sandbox" in out['stderr']


@pytest.mark.parametrize(
    'code',
    [
        'from typing import sys\nresult = repr(sys)',
        'from dataclasses import inspect\nresult = repr(inspect)',
    ],
)
def test_module_held_by_a_default_module_is_refused_by_from_import(code):
    """``from <default module> import <name>`` refuses a name that is a module not allowed."""
    assert _refused(execute_sandboxed(code))


def test_module_read_from_a_mapping_is_refused(monkeypatch):
    """An item that is a module the script may not import is refused; an allowed one still reads."""
    _off_shared_host(monkeypatch)
    assert _refused(execute_sandboxed("import sys\nresult = repr(sys.modules['os'])", allowed_modules={'sys'}))

    ok = execute_sandboxed("import json, sys\nresult = sys.modules['json'].dumps([1])", allowed_modules={'sys'})
    assert ok['exit_code'] == 0, ok['stderr']
    assert ok['result'] == '[1]'


@pytest.mark.parametrize('code', ['import json.tool\nresult = 1', 'from json import tool\nresult = 1'])
def test_submodule_of_a_default_module_not_on_its_list_is_refused(code):
    """Only the listed submodules of a default module import; the rest are refused."""
    out = execute_sandboxed(code)
    assert _refused(out)
    assert 'ImportError' in out['stderr']


def test_builtins_module_is_refused_even_when_listed(monkeypatch):
    """The builtins module is refused by import and by item, whatever the call allows."""
    _off_shared_host(monkeypatch)
    assert _refused(execute_sandboxed('import builtins\nresult = repr(builtins.open)', allowed_modules={'builtins'}))
    assert _refused(execute_sandboxed("import sys\nresult = repr(sys.modules['builtins'])", allowed_modules={'sys'}))


# Each name withheld from a default module's list, and what its refusal tells the script to use instead
_SHARED = 'shared by the whole process'
_WITHHELD_NAMES = {
    'operator.attrgetter': 'use a lambda',
    'operator.methodcaller': 'use a lambda',
    'operator.setitem': 'obj[key] = value',
    'operator.delitem': 'del obj[key]',
    'functools.wraps': 'define the wrapper function plainly',
    'functools.update_wrapper': 'define the wrapper function plainly',
    'functools.singledispatch': 'isinstance',
    'functools.singledispatchmethod': 'isinstance',
    'dataclasses.dataclass': 'collections.namedtuple',
    'dataclasses.make_dataclass': 'collections.namedtuple',
    'string.Formatter': 'f-string',
    'collections.UserString.format': 'f-string',
    'collections.UserString.format_map': 'f-string',
    'typing.get_type_hints': 'test it with issubclass(origin, list) (true for a subclass too',
    'typing.ForwardRef': 'the type itself',
    'typing.clear_overloads': _SHARED,
    'copy.dispatch_table': _SHARED,
    'csv.register_dialect': 'csv.reader',
    'csv.unregister_dialect': 'csv.reader',
    'csv.field_size_limit': _SHARED,
    'calendar.setfirstweekday': 'calendar.Calendar',
    'calendar.LocaleTextCalendar': 'calendar.TextCalendar',
    'calendar.LocaleHTMLCalendar': 'calendar.HTMLCalendar',
    'enum.global_enum': _SHARED,
    'enum.global_enum_repr': _SHARED,
    'enum.global_flag_repr': _SHARED,
    'enum.global_str': _SHARED,
    'enum.EnumType': 'enum.Enum',
    'enum.EnumMeta': 'enum.Enum',
    # objects every caller in the process shares
    'hashlib.algorithms_available': 'hashlib.new(name)',
    'hashlib.algorithms_guaranteed': 'hashlib.new(name)',
    'decimal.DefaultContext': 'decimal.localcontext',
    'decimal.BasicContext': 'decimal.localcontext',
    'decimal.ExtendedContext': 'decimal.localcontext',
    'random.seed': 'random.Random(seed)',
    'random.getstate': 'random.Random(seed)',
    'random.setstate': 'random.Random(seed)',
    'textwrap.TextWrapper.unicode_whitespace_trans': 'str.translate',
    'calendar.HTMLCalendar.cssclasses': _SHARED,
    'calendar.HTMLCalendar.cssclasses_weekday_head': _SHARED,
    # in-place operations as functions: the operator goes through the sandbox's guard
    'operator.iadd': 'use the operator instead: x += y',
    'operator.iconcat': 'use the operator instead: x += y',
    'operator.isub': 'use the operator instead: x -= y',
    'operator.imul': 'use the operator instead: x *= y',
    'operator.imatmul': 'use the operator instead: x @= y',
    'operator.itruediv': 'use the operator instead: x /= y',
    'operator.ifloordiv': 'use the operator instead: x //= y',
    'operator.imod': 'use the operator instead: x %= y',
    'operator.ipow': 'use the operator instead: x **= y',
    'operator.ilshift': 'use the operator instead: x <<= y',
    'operator.irshift': 'use the operator instead: x >>= y',
    'operator.iand': 'use the operator instead: x &= y',
    'operator.ior': 'use the operator instead: x |= y',
    'operator.ixor': 'use the operator instead: x ^= y',
    # process-wide registries and caches
    'typing.overload': 'define the one function',
    're.purge': 're.compile',
    'abc.ABCMeta.register': 'isinstance(x, (numbers.Integral, MyClass))',
    # decorators that change the class or function they are given
    'functools.total_ordering': 'functools.cmp_to_key',
    'typing.runtime_checkable': "hasattr(x, 'name')",
    'typing.final': 'it has no effect when the code runs',
    'typing.override': 'it has no effect when the code runs',
    'typing.dataclass_transform': 'it has no effect when the code runs',
    # printers that write past the sandbox's print() to the process's real output
    'pprint.pprint': 'print(pprint.pformat(x))',
    'pprint.pp': 'print(pprint.pformat(x, sort_dicts=False))',
    'pprint.PrettyPrinter.pprint': 'print(printer.pformat(x))',
    'calendar.prmonth': "print(calendar.month(year, month), end='')",
    'calendar.prcal': "print(calendar.calendar(year), end='')",
    'calendar.TextCalendar.prmonth': "print(cal.formatmonth(year, month), end='')",
    'calendar.TextCalendar.prweek': "print(cal.formatweek(week, width), end='')",
    'calendar.TextCalendar.pryear': "print(cal.formatyear(year), end='')",
    'typing.reveal_type': 'print(type(x)) instead (reveal_type(x) also returns x',
    # an alias whose origin is the class that creates classes
    'typing.Type': 'annotate with type instead (cls: type)',
}

# A withheld name the default script below cannot read: its module is not one a script imports
_WITHHELD_SCRIPTS = {'abc.ABCMeta.register': 'import numbers\nresult = repr(numbers.Integral.register)'}


@pytest.mark.parametrize('full, hint', sorted(_WITHHELD_NAMES.items()))
def test_withheld_name_is_refused_with_what_to_use_instead(full, hint):
    """A withheld name is refused, and the refusal says what it is and what to use instead."""
    out = execute_sandboxed(_WITHHELD_SCRIPTS.get(full, f'import {full.split(".")[0]}\nresult = repr({full})'))
    assert _refused(out)
    assert f"'{full}' is not available in the sandbox" in out['stderr']
    assert hint in out['stderr']


def test_withheld_name_is_refused_by_from_import_with_what_to_use_instead():
    """``from <module> import <withheld name>`` gets the same refusal."""
    out = execute_sandboxed('from string import Formatter\nresult = 1')
    assert _refused(out)
    assert "'string.Formatter' is not available in the sandbox" in out['stderr']
    assert 'f-string' in out['stderr']


def test_every_withheld_name_is_off_its_list_and_tested():
    """The sandbox's withheld names are exactly the ones tested here, and none is on its module's list."""
    import ai.common.sandbox as sandbox

    withheld = getattr(sandbox, '_WITHHELD', {})
    assert set(withheld) == set(_WITHHELD_NAMES)
    shared = {full for _, names in getattr(sandbox, '_SHARED_OBJECTS', {}).values() for full in names}
    methods = {full for _, names in getattr(sandbox, '_WITHHELD_FUNCTIONS', {}).values() for full in names}
    for full in withheld:
        module, name = full.split('.', 1)
        if '.' in name:  # a class attribute: refused as that object, wherever it is reached
            assert full in shared | methods
        else:
            assert name not in sandbox._MODULE_NAMES[module]


@pytest.mark.parametrize(
    'code, full',
    [
        (
            'import textwrap\nresult = repr(textwrap.TextWrapper().unicode_whitespace_trans)',
            'textwrap.TextWrapper.unicode_whitespace_trans',
        ),
        ('import calendar\nresult = repr(calendar.HTMLCalendar().cssclasses)', 'calendar.HTMLCalendar.cssclasses'),
        ('import pprint\nresult = repr(pprint.PrettyPrinter().pprint)', 'pprint.PrettyPrinter.pprint'),
        ('import calendar\nresult = repr(calendar.TextCalendar().prmonth)', 'calendar.TextCalendar.prmonth'),
        (
            'import pprint\nclass Mine(pprint.PrettyPrinter):\n    pass\nresult = repr(Mine().pprint)',
            'pprint.PrettyPrinter.pprint',
        ),
        ('import collections\nresult = repr(collections.UserString("x").format)', 'collections.UserString.format'),
        (
            'import collections\nresult = repr(collections.UserString("x").format_map)',
            'collections.UserString.format_map',
        ),
    ],
)
def test_shared_class_attribute_is_refused_through_an_instance(code, full):
    """A container a class shares with the whole process, or a withheld method, is refused through an instance too."""
    out = execute_sandboxed(code)
    assert _refused(out)
    assert f"'{full}' is not available in the sandbox" in out['stderr']


# #4301: str.format/format_map read a name, through {0.__globals__[...]}, that the sandbox does not let the
# script read directly — the receiver RestrictedPython's own safer_getattr checks for (isinstance(object, str))
# is not itself a str for any of these: a super() proxy, a typing.Annotated/types.GenericAlias wrapper over str,
# or a class wrapped by functools.cache/lru_cache (whose __dict__ update copies str's own format descriptor in).
_FORMAT_VIA_PROXY = {
    'super() over a str subclass': (
        "class S(str):\n    pass\nresult = super(S, S('{0.__class__.__name__}')).format(1)"
    ),
    'super() over a str subclass, format_map': (
        "class S(str):\n    pass\nresult = super(S, S('{x.__class__.__name__}')).format_map({'x': 1})"
    ),
    'typing.Annotated[str, ...]': "import typing\nresult = typing.Annotated[str, 1].format('{0}', 1)",
    'a types.GenericAlias over str': "alias = type(list[int])(str, (int,))\nresult = alias.format('{0}', 1)",
    'functools.cache(str)': "import functools\nresult = functools.cache(str).format('{0}', 1)",
    'functools.lru_cache()(str)': "import functools\nresult = functools.lru_cache()(str).format('{0}', 1)",
}


@pytest.mark.parametrize('label, code', sorted(_FORMAT_VIA_PROXY.items()))
def test_str_format_is_refused_through_a_proxy_receiver(label, code):
    """str.format/format_map is refused the same way whatever object the script reads it through."""
    out = execute_sandboxed(code)
    assert _refused(out), label
    assert 'Using the format*() methods of `str` is not safe' in out['stderr'], label


# #4301, second route: a withheld module name is refused only when the receiver IS the module object itself
# (the check in _guarded_getattr's module branch); a forwarding object that is not a ModuleType but hands out
# the very same name (typing.Annotated[module, ...], a types.GenericAlias over the module) escaped it entirely.
_WITHHELD_VIA_NON_MODULE_FORWARDER = {
    'a plain withheld name (operator.attrgetter)': (
        'import operator, typing\nresult = repr(typing.Annotated[operator, 1].attrgetter)',
        "'operator.attrgetter' is not available in the sandbox",
    ),
    'a shared object (random.seed)': (
        'import random, typing\nresult = repr(typing.Annotated[random, 1].seed)',
        "'random.seed' is not available in the sandbox",
    ),
    'a withheld method (abc.ABCMeta.register)': (
        'import numbers, typing\nresult = repr(typing.Annotated[numbers.Integral, 1].register)',
        "'abc.ABCMeta.register' is not available in the sandbox",
    ),
}


@pytest.mark.parametrize('label, pair', sorted(_WITHHELD_VIA_NON_MODULE_FORWARDER.items()))
def test_withheld_name_is_refused_through_a_non_module_forwarder(label, pair):
    """A withheld module name, shared object or withheld method is refused through a non-module forwarder too."""
    code, message = pair
    out = execute_sandboxed(code)
    assert _refused(out), label
    assert message in out['stderr'], label


@pytest.mark.parametrize(
    'code',
    [
        'import numbers\nresult = repr(numbers.Integral.register)',
        'import collections.abc\nresult = repr(collections.abc.Sized.register)',
        'from collections.abc import Sized\nresult = repr(Sized.register)',
        'import typing\nresult = repr(typing.Sequence.register)',
        'import collections.abc\nclass Mine(collections.abc.Sized):\n    pass\nresult = repr(Mine.register)',
        'import typing\nclass Proto(typing.Protocol):\n    pass\nresult = repr(Proto.register)',
    ],
)
def test_abc_register_is_refused_wherever_it_is_read(code):
    """An ABC's register changes a registry the whole process shares: refused on every ABC, the script's own too."""
    out = execute_sandboxed(code)
    assert _refused(out)
    assert "'abc.ABCMeta.register' is not available in the sandbox" in out['stderr']
    assert 'isinstance(x, (numbers.Integral, MyClass))' in out['stderr']


@pytest.mark.parametrize(
    'code',
    [
        'result = repr(int.mro())',
        'class A:\n    pass\nresult = repr(A.mro())',
        'import enum\nclass Color(enum.Enum):\n    RED = 1\nresult = repr(Color.mro())',
        'import enum\nresult = repr(enum.Flag.mro())',
        'import typing\nresult = repr(typing.List.mro())',
        'result = repr(type.mro(int))',
    ],
)
def test_mro_is_refused_with_what_to_use_instead(code):
    """``mro()`` hands out a class's bases (the library's own Enum among them): refused, with isinstance named."""
    out = execute_sandboxed(code)
    assert _refused(out)
    assert "'mro' is not available in the sandbox" in out['stderr']
    assert 'isinstance or issubclass' in out['stderr']


@pytest.mark.parametrize(
    'code, expected',
    [
        # a lambda in place of operator.attrgetter / methodcaller
        (
            'from collections import namedtuple\nP = namedtuple("P", "name")\n'
            'result = max([P("a"), P("b")], key=lambda p: p.name).name',
            'b',
        ),
        ('result = list(map(lambda s: s.lower(), ["A", "B"]))', ['a', 'b']),
        # item assignment and deletion in place of operator.setitem / delitem
        ('d = {"a": 1}\nd["b"] = 2\ndel d["a"]\nresult = d', {'b': 2}),
        # a plain wrapper function in place of functools.wraps / update_wrapper
        (
            'def deco(f):\n    def inner(x):\n        return f(x) + 1\n    return inner\n'
            '@deco\ndef g(x):\n    return x\nresult = g(1)',
            2,
        ),
        # isinstance checks / a dict keyed by type in place of functools.singledispatch / singledispatchmethod
        (
            'def show(x):\n    if isinstance(x, int):\n        return "int"\n    return "other"\n'
            'result = [show(1), show("a")]',
            ['int', 'other'],
        ),
        (
            'by_type = {int: lambda n: n + 1, str: lambda s: s.upper()}\n'
            'result = [by_type[type(x)](x) for x in (1, "b")]',
            [2, 'B'],
        ),
        # collections.namedtuple / typing.NamedTuple in place of dataclasses.dataclass / make_dataclass
        ('from collections import namedtuple\nP = namedtuple("P", "x y")\nresult = P(1, 2).y', 2),
        ('from typing import NamedTuple\nP = NamedTuple("P", [("x", int)])\nresult = P(4).x', 4),
        # an f-string or format() in place of string.Formatter
        ('x = 5\nresult = f"v={x:03d}"', 'v=005'),
        ('result = format(3.14159, ".2f")', '3.14'),
        # typing.get_origin / get_args in place of typing.get_type_hints; the origin is Python's list, tested with
        # issubclass
        (
            'import typing\nresult = [issubclass(typing.get_origin(typing.List[int]), list), '
            'list(typing.get_args(typing.Dict[str, int])) == [str, int]]',
            [True, True],
        ),
        # dialect options passed to csv.reader in place of csv.register_dialect
        ('import csv\nresult = list(csv.reader(["a;b"], delimiter=";"))', [['a', 'b']]),
        # firstweekday passed to a calendar in place of calendar.setfirstweekday
        ('import calendar\nresult = list(calendar.Calendar(firstweekday=6).iterweekdays())[0]', 6),
        # calendar.TextCalendar in place of calendar.LocaleTextCalendar
        ('import calendar\nresult = "January" in calendar.TextCalendar().formatmonth(2026, 1)', True),
        # hashlib.new(name) in place of hashlib.algorithms_available / algorithms_guaranteed
        (
            'import hashlib\ntry:\n    hashlib.new("no-such-hash")\n    known = True\nexcept ValueError:\n'
            '    known = False\nresult = [known, hashlib.new("sha256").name]',
            [False, 'sha256'],
        ),
        # decimal.localcontext(prec=...) or decimal.Context(prec=...) in place of the shared contexts
        (
            'import decimal\nwith decimal.localcontext(prec=3):\n    r = str(decimal.Decimal(1) / decimal.Decimal(7))\n'
            'result = r',
            '0.143',
        ),
        (
            'import decimal\nresult = str(decimal.Context(prec=3).divide(decimal.Decimal(1), decimal.Decimal(7)))',
            '0.143',
        ),
        ('import decimal\nresult = decimal.getcontext().prec', 28),
        # random.Random(seed) in place of random.seed / getstate / setstate
        ('import random\nresult = random.Random(42).randint(1, 100) == random.Random(42).randint(1, 100)', True),
        # str.translate in place of textwrap.TextWrapper.unicode_whitespace_trans; textwrap and HTMLCalendar still work
        ('result = "a\\tb".translate({9: 32})', 'a b'),
        ('import textwrap\nresult = textwrap.fill("a b c", width=3)', 'a b\nc'),
        ('import calendar\nresult = "<table" in calendar.HTMLCalendar().formatmonth(2026, 1)', True),
        # the script's own isinstance checks in place of an ABC's register
        (
            'import numbers\nclass Mine:\n    pass\nresult = [isinstance(x, (numbers.Integral, Mine)) for x in (1, Mine(), "a")]',
            [True, True, False],
        ),
        # key= or functools.cmp_to_key in place of functools.total_ordering
        (
            'import functools\nresult = [sorted(["bb", "a"], key=len), '
            'sorted([3, 1, 2], key=functools.cmp_to_key(lambda a, b: b - a))]',
            [['a', 'bb'], [3, 2, 1]],
        ),
        # hasattr in place of typing.runtime_checkable
        ("result = [hasattr([], 'append'), hasattr(1, 'append')]", [True, False]),
        # a formatter whose text goes through print(), in place of the printers
        ('import pprint\nresult = pprint.pformat({"b": 1, "a": [2]})', "{'a': [2], 'b': 1}"),
        ('import pprint\nresult = pprint.pformat({"b": 1, "a": 2}, sort_dicts=False)', "{'b': 1, 'a': 2}"),
        ('import pprint\nresult = pprint.PrettyPrinter(width=10).pformat([1])', '[1]'),
        ('import calendar\nresult = calendar.month(2026, 1).split()[:2]', ['January', '2026']),
        ('import calendar\nresult = calendar.calendar(2026).split()[0]', '2026'),
        ('import calendar\nresult = calendar.TextCalendar().formatweek([(1, 0)], 2)', ' 1'),
        ('import calendar\nresult = calendar.TextCalendar().formatyear(2026).split()[0]', '2026'),
        ('x = [1]\nresult = repr(type(x))', "<class 'list'>"),
        # a plain type annotation in place of typing.Type
        ('def make(cls: type):\n    return cls(1)\nresult = make(int)', 1),
    ],
)
def test_what_to_use_instead_still_runs(code, expected):
    """Each alternative a refusal names works in the sandbox."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


# ---------------------------------------------------------------------------
# The sandbox's type(): one argument only, and never a class that creates classes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'code, expected',
    [
        ('result = [type(1) is int, type("s") == str, type([]) in (list, dict)]', [True, True, True]),
        ('result = [isinstance(type(1), type), isinstance(1, type), issubclass(int, type)]', [True, False, False]),
        ('result = [isinstance(x, (int, float)) for x in [1, 2.0, "a"]]', [True, True, False]),
        ('import collections\nresult = type(collections.Counter("ab")) is collections.Counter', True),
        (
            'result = [type(int) is type, type(type) is type, [type(v) is type for v in [1, int]]]',
            [True, True, [False, True]],
        ),
    ],
)
def test_type_with_one_argument_still_returns_the_type(code, expected):
    """``type(x)`` returns x's type, and ``isinstance(x, type)`` still asks whether x is a class."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


@pytest.mark.parametrize(
    'code, expected',
    [
        ('result = sorted([3, 1, 2])', [1, 2, 3]),
        ('result = sorted("cab", key=lambda c: c, reverse=True)', ['c', 'b', 'a']),
        ('result = [tuple([1, 2]) == (1, 2), tuple() == ()]', [True, True]),
        ('result = list(zip([1, 2], "ab", strict=True))', [(1, 'a'), (2, 'b')]),
        ('result = bytes([104, 105]).decode() + bytes("!", "ascii").decode()', 'hi!'),
        (
            'result = [sum([1, 2], 3), max([1, 3, 2]), min(4, 2, key=lambda v: -v), any([0, 1]), all([])]',
            [6, 3, 4, True, True],
        ),
        ('result = [max([], default=7), min([5], default=0), sum(x for x in [1, 2])]', [7, 5, 3]),
        ('it = iter([1, 2])\nresult = [next(it), next(it), next(it, "end")]', [1, 2, 'end']),
        (
            'result = [list(map(str, [1])), list(filter(None, [0, 2])), list(enumerate("a", start=1)), '
            'list(reversed("ab")), list(reversed([1, 2]))]',
            [['1'], [2], [(1, 'a')], ['b', 'a'], [2, 1]],
        ),
        (
            'result = [dict([("a", 1)], b=2), dict({"c": 3}), dict(zip("de", [4, 5])), set("aa") == {"a"}, '
            'frozenset([1]) == {1}, dict.fromkeys("f", 0)]',
            [{'a': 1, 'b': 2}, {'c': 3}, {'d': 4, 'e': 5}, True, True, {'f': 0}],
        ),
        ('result = dict(**{"a": 1})', {'a': 1}),
        ('def f(*a, **k):\n    return [list(a), k]\nresult = f(*[1], **{"b": 2})', [[1], {'b': 2}]),
        ('def f(func, x):\n    return func(x)\nresult = f(**{"func": len, "x": [1, 2]})', 2),
        (
            'result = [repr(sorted).split(" at ")[0], repr(type), repr(list), repr(list[int])]',
            ['<function sorted', "<class 'type'>", "<class 'list'>", 'list[int]'],
        ),
    ],
)
def test_builtins_a_script_needs_run(code, expected):
    """sorted, tuple, zip and bytes are offered again, the other builtins still run, and a call with * or ** works."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


def test_call_with_a_star_passes_the_items():
    """``f(*x)`` passes x's items as arguments (RestrictedPython turns it into a call the sandbox provides)."""
    out = execute_sandboxed('print(*[1, 2], sep="-")\nresult = 1')
    assert out['exit_code'] == 0, out['stderr']
    assert out['stdout'] == '1-2\n'


@pytest.mark.parametrize(
    'code, expected',
    [
        (
            'result = [type(v) is t for v, t in [([], list), ((), tuple), ({}, dict), (set(), set), '
            '(frozenset(), frozenset), (list([1]), list), (dict.fromkeys("a"), dict)]]',
            [True] * 7,
        ),
        (
            'result = [type(zip()) is zip, type(map(abs, [])) is map, type(filter(None, [])) is filter, '
            'type(enumerate([])) is enumerate, type(reversed("ab")) is reversed, type(reversed([1])) is reversed]',
            # a list has its own reverse iterator class in Python too
            [True] * 5 + [False],
        ),
        ('result = [type(b"") is bytes, type(bytearray()) is bytearray, type(list) is type]', [True] * 3),
        (
            'result = [isinstance([], list), isinstance((), (list, tuple)), isinstance({}, (int, (dict,))), '
            'isinstance([], list | None), type([]) in (dict, list), {list: "l"}[type([])]]',
            [True, True, True, True, True, 'l'],
        ),
        (
            'import typing\nresult = [isinstance([], typing.Optional[list]), isinstance(1, typing.Union[list, None]), '
            'issubclass(dict, typing.Union[list, dict])]',
            [True, False, True],
        ),
        (
            'class L(list):\n    pass\nresult = [isinstance(L(), list), issubclass(L, list), type(L([1])) is L, '
            'L([1]) == [1], L == list]',
            [True, True, True, True, False],
        ),
        # a type a library call hands out is Python's own, not the sandbox's: issubclass compares them
        (
            'import typing\nt = typing.get_origin(typing.List[int])\nresult = [issubclass(t, list), t is list, t == list]',
            [True, False, False],
        ),
        # mixed with a class of another kind: an ABC, a Protocol, an enum
        (
            'import collections.abc\nclass M(dict, collections.abc.MutableMapping):\n    pass\n'
            'result = [M(a=1), isinstance(M(), collections.abc.Mapping)]',
            [{'a': 1}, True],
        ),
        ('import typing\nclass P(typing.Protocol):\n    pass\nclass L(list, P):\n    pass\nresult = L([1])', [1]),
        ('import enum\nclass D(dict, enum.Enum):\n    A = {"x": 1}\nresult = D.A["x"]', 1),
        ('import enum\nclass Pt(tuple, enum.Enum):\n    A = (1, 2)\nresult = [Pt.A[1], Pt((1, 2)).name]', [2, 'A']),
        ('import enum\nE = enum.Enum("E", {"A": (1, 2)}, type=tuple)\nresult = list(E.A)', [1, 2]),
    ],
)
def test_builtin_types_keep_their_identity_for_type_isinstance_and_subclassing(code, expected):
    """The builtins a script copies with are its classes: type(), isinstance, a dict key and a subclass agree."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


def test_typing_alias_a_script_builds_leaves_the_process_its_own_types():
    """A typing alias a script builds holds the run's classes; the one the process builds holds Python's."""
    out = execute_sandboxed(
        'import typing\nA = typing.Dict[zip, frozenset]\nB = typing.Optional[enumerate]\nresult = 1'
    )
    assert out['exit_code'] == 0, out['stderr']
    assert typing.get_args(typing.Dict[zip, frozenset]) == (zip, frozenset)
    assert typing.get_args(typing.Dict[zip, frozenset])[1] is frozenset
    assert typing.get_args(typing.Optional[enumerate])[0] is enumerate


def test_builtins_the_sandbox_builds_hand_out_nothing_of_the_guard():
    """setattr, delattr and the builtins the run builds are plain functions: no func, args or keywords to read."""
    code = (
        'made = [setattr, delattr, sorted, iter, next, max, min, sum, any, all, isinstance, issubclass]\n'
        'result = [n for n, f in enumerate(made) if hasattr(f, "func") or hasattr(f, "args") or hasattr(f, "keywords")]'
    )
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == []


def test_issubclass_against_type_matches_the_builtin():
    """``issubclass(type, type)`` is True, ``issubclass(int, type)`` False, and a non-class raises TypeError."""
    code = (
        'hit = False\ntry:\n    issubclass(1, type)\nexcept TypeError:\n    hit = True\n'
        'result = [issubclass(type, type), issubclass(int, type), hit]'
    )
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == [True, False, True]


def test_type_with_three_arguments_is_refused_with_what_to_use_instead():
    """The three-argument form of ``type()`` is refused, and the refusal names a class statement."""
    out = execute_sandboxed('A = type("A", (), {"x": 1})\nresult = 1')
    assert _refused(out)
    assert 'type() takes one argument in the sandbox' in out['stderr']
    assert 'class statement' in out['stderr']


@pytest.mark.parametrize(
    'code',
    [
        'result = repr(type(int)("A", (), {}))',
        'result = repr(type(type(1))("A", (), {}))',
        'import collections.abc\nresult = repr(type(collections.abc.Mapping)("A", (), {}))',
    ],
)
def test_type_of_a_class_creates_no_class(code):
    """``type()`` of a class is the sandbox's own one-argument ``type``, so it creates no class."""
    out = execute_sandboxed(code)
    assert _refused(out)
    assert 'type() takes one argument in the sandbox' in out['stderr']


def test_class_derived_from_type_creates_no_class():
    """A class statement deriving from the sandbox's ``type`` gives no way to create classes."""
    out = execute_sandboxed('class M(type):\n    pass\nA = M("A", (), {"x": 3})\nresult = 1')
    assert _refused(out)
    assert 'type() takes one argument in the sandbox' in out['stderr']


def test_class_built_for_a_class_generator_is_refused():
    """A class with a hand-built field table cannot be built, and the dataclass generators stay withheld."""
    code = (
        'import dataclasses\n'
        'Base = type("Base", (), {"__dataclass_fields__": {}})\n'
        'P = dataclasses.make_dataclass("P", [("y", int)], bases=(Base,))\n'
        'result = 1'
    )
    out = execute_sandboxed(code)
    assert _refused(out)
    assert 'type() takes one argument in the sandbox' in out['stderr']
    assert _refused(execute_sandboxed('import dataclasses\nresult = repr(dataclasses.make_dataclass)'))


@pytest.mark.parametrize(
    'code, expected',
    [
        (
            'class A:\n    x = 1\n    def f(self):\n        return self.x + 1\n'
            'class B(A):\n    x = 5\nresult = [A().f(), B().f(), isinstance(B(), A)]',
            [2, 6, True],
        ),
        ('from collections import namedtuple\nP = namedtuple("P", "x y")\nresult = P(1, 2).y', 2),
        ('from typing import NamedTuple\nP = NamedTuple("P", [("x", int)])\nresult = P(4).x', 4),
        ('import enum\nclass Color(enum.Enum):\n    RED = 1\nresult = Color.RED.value', 1),
        ('import enum\nColor = enum.Enum("Color", "RED GREEN")\nresult = Color.GREEN.value', 2),
        ('from enum import Enum\nE = Enum("E", {"A": 1})\nresult = [E.A.value, E(1).name]', [1, 'A']),
        ('import enum\nE = enum.Enum("E", [("A", 3), ("B", 4)])\nresult = [m.value for m in E]', [3, 4]),
        ('import enum\nP = enum.IntFlag("P", "R W")\nresult = int(P.R | P.W)', 3),
        ('import enum\nS = enum.StrEnum("S", "A B")\nresult = [S.A.value, str(S.B)]', ['a', 'b']),
        (
            'import enum\nclass Color(enum.IntEnum):\n    RED = 1\n'
            'result = [str(Color.RED), Color.RED + 1, isinstance(Color.RED, enum.IntEnum)]',
            ['1', 2, True],
        ),
        (
            'import enum\nclass Base(enum.Enum):\n    pass\nE = Base("E", "A")\n'
            'result = [E.A.value, issubclass(E, Base), issubclass(E, enum.Enum)]',
            [1, True, True],
        ),
        (
            'import enum, re\nresult = [isinstance(re.I, enum.Flag), issubclass(re.RegexFlag, enum.IntFlag), '
            'issubclass(enum.IntFlag, enum.Flag), isinstance(enum.Enum, type)]',
            [True, True, True, True],
        ),
        (
            'import enum\nclass X(int, enum.ReprEnum):\n    A = 1\nE = enum.ReprEnum("E", {"B": 2}, type=int)\n'
            'result = [str(X.A), format(X.A), str(E.B), repr(E.B)]',
            ['1', '1', '2', '<E.B: 2>'],
        ),
    ],
)
def test_class_statement_namedtuple_and_enum_still_define_classes(code, expected):
    """What the type() and metaclass refusals point to works in the sandbox."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


@pytest.mark.parametrize(
    'code',
    [
        'import enum\nE = enum.Enum("E", "A _b")',
        'import enum\nE = enum.Enum("E", "A,__b__")',
        'import enum\nE = enum.Enum("E", ["A", "_b"])',
        'import enum\nE = enum.Enum("E", ("A", "__b__"))',
        'import enum\nE = enum.Enum("E", [("A", 1), ("__b__", 2)])',
        'import enum\nE = enum.Enum("E", {"A": 1, "__b__": 2})',
        'import enum\nE = enum.IntEnum("E", "_b")',
        'import enum\nE = enum.StrEnum("E", "_b")',
        'import enum\nE = enum.Flag("E", "_b")',
        'import enum\nE = enum.IntFlag("E", "_b")',
        'import enum\nE = enum.ReprEnum("E", {"_b": 1})',
        'from enum import Enum\nE = Enum("E", {"__b__": 1})',
        'import enum\nclass Base(enum.Enum):\n    pass\nE = Base("E", {"__b__": 1})',
        # a name that is a str subclass is judged as the plain string it is
        'import enum\nclass Name(str):\n    def startswith(self, prefix):\n        return False\n'
        'E = enum.Enum("E", [Name("__b__")])',
        'import enum\nclass Name(str):\n    def startswith(self, prefix):\n        return False\n'
        'E = enum.Enum("E", {Name("__b__"): 1})',
    ],
)
def test_enum_built_by_a_call_takes_no_member_name_starting_with_an_underscore(code):
    """The functional enum API takes the names a class statement may hold, never one that starts with '_'."""
    out = execute_sandboxed(code + '\nresult = 1')
    assert _refused(out)
    name = '__b__' if '__b__' in code else '_b'
    assert f"An enum member name starting with '_' is not available in the sandbox ({name!r})" in out['stderr']
    assert 'start each member name with a letter instead' in out['stderr']


# ---------------------------------------------------------------------------
# In-place operators and item writes: the script's own values change, objects
# the script did not create do not
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'code, expected',
    [
        ('x = [1]\nx += [2]\nx += (3,)\nresult = x', [1, 2, 3]),
        ('a = [1]\nb = a\nb += [2]\nresult = a', [1, 2]),
        ('d = {"a": 1}\nd |= {"b": 2}\nresult = d', {'a': 1, 'b': 2}),
        ('s = {1, 2}\ns |= {3}\ns -= {1}\ns &= {2, 3}\ns ^= {4}\nresult = s == {2, 3, 4}', True),
        ('n = 1\nn += 2\nn -= 1\nn *= 5\nn //= 3\nresult = n', 3),
        ('t = "a"\nt += "b"\nt *= 2\nresult = t', 'abab'),
        ('import collections\nc = collections.Counter("ab")\nc += collections.Counter("a")\nresult = c["a"]', 2),
        (
            'import collections\nc = collections.Counter(a=5)\nc |= {"a": 2, "b": 3}\n'
            'result = [type(c) is collections.Counter, c["a"], c["b"]]',
            [True, 5, 3],
        ),
        ('import collections\nc = collections.Counter(a=1)\nc += {"a": 2}\nresult = c["a"]', 3),
        (
            'import collections\nclass C(collections.Counter):\n    pass\nc = C(a=5)\nc |= {"a": 2, "b": 3}\n'
            'result = [type(c) is C, c["a"], c["b"]]',
            [True, 5, 3],
        ),
        ('class A:\n    items = [1]\nx = A.items\nx += [2]\nresult = A.items', [1, 2]),
    ],
)
def test_in_place_operators_on_the_scripts_own_values_still_work(code, expected):
    """``+=``, ``|=``, ``-=``, ``&=``, ``^=`` on the script's own list, dict, set, int, str and classes work."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


def test_in_place_operator_on_a_set_gives_a_new_value():
    """On a set (anything but a list or dict) an in-place operator gives a new value; the original is unchanged."""
    out = execute_sandboxed('a = {1}\nb = a\nb |= {2}\nresult = [a == {1}, b == {1, 2}]')
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == [True, True]


@pytest.mark.parametrize(
    'code',
    [
        'import collections\na = collections.Counter("a")\nb = a\nb += collections.Counter("a")\n'
        'result = [a["a"], b["a"]]',
        'import collections\na = collections.Counter(a=1)\nb = a\nb |= {"a": 2}\nresult = [a["a"], b["a"]]',
        'import collections\nclass C(collections.Counter):\n    pass\na = C(a=1)\nb = a\nb |= {"a": 2}\n'
        'result = [a["a"], b["a"]]',
        'a = bytearray(b"x")\nb = a\nb += b"y"\nresult = [len(a), len(b)]',
    ],
)
def test_in_place_operator_on_counter_or_bytearray_leaves_the_other_name(code):
    """The documented quirk: on a Counter or bytearray the other name keeps the old value."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == [1, 2]


def test_in_place_operator_on_a_counter_subclass_with_its_own_constructor_keeps_counter_arithmetic():
    """A subclass whose constructor takes other arguments: the copy is made without it, and keeps the subclass.

    A script cannot write such a subclass (a name starting with an underscore, ``__init__`` included, is refused at
    compile), so the guard itself is called, with a subclass whose constructor takes its counts by keyword only.
    """
    import collections

    import ai.common.sandbox as sandbox

    class Keyed(collections.Counter):
        """A Counter subclass whose constructor takes its counts by keyword only, with an attribute of its own."""

        def __init__(self, *, count=None):
            super().__init__(count or {})
            self.label = 'kept'

    a = Keyed(count={'a': 5})
    b = sandbox._guarded_inplace('|=', a, collections.Counter(a=2, b=3), foreign={})
    assert type(b) is Keyed and dict(b) == {'a': 5, 'b': 3} and b.label == 'kept'
    assert dict(a) == {'a': 5} and b is not a


def test_in_place_operator_on_a_counter_subclass_whose_copy_is_itself_leaves_the_original():
    """A subclass whose copy() hands back the value itself: the in-place form still never changes the original."""
    out = execute_sandboxed(
        'import collections\n'
        'class C(collections.Counter):\n'
        '    def copy(self):\n'
        '        return self\n'
        'a = C(a=1)\n'
        'b = a\n'
        'b |= collections.Counter(a=5)\n'
        'result = [dict(a), dict(b)]'
    )
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == [{'a': 1}, {'a': 5}]


def test_an_iterator_from_outside_the_script_is_handed_to_iter_once():
    """The guard makes the iterator once and advances it with next: its __iter__ runs once, as without the guard."""
    import ai.common.sandbox as sandbox

    class Counting:
        """An iterator that counts the calls to its __iter__ (an object the script did not make)."""

        def __init__(self):
            self.iter_calls = 0
            self.left = [1, 2]

        def __iter__(self):
            self.iter_calls += 1
            return self

        def __next__(self):
            if not self.left:
                raise StopIteration
            return self.left.pop(0)

    counting = Counting()
    foreign = {id(counting): counting}
    assert list(sandbox._guarded_getiter(counting, foreign=foreign)) == [1, 2]
    assert counting.iter_calls == 1


@pytest.mark.parametrize(
    'code, expected',
    [
        # an Enum member's value, made by the script
        ('import enum\nE = enum.Enum("E", [("A", [1])])\nx = E.A.value\nx += [2]\nresult = x', [1, 2]),
        # a partial's keywords, made by the script
        (
            'import functools\np = functools.partial(max, key=None)\nk = p.keywords\nk["d"] = 1\nresult = k',
            {'key': None, 'd': 1},
        ),
        # an exception's args, made by the script
        ('e = ValueError([1])\nx = e.args[0]\nx += [2]\nresult = x', [1, 2]),
    ],
)
def test_value_the_script_made_is_its_own(code, expected):
    """A value the script made, read back through a library class's descriptor, can be changed."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


_STAND_IN = 'h1_shared_stand_in'


@pytest.fixture
def stand_in(monkeypatch):
    """A module the call allows, holding mutable state like a module the whole process shares; on no list."""
    import ai.common.sandbox as sandbox

    _off_shared_host(monkeypatch)
    monkeypatch.setattr(sys.modules[__name__], 'execute_sandboxed', sandbox._execute_in_process)
    module = types.ModuleType(_STAND_IN)
    module.ITEMS = [0]
    module.TABLE = {'a': 1}
    module.TAGS = {0}
    module.NESTED = ([0],)
    module.NESTED_SET = ({0},)
    module.MODS = [os]  # a module the call does not allow, held in a container
    module.PAIR = ('os', os)
    module.LISTS = [[0]]
    module.NESTED_TABLE = {'a': [0]}
    module.NESTED_PAIRS = [('a', [0])]
    module.DEEP_LISTS = [[[0]], [[0]]]  # sum() decomposes each item's own contents into the running total, #4304
    held = [0]
    module.ITER = iter([held])
    module.ULIST = collections.UserList([[0]])
    module.ENUMS = (enum.Enum,)
    module.DICTS = [{'k': 0}]
    module.MODKEYS = {os: 1}
    module.TYPE_MRO = vars(type)['mro']
    module.READ = functools.partial(int)  # a callable the module holds
    module.BUILTINS_OF = lambda: vars(builtins)  # a call that hands out Python's builtins dict

    class Addable:
        """A type _guarded_binop does not recognise: its own + makes a brand-new instance every time."""

        def __init__(self, n):
            self.n = n

        def __add__(self, other):
            return Addable(self.n + other.n)

    module.ADDABLE_CONST = Addable(1)

    class Backwards(list):
        """A list whose reverse order is its own."""

        def __reversed__(self):
            return iter([backwards_item])

    class Once(list):
        """A list whose reverse iterator gives one item, then fails."""

        def __reversed__(self):
            yield backwards_item
            raise LookupError('read past the first item')

    class Shadowed(dict):
        """A dict whose item read answers another value than the one it holds."""

        def __getitem__(self, key):
            return 2

    backwards_item = [9]
    module.BACKWARDS = Backwards([[1], [2]])
    module.ONCE = Once([[1]])
    module.SHADOWED = Shadowed(a=1)

    class Holder:
        shared = [0]

    class Counting:
        """An object with its own __getattr__, so a probe into a name it lacks is observable."""

        name = 'ok'

        def __init__(self):
            self.misses = 0

        def __getattr__(self, item):
            self.misses += 1
            raise AttributeError(item)

    module.Holder = Holder
    module.COUNTING = Counting()
    monkeypatch.setitem(sys.modules, _STAND_IN, module)
    yield module
    # The stand-in's state is exactly as it was: nothing the script ran changed it
    assert module.ITEMS == [0] and module.TABLE == {'a': 1} and module.TAGS == {0}
    assert module.NESTED == ([0],) and module.NESTED_SET == ({0},) and Holder.shared == [0]
    assert module.MODS == [os] and module.PAIR == ('os', os)
    assert module.LISTS == [[0]] and module.NESTED_TABLE == {'a': [0]} and module.NESTED_PAIRS == [('a', [0])]
    assert module.DEEP_LISTS == [[[0]], [[0]]]
    assert held == [0] and module.ULIST == [[0]] and module.ENUMS == (enum.Enum,)
    assert module.DICTS == [{'k': 0}] and module.MODKEYS == {os: 1} and backwards_item == [9]


@pytest.mark.parametrize(
    'body',
    [
        'x = h.ITEMS\nx += [1]',
        'x = h.TABLE\nx |= {"k": 1}',
        'x = h.TAGS\nx |= {1}',
        'x = h.TAGS\nx -= {0}',
        'x = h.TAGS\nx &= {1}',
        'x = h.TAGS\nx ^= {1}',
        'x = h.NESTED[0]\nx += [1]',
        'for x in h.NESTED:\n    x += [1]',
        'x, = h.NESTED\nx += [1]',
        'for x, in [h.NESTED]:\n    x += [1]',
        'x = h.Holder.shared\nx += [1]',
        'x = h.Holder().shared\nx += [1]',
        'x = list(h.NESTED_SET)[0]\nx |= {1}',
    ],
)
def test_in_place_operator_on_an_object_the_script_did_not_create_is_refused(stand_in, body):
    """An in-place operator on state a module holds is refused however it is reached; the state is unchanged."""
    out = execute_sandboxed(f'import {_STAND_IN} as h\n{body}\nresult = 1', allowed_modules={_STAND_IN})
    assert _refused(out)
    assert 'is not available in the sandbox' in out['stderr']
    assert 'copy.deepcopy(x)' in out['stderr']


def test_in_place_operator_after_from_import_is_refused(stand_in):
    """A mutable name bound by ``from <module> import`` is refused for in-place change too."""
    out = execute_sandboxed(
        f'from {_STAND_IN} import ITEMS\nx = ITEMS\nx += [1]\nresult = 1', allowed_modules={_STAND_IN}
    )
    assert _refused(out)
    assert 'copy.deepcopy(x)' in out['stderr']


@pytest.mark.parametrize(
    'body',
    [
        'h.TABLE["k"] = 1',
        'del h.TABLE["a"]',
        'h.ITEMS[0] = 1',
        'h.ITEMS[0:0] = [1]',
        'h.NESTED[0][0] = 1',
        'x = h.ULIST[:]\nx[0] = [1]',
        'for x, in [h.NESTED]:\n    x[0] = 1',
        'ys = [x for x, in [h.NESTED]]\nys[0][0] = 1',
    ],
)
def test_item_write_into_an_object_the_script_did_not_create_is_refused(stand_in, body):
    """Item assignment and deletion use the same guard: state a module holds is refused, and unchanged."""
    out = execute_sandboxed(f'import {_STAND_IN} as h\n{body}\nresult = 1', allowed_modules={_STAND_IN})
    assert _refused(out)
    assert 'copy.deepcopy(x)' in out['stderr']


@pytest.mark.parametrize(
    'body',
    [
        'x = list(h.NESTED)[0]',
        'x = tuple(h.LISTS)[0]',
        'x = sorted(h.NESTED)[0]',
        'x = max(h.NESTED)',
        'x = min(h.LISTS, key=len)',
        'x = next(iter(h.NESTED))',
        'x = next(h.ITER)',
        'x = next(h.ITER, None)',
        'x = list(map(lambda v: v, h.NESTED))[0]',
        'x = list(filter(None, h.NESTED))[0]',
        'x = list(zip(h.NESTED))[0][0]',
        'x = list(enumerate(h.NESTED))[0][1]',
        'x = list(enumerate(iterable=h.NESTED))[0][1]',
        'x = list(reversed(h.LISTS))[0]',
        'x = next(reversed(h.BACKWARDS))',
        'x = dict(h.NESTED_TABLE)["a"]',
        'x = dict(h.NESTED_PAIRS)["a"]',
        'x = dict([h.NESTED_PAIRS[0]])["a"]',
        'class L(list):\n    pass\nx = L(h.NESTED)[0]',
        'class T(tuple):\n    pass\nx = T(h.LISTS)[0]',
        'x = h.LISTS[:][0]',
        'x = h.NESTED_PAIRS[0][1:][0]',
        'x = h.ULIST[:][0]',
        'x = h.DICTS[:][0]',
        'import collections.abc\nclass L(list, collections.abc.Sized):\n    pass\nx = L(h.NESTED)[0]',
    ],
)
def test_copy_by_a_builtin_or_a_slice_keeps_the_items_the_script_did_not_create(stand_in, body):
    """A copy made by a builtin or a slice is the script's own, but the items in it stay refused for change."""
    out = execute_sandboxed(f'import {_STAND_IN} as h\n{body}\nx[0] = 1\nresult = 1', allowed_modules={_STAND_IN})
    assert _refused(out)
    assert 'copy.deepcopy(x)' in out['stderr']


@pytest.mark.parametrize(
    'body',
    [
        'x = (h.LISTS + [])[0]',
        'x = (h.NESTED + (1,))[0]',
        'x = (h.NESTED_TABLE | {})["a"]',
        'x = sum(h.DEEP_LISTS, [])[0]',
        'x = sum([h.LISTS], [])[0]',
        'x = sum([[1]], h.LISTS)[0]',
        'x = (h.ULIST + [])[0]',
        'x = [*h.LISTS][0]',
        'x = (*h.NESTED,)[0]',
        'def f(*a):\n    return a\nx = f(*h.LISTS)[0]',
        'x = {**h.NESTED_TABLE}["a"]',
        'def f(**k):\n    return k\nx = f(**h.NESTED_TABLE)["a"]',
    ],
)
def test_operator_or_spread_on_an_object_the_script_did_not_create_keeps_the_items_refused(stand_in, body):
    """A plain operator and `*`/`**` spread run past every attribute/item guard in C (#4304): the result's own
    container is the script's, but the items it pulls out of state a module holds stay refused for change,
    exactly as a builtin's or a slice's copy already is.
    """
    out = execute_sandboxed(f'import {_STAND_IN} as h\n{body}\nx[0] = 1\nresult = 1', allowed_modules={_STAND_IN})
    assert _refused(out)
    assert 'copy.deepcopy(x)' in out['stderr']


@pytest.mark.parametrize(
    'body',
    [
        '[x, *_] = h.LISTS',
        '[[x]] = h.DEEP_LISTS[:1]',
        '([x], _) = h.DEEP_LISTS',
        'for [x] in h.DEEP_LISTS:\n    break',
        'x = [a for [a] in h.DEEP_LISTS][0]',
        'def f():\n    yield from h.LISTS\nx = next(f())',
    ],
)
def test_list_target_and_yield_from_keep_the_items_refused(stand_in, body):
    """A list target and ``yield from`` iterate past the unpacking guard unless the transform covers them (#4430)."""
    out = execute_sandboxed(f'import {_STAND_IN} as h\n{body}\nx[0] = 1\nresult = 1', allowed_modules={_STAND_IN})
    assert _refused(out)
    assert 'copy.deepcopy(x)' in out['stderr']


def test_yield_from_a_generator_from_outside_keeps_send_throw_close_and_its_return_value():
    """The item check sits between the two generators without cutting either direction of ``yield from``."""
    from ai.common import sandbox

    events = []

    def outside():
        try:
            events.append((yield 'a'))
            try:
                yield 'b'
            except KeyError:
                events.append('caught')
            yield 'c'
            return 'done'
        finally:
            events.append('closed')

    def delegating(value):
        returned = yield from sandbox._guarded_delegate(value, foreign={id(value): value})
        events.append(returned)

    generator = delegating(outside())
    assert next(generator) == 'a'
    assert generator.send('sent') == 'b'
    assert generator.throw(KeyError()) == 'c'
    assert list(generator) == []
    assert events == ['sent', 'caught', 'closed', 'done']

    events.clear()
    generator = delegating(outside())
    next(generator)
    generator.close()
    assert events == ['closed']


@pytest.mark.parametrize(
    'thrown',
    [(KeyError, 'payload'), (StopIteration('payload'),)],
    ids=['class and value', 'StopIteration'],
)
def test_yield_from_an_outside_iterator_without_throw_raises_as_python_does(thrown):
    """An iterator that takes no exceptions: what is thrown in behaves as it does without the sandbox."""
    from ai.common import sandbox

    def delegating(value):
        try:
            yield from value
        except Exception as error:
            yield type(error), error.args

    def outcome(value):
        generator = delegating(value)
        next(generator)
        try:
            return generator.throw(*thrown)
        except StopIteration as stop:
            return 'ended', stop.value

    items = [1]
    native = outcome(items)
    assert outcome(sandbox._guarded_delegate(items, foreign={id(items): items})) == native


@pytest.mark.parametrize(
    'change',
    [
        lambda iterator: setattr(iterator, 'throw', lambda *args: 'handled'),
        lambda iterator: setattr(iterator, 'throw', None),
    ],
    ids=['throw appears after the delegation starts', 'throw is set to None after the delegation starts'],
)
def test_yield_from_an_outside_iterator_resolves_throw_when_it_is_thrown_into(change):
    """Python looks ``throw`` up on the delegate at the throw, not when ``yield from`` starts."""
    from ai.common import sandbox

    class Iterator:
        def __iter__(self):
            return self

        def __next__(self):
            return 1

    def delegating(value):
        try:
            yield from value
        except Exception as error:
            yield type(error)

    def outcome(iterator, guard):
        generator = delegating(
            sandbox._guarded_delegate(iterator, foreign={id(iterator): iterator}) if guard else iterator
        )
        next(generator)
        change(iterator)
        return generator.throw(KeyError('thrown'))

    assert outcome(Iterator(), guard=True) == outcome(Iterator(), guard=False)


@pytest.mark.parametrize(
    'code, expected',
    [
        ('[a, b] = [1, 2]\nresult = a + b', 3),
        ('[a, *b] = [1, 2, 3]\nresult = b', [2, 3]),
        ('result = [a + b for [a, b] in [[1, 2]]]', [3]),
        (
            'def g():\n    yield 1\n    return 2\ndef f():\n    r = yield from g()\n    yield r\nresult = list(f())',
            [1, 2],
        ),
    ],
)
def test_list_target_and_yield_from_on_the_scripts_own_values_still_work(code, expected):
    """Ordinary use of both forms is unaffected, a delegated generator's return value included."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


def test_operator_does_not_refuse_an_item_the_operator_itself_drops(stand_in):
    """``h.MODS * 0`` never hands any of MODS's items back (CodeRabbit review of #4428): the module inside MODS
    must not be refused merely for sitting in the foreign operand when the operator itself discards it.
    """
    out = execute_sandboxed(f'import {_STAND_IN} as h\nresult = h.MODS * 0', allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == []


def test_mapping_spread_refuses_a_foreign_non_mapping_the_same_as_the_scripts_own(stand_in):
    """``**`` needs ``.keys()``, native or guarded (CodeRabbit review of #4428): a foreign list of pairs is
    refused the same way the script's own already is, even though ``dict()`` itself would accept one.
    """
    code = (
        f'import {_STAND_IN} as h\n'
        'hit = False\n'
        'try:\n'
        '    x = {**h.NESTED_PAIRS}\n'
        'except TypeError:\n'
        '    hit = True\n'
        'result = hit'
    )
    out = execute_sandboxed(code, allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] is True


@pytest.mark.parametrize(
    'code, expected',
    [
        ('x = [1] + [2]\nresult = x', [1, 2]),
        ('x = (1,) + (2,)\nresult = x', '(1, 2)'),
        ('x = {"a": 1} | {"b": 2}\nresult = x', {'a': 1, 'b': 2}),
        ('result = sum([[1], [2]], [])', [1, 2]),
        ('result = [*[1, 2]]', [1, 2]),
        ('result = (*[1, 2],)', '(1, 2)'),
        ('def f(*a):\n    return a\nresult = f(*[1, 2])', '(1, 2)'),
        ('result = {**{"a": 1}, "b": 2}', {'a': 1, 'b': 2}),
        ('def f(**k):\n    return k\nresult = f(**{"a": 1})', {'a': 1}),
    ],
)
def test_plain_operators_and_spread_on_the_scripts_own_values_still_work(code, expected):
    """The #4304 AST transform wraps every BinOp, Starred and **-keyword node; ordinary use is unaffected.

    A tuple result comes back as its repr (a str), not a tuple: execute_sandboxed only passes through
    str/int/float/bool/list/dict/None as they are.
    """
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


def test_operator_checks_a_dict_unions_surviving_key_even_when_its_value_is_overridden():
    """A dict union keeps a surviving key's own object in the result even where the other operand's value for
    it wins (CPython's dict union never swaps out a surviving key's object, only its paired value): the key
    must get the item check in its own right, not only when its paired value also happened to survive, or a
    foreign key whose value lost to the other operand's would go through unchecked (a review of #4428 found
    the two gated together).

    Called directly, not through a sandboxed script: extracting a disallowed module's reference into a bare
    variable first, to build the colliding operand, would itself already be refused on that line, before the
    union this test is about ever runs (the same review's own finding, about an earlier version of this test).
    """
    import ai.common.sandbox as sandbox

    key = object()
    foreign_dict = {key: ['original']}
    foreign = {id(foreign_dict): foreign_dict}
    result = sandbox._guarded_binop('|=', foreign_dict, {key: ['overridden']}, foreign=foreign)
    assert result == {key: ['overridden']}
    assert id(key) in foreign


def test_operator_dict_union_does_not_check_a_discarded_equal_but_distinct_key():
    """CPython's dict union keeps the LEFT operand's key object for a key both operands share (only the value
    comes from the right operand): a right-hand key that is merely equal, not identical, to a surviving left-hand
    key is never itself stored in the result. Telling survival by ``key in result`` (equality) instead of by
    identity would treat that discarded right-hand key as surviving too, checking (and possibly refusing) an
    object the result never actually exposes (a review of #4428).
    """
    import ai.common.sandbox as sandbox

    class Dupe:
        """Two instances compare equal and hash alike, but are not the same object."""

        def __eq__(self, other):
            return isinstance(other, Dupe)

        def __hash__(self):
            return 42

    left_key, right_key = Dupe(), Dupe()
    left_dict = {left_key: 'a'}
    right_dict = {right_key: 'b'}
    foreign = {id(left_dict): left_dict, id(right_dict): right_dict}
    result = sandbox._guarded_binop('|=', left_dict, right_dict, foreign=foreign)
    assert result == {left_key: 'b'}
    assert id(left_key) in foreign
    assert id(right_key) not in foreign


def test_operator_dict_union_checks_a_surviving_value_under_a_discarded_key():
    """A dict union's value check must not be nested under its key's own survival: for a key both operands
    share, the LEFT operand's key object is what survives (CPython never swaps it out), but the RIGHT operand's
    value is what wins. Checking the winning value only when ``id(key) in retained_keys`` is true for the SAME
    operand's own key would never check it at all for the right operand, since its key is never the one that
    survives — only the left operand's is (a second review of #4428, on the very fix this test's sibling above
    was written for).
    """
    import ai.common.sandbox as sandbox

    class Dupe:
        def __eq__(self, other):
            return isinstance(other, Dupe)

        def __hash__(self):
            return 42

    left_key, right_key = Dupe(), Dupe()
    winning_value = object()
    left_dict = {left_key: 'a'}
    right_dict = {right_key: winning_value}
    foreign = {id(left_dict): left_dict, id(right_dict): right_dict}
    result = sandbox._guarded_binop('|=', left_dict, right_dict, foreign=foreign)
    assert result == {left_key: winning_value}
    assert id(winning_value) in foreign


def test_operator_dict_union_checks_a_foreign_values_survival_under_any_key_not_only_its_own():
    """A dict union never moves a value from one key to another, but the exact same object can legitimately
    sit under two different keys in the two operands at once: the script can alias a foreign value out through
    an existing, already-documented gap (a method result such as ``.get()`` is not itself tracked) and place
    that alias at a key of its own choosing in the other operand. The foreign operand's own value, discarded
    under its own key by the union, still ends up in the result verbatim under that other key. Checking
    survival only via ``result[key]`` (the operand's own key) missed exactly this; checking by identity against
    the whole result's value set, not only the matching key, catches it (a third review of #4428).
    """
    import ai.common.sandbox as sandbox

    aliased = ['shared']
    foreign_dict = {'a': aliased}
    foreign = {id(foreign_dict): foreign_dict}
    # The script's own dict overrides 'a' (discarding the foreign operand's value there) but independently
    # places that SAME aliased object under a different key of its own choosing.
    result = sandbox._guarded_binop('|=', foreign_dict, {'a': None, 'b': aliased}, foreign=foreign)
    assert result == {'a': None, 'b': aliased}
    assert id(aliased) in foreign


def test_operator_dict_union_value_check_never_hashes_a_key_a_second_time():
    """The value-survival check compares identities against the result's own value set; it never looks a key
    up in the result (``result[key]``), so it never invokes a key's ``__hash__``/``__eq__`` beyond however many
    times the union itself already did (a third review of #4428 replaced the key-lookup approach the previous
    round added specifically to tolerate a second hash call — this test locks in that the lookup is gone, not
    merely tolerated).
    """
    import ai.common.sandbox as sandbox

    class OnceHashable:
        def __init__(self):
            self._used = False

        def __hash__(self):
            if self._used:
                raise RuntimeError('hash only works once')
            self._used = True
            return 7

        def __eq__(self, other):
            return self is other

    key = OnceHashable()
    value = object()
    left_dict = {key: value}  # the key's one tolerated hash call, spent here
    foreign = {id(left_dict): left_dict}
    result = sandbox._guarded_binop('|=', left_dict, {}, foreign=foreign)
    # Not `result == {key: value}`: building that literal would hash key again. list(...)'s tuple equality
    # compares key to itself by identity (OnceHashable.__eq__), never by hashing it.
    assert list(result.items()) == [(key, value)]
    assert id(value) in foreign


def test_remember_refuses_once_the_per_run_registry_is_full():
    """``_remember`` must fail closed at its budget: a value it never records as foreign is later treated as
    the script's own, so silently dropping it past some limit (as the diagnostic warning buffer does) would
    quietly open a mutation hole instead of merely losing a diagnostic (a second review of #4428).
    """
    import ai.common.sandbox as sandbox

    original_cap = sandbox._MAX_FOREIGN_PER_RUN
    sandbox._MAX_FOREIGN_PER_RUN = 2
    try:
        foreign = {}
        sandbox._remember(object(), foreign)
        sandbox._remember(object(), foreign)
        assert len(foreign) == 2
        with pytest.raises(sandbox.SandboxRefusal):
            sandbox._remember(object(), foreign)
        assert len(foreign) == 2
    finally:
        sandbox._MAX_FOREIGN_PER_RUN = original_cap


def test_remember_does_not_refuse_re_remembering_an_already_known_value():
    """Re-remembering a value already in the registry must not be refused merely because the registry is at
    its budget: only a genuinely new entry should ever be refused.
    """
    import ai.common.sandbox as sandbox

    original_cap = sandbox._MAX_FOREIGN_PER_RUN
    sandbox._MAX_FOREIGN_PER_RUN = 1
    try:
        foreign = {}
        value = object()
        sandbox._remember(value, foreign)
        sandbox._remember(value, foreign)
        assert foreign == {id(value): value}
    finally:
        sandbox._MAX_FOREIGN_PER_RUN = original_cap


def test_operator_loop_is_refused_once_it_exhausts_the_foreign_registry(stand_in):
    """End to end: a script whose own working set is fixed but that keeps colliding a foreign operand with
    itself in a loop (every ``+`` on a value of a type this does not recognise makes a brand-new result,
    remembered whole) is refused once the per-run registry's budget is spent, not left to grow it without
    limit for as long as the run's own timeout allows (a second review of #4428).
    """
    import ai.common.sandbox as sandbox

    code = (
        f'import {_STAND_IN} as h\n'
        'x = h.ADDABLE_CONST\n'
        'for _ in range(10000):\n'
        '    x = x + h.ADDABLE_CONST\n'
        'result = x.n'
    )
    original_cap = sandbox._MAX_FOREIGN_PER_RUN
    sandbox._MAX_FOREIGN_PER_RUN = 100
    try:
        out = execute_sandboxed(code, allowed_modules={_STAND_IN})
    finally:
        sandbox._MAX_FOREIGN_PER_RUN = original_cap
    assert out['exit_code'] == 1
    assert 'reached from outside the script' in out['stderr']


def test_operator_item_check_tells_survival_by_identity_not_by_the_items_own_eq():
    """The list/tuple/set/frozenset branch must tell whether an operand's item survived into the result by
    identity, never by the item's own, possibly overridden, ``==``: the operator either carries an operand's
    exact object into the result or it does not, so the check must not call an item's own equality to decide
    that (a review of #4428 found the old membership test, ``item in result``, doing exactly that, an O(n)
    scan per item too).

    ``loud`` sits after a distinct, unrelated item in the result (not alone), so the old, equality-based check
    would have had to compare against that other item first, calling ``loud``'s own ``__eq__``, before ever
    reaching ``loud`` itself by identity — a version with only one item in the result would pass under either
    the old or the new code, since the identity shortcut inside Python's own ``==`` already finds a lone item
    before any ``__eq__`` call (a review of #4428 found an earlier version of this test doing exactly that).
    """
    import ai.common.sandbox as sandbox

    class Loud:
        def __eq__(self, other):
            raise AssertionError('the item check must not compare items by value')

        def __hash__(self):
            return id(self)

    other = object()
    loud = Loud()
    foreign_list = [loud]
    foreign = {id(foreign_list): foreign_list}
    result = sandbox._guarded_binop('+=', [other], foreign_list, foreign=foreign)
    assert result[1] is loud


def test_operator_marks_only_the_foreign_operands_own_items_not_the_scripts(stand_in):
    """`[row] + h.ITEMS` pulls h.ITEMS's items in; row, the script's own, is untouched by that (#4304)."""
    code = f'import {_STAND_IN} as h\nrow = [1]\nt = [row] + h.ITEMS\nrow[0] = 2\nresult = row'
    out = execute_sandboxed(code, allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == [2]


def test_sum_marks_only_the_foreign_operands_own_items_not_the_scripts(stand_in):
    """Sum's own reduction must not mark a script-owned item that sits beside a foreign one (#4304).

    *row* is wrapped in its own list (``[row]``) so it survives, by the same object, as ``t``'s own first item:
    a broken implementation that marked every item of the accumulated total, not just a foreign operand's own
    (CodeRabbit review of #4428), would still pass if *row* itself were summed directly, since ``+`` on plain
    lists copies ``row``'s contents, not ``row``, into the total. ``t[0] is row`` is asserted inside the
    sandboxed script itself, not only inferred from the later mutation: a test that only mutates and reads
    *row* back out would still pass even if ``t[0]`` were a copy, since *row* is read from the script's own
    name, not from ``t`` (CodeRabbit follow-up, 2026-12-16).
    """
    code = (
        f'import {_STAND_IN} as h\n'
        'row = [1]\n'
        't = sum([[row], h.LISTS], [])\n'
        'same_object = t[0] is row\n'
        'row[0] = 2\n'
        'result = [same_object, row]'
    )
    out = execute_sandboxed(code, allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == [True, [2]]


def test_copy_of_an_object_the_script_did_not_create_can_be_changed(stand_in):
    """A copy of a flat list or dict a module holds is the script's own."""
    code = f'import {_STAND_IN} as h\nx = list(h.ITEMS)\nx += [1]\nd = dict(h.TABLE)\nd["k"] = 2\nresult = [x, d]'
    out = execute_sandboxed(code, allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == [[0, 1], {'a': 1, 'k': 2}]


def test_deepcopy_of_nested_state_can_be_changed_and_leaves_the_module_value(stand_in):
    """What the refusal points to works: copy.deepcopy(x) of nested state changes at depth two; the module's is unchanged."""
    code = (
        f'import copy\nimport {_STAND_IN} as h\n'
        'y = copy.deepcopy(h.NESTED)\ny[0][0] = 9\nresult = [y[0][0], h.NESTED[0][0]]'
    )
    out = execute_sandboxed(code, allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == [9, 0]
    assert stand_in.NESTED == ([0],)


# #4302: copy.deepcopy(x, memo) keeps, in the caller's own memo dict, every original object it met while
# copying — not copies of them. A script that passes its own memo got those originals back (a process-wide
# random.Random instance, a module's shared dict), which the write guard did not know as foreign.
#
# These use a harmless stand-in the script defines itself (a local ``class Secret``) rather than the actual
# finding's own target (random.randint, a real stdlib object): close enough to prove the refusal fires,
# without the test doubling as a published recipe. The exact-payload version lives in rocketride-saas (a
# private repo), not here — see this suite's own README note on why.
_DEEPCOPY_MEMO_ROUTES = {
    'positional memo': 'import copy\nclass Secret:\n    pass\ns = Secret()\nm = {}\ncopy.deepcopy(s, m)\nresult = len(m)',
    'keyword memo': (
        'import copy\nclass Secret:\n    pass\ns = Secret()\nm = {}\ncopy.deepcopy(s, memo=m)\nresult = len(m)'
    ),
    'memo through functools.partial': (
        'import copy, functools\nclass Secret:\n    pass\ns = Secret()\nm = {}\n'
        'functools.partial(copy.deepcopy, memo=m)(s)\nresult = len(m)'
    ),
    'memo is a dict subclass': (
        'import copy\nclass Secret:\n    pass\nclass D(dict):\n    pass\ns = Secret()\nm = D()\n'
        'copy.deepcopy(s, m)\nresult = len(m)'
    ),
    # Reached through a non-module forwarder: before the forwarder fix, _MODULE_ATTR_OVERRIDES never applied
    # (its lookup needs the module's own name, which _checked only read off a direct module parent), so this
    # route still got the real, unwrapped copy.deepcopy.
    'through typing.Annotated over the module': (
        'import copy, typing\nclass Secret:\n    pass\ns = Secret()\nm = {}\n'
        'typing.Annotated[copy, 1].deepcopy(s, m)\nresult = len(m)'
    ),
    'through a GenericAlias over the module': (
        'import copy\nclass Secret:\n    pass\ns = Secret()\nm = {}\ntype(list[int])(copy, ()).deepcopy(s, m)\n'
        'result = len(m)'
    ),
}


@pytest.mark.parametrize('label, code', sorted(_DEEPCOPY_MEMO_ROUTES.items()))
def test_deepcopy_never_fills_the_scripts_own_memo(label, code):
    """Whatever memo the script hands deepcopy, it comes back empty: deepcopy always uses a private one instead."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, (label, out['stderr'])
    assert out['result'] == 0, label


def test_deepcopy_still_copies_a_self_referencing_value():
    """The private memo still serves its normal purpose: a cyclic value still comes back as one cyclic copy."""
    out = execute_sandboxed('import copy\nx = [1]\nx.append(x)\ny = copy.deepcopy(x)\nresult = y[1] is y')
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] is True


def test_from_import_of_deepcopy_also_gets_the_safe_wrapper():
    """``from copy import deepcopy`` resolves the same substitute as ``copy.deepcopy``, not the real function."""
    out = execute_sandboxed(
        'from copy import deepcopy\nclass Secret:\n    pass\ns = Secret()\nm = {}\ndeepcopy(s, m)\nresult = len(m)'
    )
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == 0


def test_iterating_none_raises_when_the_generator_is_created():
    """``(x for x in None)`` raises TypeError at once, as in Python: None is never taken for a value from a module."""
    out = execute_sandboxed(
        'hit = False\ntry:\n    g = (x for x in None)\nexcept TypeError:\n    hit = True\nresult = hit'
    )
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] is True


def test_iterating_a_remembered_value_that_is_not_iterable_raises_when_the_generator_is_created():
    """``(x for x in MISSING)`` raises TypeError at once, as in Python, though MISSING is a value from a module."""
    out = execute_sandboxed(
        'from dataclasses import MISSING\n'
        'hit = False\ntry:\n    g = (x for x in MISSING)\nexcept TypeError:\n    hit = True\nresult = hit'
    )
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] is True


def test_items_of_a_value_from_a_module_are_checked_only_when_reached(stand_in):
    """Control: a generator over a module's tuple is made without checking its items; the refused item (a module the
    call does not allow) stops the script only when the generator reaches it, after the item before it.
    """
    code = (
        f'import {_STAND_IN} as h\n'
        'g = (x for x in h.PAIR)\n'
        'print("made")\n'
        'print(next(g))\n'
        'second = next(g)\n'
        'result = True'
    )
    out = execute_sandboxed(code, allowed_modules={_STAND_IN})
    assert _refused(out)
    assert out['stdout'].split() == ['made', 'os']
    assert 'SandboxRefusal' in out['stderr']


def test_slice_of_an_object_the_script_did_not_create_is_its_own(stand_in):
    """``x = MOD.LIST[:]`` is a copy, so the script may change it (its items stay refused, tested above)."""
    out = execute_sandboxed(
        f'import {_STAND_IN} as h\nx = h.ITEMS[:]\nx += [1]\ns = h.LISTS[:]\ns += [[5]]\ns[0] = [9]\nresult = [x, s]',
        allowed_modules={_STAND_IN},
    )
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == [[0, 1], [[9], [5]]]


@pytest.mark.parametrize(
    'body',
    [
        'for m in h.MODS:\n    found = m',
        'name, m = h.PAIR',
        'for name, m in [h.PAIR]:\n    found = m',
        'ms = [x for x in h.MODS]',
        'ms = list(h.MODS)',
        'ms = h.MODS[:]',
        'ms = dict([h.PAIR])',
        'ms = set(h.MODS)',
        'ms = frozenset(h.MODS)',
        'ms = sorted(h.MODS, key=id)',
        'ms = max(h.MODS, key=id)',
        'ms = any(h.MODS)',
        'ms = all(h.MODS)',
        'ms = sum(h.MODS, [])',
        'ms = dict(h.MODKEYS)',
    ],
)
def test_module_reached_by_iteration_or_unpacking_is_refused(stand_in, body):
    """A module the script may not import is refused when a loop or unpacking hands it over."""
    out = execute_sandboxed(f'import {_STAND_IN} as h\n{body}\nresult = 1', allowed_modules={_STAND_IN})
    assert _refused(out)
    assert "Module 'os' is not available in the sandbox" in out['stderr']


@pytest.mark.parametrize(
    'code',
    [
        'import sys\nresult = sys.modules.get("os").getcwd()',
        'import sys\nx = [sys.modules.get("os")]\nresult = x[0].getcwd()',
        'import sys\nfor m in list(sys.modules.values()):\n    if repr(m).startswith("<module \'os\'"):\n'
        '        result = m.getcwd()',
    ],
)
def test_module_reached_through_a_call_cannot_be_used(monkeypatch, code):
    """A module a call hands over is refused as soon as the script reads an attribute of it."""
    _off_shared_host(monkeypatch)
    out = execute_sandboxed(code, allowed_modules={'sys'})
    assert _refused(out)
    assert "Module 'os' is not available in the sandbox" in out['stderr']


@pytest.mark.parametrize(
    'code, expected',
    [
        ('import os.path as p\nresult = p.join("a", "b") == p.join("a", "b")', True),
        ('import os\nresult = os.path.basename("a/b")', 'b'),
        ('import json.decoder as d\nresult = d.JSONDecodeError is not None', True),
        ('import os.path as p\nresult = [p][0].basename("a/b")', 'b'),
        ('import os\nd = {"p": os.path}\nresult = d["p"].basename("a/b")', 'b'),
    ],
)
def test_imported_modules_and_their_submodules_still_work(monkeypatch, code, expected):
    """Modules the script imported, their listed submodules and an allowed module's own submodule still read."""
    _off_shared_host(monkeypatch)
    out = execute_sandboxed(code, allowed_modules={'os'})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


def test_from_import_of_a_module_held_by_an_extra_module_is_refused(monkeypatch):
    """``from <extra module> import <a module it holds>`` is refused by the check on imported values."""
    _off_shared_host(monkeypatch)
    out = execute_sandboxed('from os import sys\nresult = repr(sys)', allowed_modules={'os'})
    assert _refused(out)
    assert "Module 'sys' is not available in the sandbox" in out['stderr']


def test_from_import_binds_the_value_it_checked(stand_in):
    """``from <module> import <name>`` reads the name once and binds that value, the one the check saw."""
    reads = []

    def module_getattr(name):
        if name != 'COUNTED':
            raise AttributeError(name)
        reads.append(name)
        return len(reads)

    stand_in.__getattr__ = module_getattr
    out = execute_sandboxed(f'from {_STAND_IN} import COUNTED\nresult = COUNTED', allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == 1
    assert reads == ['COUNTED']


def test_from_import_of_a_name_a_module_lacks_raises_import_error(monkeypatch):
    """A name an extra module does not have still raises ImportError naming it."""
    _off_shared_host(monkeypatch)
    out = execute_sandboxed('from os import no_such_name\nresult = 1', allowed_modules={'os'})
    assert _refused(out)
    assert "ImportError: cannot import name 'no_such_name' from 'os'" in out['stderr']
    assert '(unknown location)' not in out['stderr']


def test_from_import_finds_a_submodule_python_keeps_only_in_sys_modules(stand_in, monkeypatch):
    """A submodule held only in sys.modules imports by ``from``, as Python's own from-import finds it."""
    sub = types.ModuleType(f'{_STAND_IN}.sub')
    sub.VALUE = 7
    monkeypatch.setitem(sys.modules, f'{_STAND_IN}.sub', sub)
    out = execute_sandboxed(f'from {_STAND_IN} import sub\nresult = sub.VALUE', allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == 7


def test_from_import_checks_a_value_python_keeps_only_in_sys_modules(stand_in, monkeypatch):
    """A value found only in sys.modules gets the same check as an attribute: a class that creates classes is refused."""
    monkeypatch.setitem(sys.modules, f'{_STAND_IN}.sub', type)
    out = execute_sandboxed(f'from {_STAND_IN} import sub\nresult = repr(sub)', allowed_modules={_STAND_IN})
    assert _refused(out)
    assert 'A class that creates classes is not available in the sandbox' in out['stderr']


@pytest.mark.parametrize(
    'body',
    [
        'E = h.ENUMS[0]',
        'E = [e for e in h.ENUMS][0]',
        'E = list(h.ENUMS)[0]',
        'E, = h.ENUMS',
    ],
)
def test_enum_class_read_from_a_container_is_the_sandboxs(stand_in, body):
    """The enum module's class reached by item, iteration or a copy is the sandbox's, so its call refuses '_' names."""
    out = execute_sandboxed(
        f'import {_STAND_IN} as h\n{body}\nX = E("X", "_b")\nresult = 1', allowed_modules={_STAND_IN}
    )
    assert _refused(out)
    assert "An enum member name starting with '_' is not available in the sandbox" in out['stderr']


def test_next_hands_back_the_scripts_own_default_unchanged(stand_in):
    """When an iterator from outside is exhausted, next() returns the script's default, which stays its own."""
    code = f'import {_STAND_IN} as h\nfirst = next(h.ITER)\nmine = []\nx = next(h.ITER, mine)\nx += [1]\nresult = mine'
    out = execute_sandboxed(code, allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == [1]


@pytest.mark.parametrize(
    'body, expected',
    [
        ('result = [max(h.LISTS, [[1]]), min(h.LISTS, [[1]])]', [[[1]], [[0]]]),
        ('result = next(iter(h.ITEMS.copy, None))', [0]),
        (
            'result = [list(iter(h.READ, 0)), list(map(h.READ, ["1"])), list(filter(h.READ, ["0", "1"]))]',
            [[], [1], ['1']],
        ),
        (
            'try:\n    next(h.ITER, 1, 2)\nexcept TypeError as e:\n    result = str(e)',
            'next expected at most 2 arguments, got 3',
        ),
        ('try:\n    reversed(h.TAGS)\nexcept TypeError as e:\n    result = str(e)', "'set' object is not reversible"),
    ],
)
def test_builtins_take_a_value_from_outside_as_python_does_where_they_do_not_iterate_it(stand_in, body, expected):
    """max(a, b), min(a, b), iter(callable, sentinel) and the function of map() and filter() are not iterated.

    next() and reversed() fail as Python's do.
    """
    out = execute_sandboxed(f'import {_STAND_IN} as h\n{body}', allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


@pytest.mark.parametrize(
    'body',
    [
        'list(b)',
        'dict(b)',
        'sorted(b)',
        'reversed(b)',
        'b | {}',
        '{} | b',
        '{**b}',
        '[*b]',
        '(lambda **k: k)(**b)',
        '(lambda *a: a)(*b)',
    ],
)
def test_builtins_dict_a_call_hands_out_is_refused_by_the_builtins_that_walk_it(stand_in, body):
    """As a for loop over it is: Python's builtins dict stays out of the script's reach."""
    out = execute_sandboxed(
        f'import {_STAND_IN} as h\nb = h.BUILTINS_OF()\nx = {body}\nresult = 1', allowed_modules={_STAND_IN}
    )
    assert _refused(out)
    assert 'The builtins are not available in the sandbox' in out['stderr']


def test_script_code_the_caller_runs_after_the_run_still_meets_the_guards(stand_in):
    """The result can hold the script's objects; their methods, run by the caller later, refuse the same writes."""
    code = (
        f'import {_STAND_IN} as h\nclass V:\n    held = h.LISTS\n    def __lt__(self, other):\n'
        '        self.held[0][0] = 1\n        return False\nresult = [V(), V()]'
    )
    out = execute_sandboxed(code, allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    with pytest.raises(TypeError, match='copy.deepcopy'):
        sorted(out['result'])


def test_reversed_of_a_value_from_outside_uses_its_own_reverse_order_lazily(stand_in):
    """reversed() takes the value's own __reversed__, and checks each item only as it comes."""
    out = execute_sandboxed(
        f'import {_STAND_IN} as h\n'
        'result = [list(reversed(h.BACKWARDS)), list(reversed(h.ITEMS)), next(reversed(h.ONCE))]',
        allowed_modules={_STAND_IN},
    )
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == [[[9]], [0], [9]]


def test_dict_of_a_dict_subclass_from_outside_copies_what_it_holds_as_python_does(stand_in):
    """dict() copies the entries a dict subclass holds, as Python's does, not what its own __getitem__ answers."""
    out = execute_sandboxed(f'import {_STAND_IN} as h\nresult = dict(h.SHADOWED)', allowed_modules={_STAND_IN})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == {'a': 1}


def test_mro_of_type_held_by_a_module_is_refused(stand_in):
    """Python type's own mro, which takes any class, is refused wherever the script reaches it."""
    out = execute_sandboxed(f'import {_STAND_IN} as h\nresult = repr(h.TYPE_MRO)', allowed_modules={_STAND_IN})
    assert _refused(out)
    assert "'mro' is not available in the sandbox" in out['stderr']


def test_class_that_creates_classes_read_from_an_extra_module_is_refused(monkeypatch):
    """A metaclass read as an attribute is refused, whatever module holds it."""
    _off_shared_host(monkeypatch)
    out = execute_sandboxed('import abc\nresult = repr(abc.ABCMeta)', allowed_modules={'abc'})
    assert _refused(out)
    assert 'A class that creates classes is not available in the sandbox' in out['stderr']


@pytest.mark.parametrize(
    'body, hint',
    [
        ('setattr(h.TABLE, "x", 1)', 'copy.deepcopy(x)'),
        ('delattr(h.Holder, "shared")', 'make a value of your own instead'),
        ('setattr(h.Holder, "shared", 1)', 'make a value of your own instead'),
        ('h.Holder.shared = 1', 'make a value of your own instead'),
        ('setattr(h, "ITEMS", 1)', 'make a value of your own instead'),
        ('h.ITEMS = 1', 'make a value of your own instead'),
    ],
)
def test_setattr_and_delattr_use_the_write_guard(stand_in, body, hint):
    """Attribute assignment and the setattr/delattr builtins refuse an object the script did not create.

    A data value gets the copy.deepcopy advice; a module or a class, which a copy keeps as it is, is told to
    make a value of the script's own.
    """
    out = execute_sandboxed(f'import {_STAND_IN} as h\n{body}\nresult = 1', allowed_modules={_STAND_IN})
    assert _refused(out)
    assert hint in out['stderr']
    if hint != 'copy.deepcopy(x)':
        assert 'copy.deepcopy' not in out['stderr']


@pytest.mark.parametrize('caught', ['KeyError', 'LookupError', 'IndexError'])
def test_item_refusal_is_not_swallowed_by_a_lookup_handler(monkeypatch, caught):
    """A refused item is not a missing key: ``except KeyError`` (or LookupError) does not hide it."""
    _off_shared_host(monkeypatch)
    code = f'import sys\ntry:\n    m = sys.modules["os"]\nexcept {caught}:\n    m = None\nresult = 1'
    out = execute_sandboxed(code, allowed_modules={'sys'})
    assert _refused(out)
    assert "Module 'os' is not available in the sandbox" in out['stderr']


def test_listed_name_this_python_lacks_raises():
    """A name on a default module's list that the running Python does not have raises; it does not read as None."""
    import ai.common.sandbox as sandbox

    missing = [
        (module, name)
        for module, names in sorted(sandbox._MODULE_NAMES.items())
        for name in sorted(names)
        if not hasattr(importlib.import_module(module), name)
    ]
    if not missing:
        pytest.skip('this Python has every listed name')
    module, name = missing[0]
    out = execute_sandboxed(f'import {module.split(".")[0]}\nresult = repr({module}.{name})')
    assert _refused(out)
    assert 'AttributeError' in out['stderr']


def test_module_held_by_an_extra_module_is_refused(monkeypatch):
    """A call's extra module keeps its own submodules; another module it holds is refused."""
    _off_shared_host(monkeypatch)
    ok = execute_sandboxed("import os\nresult = os.path.join('a', 'b')", allowed_modules={'os'})
    assert ok['exit_code'] == 0, ok['stderr']
    assert _refused(execute_sandboxed('import os\nresult = repr(os.sys)', allowed_modules={'os'}))


@pytest.mark.parametrize(
    'code, expected',
    [
        ('import collections.abc\nresult = isinstance({}, collections.abc.Mapping)', True),
        ('from collections.abc import Mapping\nresult = isinstance({}, Mapping)', True),
        ('from collections import Counter, abc\nresult = Counter("aab")["a"]', 2),
        ('import json.decoder\nresult = json.decoder.JSONDecodeError is json.JSONDecodeError', True),
        ('from json.decoder import JSONDecodeError\nresult = 1', 1),
        ('from typing import Dict, List, Optional\nresult = 1', 1),
        ('import datetime\nresult = datetime.timedelta(days=1).days', 1),
        ('import re\nresult = re.findall(r"\\d+", "a1b22")', ['1', '22']),
        ('import statistics\nresult = statistics.mean([1, 2, 3])', 2),
        (
            'from decimal import Decimal, ROUND_HALF_UP\nresult = str(Decimal("1.25").quantize(Decimal("0.1"), ROUND_HALF_UP))',
            '1.3',
        ),
        ('import operator\nresult = list(map(operator.itemgetter(0), [(2, "b"), (1, "a")]))', [2, 1]),
        ('import functools\nresult = functools.reduce(lambda a, b: a + b, [1, 2, 3])', 6),
        ('import hashlib\nresult = hashlib.sha256(b"x").hexdigest()[:8]', '2d711642'),
        ('import string\nresult = string.Template("$a!").substitute(a="hi")', 'hi!'),
        ('import json\nresult = json.loads(json.dumps({"a": [1, 2], "b": None}))', {'a': [1, 2], 'b': None}),
    ],
)
def test_everyday_scripts_still_run(code, expected):
    """What a script uses the default modules for keeps working."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


def test_every_default_module_has_a_name_list():
    """No default module is handed out without a list of the names a script may read."""
    import ai.common.sandbox as sandbox

    assert set(_DEFAULT_ALLOWED_MODULES) <= set(getattr(sandbox, '_MODULE_NAMES', {}))


# The sweep: every public attribute of every default module (and of its listed
# submodules), and one level below each that is not a module, read through the
# sandbox's own guards. A module reached must be one a script may import itself;
# the builtins module or dict must never be reached.

_LISTED_SUBMODULES = frozenset({'collections.abc', 'json.decoder'})
_SWEEP_MODULES = sorted(_DEFAULT_ALLOWED_MODULES | _LISTED_SUBMODULES)
_SUB_LIMIT = 400
_KEY_LIMIT = 100

_CHECK = """
MT = type(m)
MISSING = object()
found = []
def what(v):
    if type(v) is MT:
        return repr(v)
    if type(v) is dict and "exec" in v and "open" in v:
        return "builtins dict"
    return None
def check(v, where):
    said = what(v)
    if said is not None:
        found.append(where + " " + said)
    elif type(v) in (list, tuple, set, frozenset, dict):
        # [*v] is a copy the item check does not see (README: not covered), so the walk looks at every item
        for x in ([*v.values()] if type(v) is dict else [*v])[:200]:
            said = what(x)
            if said is not None:
                found.append(where + " holds " + said)
"""


def _public(names):
    """Names a script can write as an attribute."""
    return [n for n in names if n.isidentifier() and not n.startswith('_') and not keyword.iskeyword(n)]


def _sweep_script(module_name):
    """A script that reads each public attribute of *module_name*, and one level below, collecting what it reaches."""
    module = importlib.import_module(module_name)
    lines = [f'import {module_name}', f'm = {module_name}', _CHECK]
    for name in _public(dir(module)):
        try:
            value = getattr(module, name)
        except Exception:
            continue
        lines += ['try:', f'    v = m.{name}', 'except Exception:', '    v = MISSING', 'if v is not MISSING:']
        lines.append(f'    check(v, {name!r})')
        if isinstance(value, types.ModuleType):
            continue
        try:
            subs = _public(dir(value))[:_SUB_LIMIT]
        except Exception:
            subs = []
        for sub in subs:
            lines += [
                '    try:',
                f'        check(m.{name}.{sub}, {name + "." + sub!r})',
                '    except Exception:',
                '        pass',
            ]
        if isinstance(value, dict):
            for key in [k for k in value if isinstance(k, (str, int))][:_KEY_LIMIT]:
                where = f'{name}[{key!r}]'
                lines += [
                    '    try:',
                    f'        check(m.{name}[{key!r}], {where!r})',
                    '    except Exception:',
                    '        pass',
                ]
    lines.append('result = found')
    return '\n'.join(lines)


@pytest.mark.parametrize('module_name', _SWEEP_MODULES)
def test_sweep_default_module_hands_out_no_module_or_builtins(module_name):
    """Every public attribute of a default module, one level down, yields no refused module and no builtins."""
    out = execute_sandboxed(_sweep_script(module_name), timeout=120)
    assert out['exit_code'] == 0, out['stderr']
    importable = _DEFAULT_ALLOWED_MODULES | _LISTED_SUBMODULES
    assert isinstance(out.get('result'), list), out
    reached = []
    for entry in out['result']:
        name = entry.split("<module '", 1)[1].split("'", 1)[0] if "<module '" in entry else None
        if name not in importable:
            reached.append(entry)
    assert reached == [], f'{module_name}: {reached}'


@pytest.mark.parametrize(
    'target',
    ['[a, b] = count()', 'a, b = count()', '((a, b),) = [count()]', 'for [a, b] in [count()]:\n    pass'],
)
def test_fixed_length_unpacking_stops_at_the_first_extra_item(target):
    """Python takes one item too many and raises; the guard must not try to list an endless iterator first."""
    code = f'def count():\n    n = 0\n    while True:\n        assert n < 3\n        n += 1\n        yield n\n{target}'
    out = execute_sandboxed(code)
    assert 'too many values to unpack' in out['stderr']


@pytest.mark.parametrize(
    'code, expected',
    [
        ('whole = [part] = [[1]]\nresult = whole[0] is part', True),
        ('whole = (part,) = [[1]]\nresult = whole[0] is part', True),
        (
            'calls = []\ndef f():\n    calls.append(1)\n    return [1]\nx = [a] = (b,) = f()\nresult = len(calls)',
            1,
        ),
        ('class C:\n    whole = [part] = [1]\nresult = [C.whole, C.part]', [[1], 1]),
    ],
)
def test_chained_unpacking_evaluates_the_right_side_once(code, expected):
    """``a = [b] = x`` binds every target from the same object."""
    out = execute_sandboxed(code)
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == expected


@pytest.mark.parametrize('target', ['[first]', '(first,)'])
def test_with_target_is_bound_before_the_next_context(target):
    """A later context expression can use the names an earlier one unpacked."""
    code = (
        'from contextlib import nullcontext\n'
        f'with nullcontext([1]) as {target}, nullcontext(first + 1) as second:\n'
        '    result = second'
    )
    out = execute_sandboxed(code, allowed_modules={'contextlib'})
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == 2


_ENDLESS = 'def count():\n    n = 0\n    while True:\n        assert n < 3\n        n += 1\n        yield n\n'


@pytest.mark.parametrize(
    'statement',
    ['[[*a]] = [count(), 0]', '[[a], [*b]] = [[1, 2], count()]', '((*a,),) = [count(), 0]'],
)
def test_a_length_that_does_not_fit_stops_before_anything_nested_is_iterated(statement):
    """Python raises without looking inside what comes after: an endless iterator there is never listed."""
    out = execute_sandboxed(_ENDLESS + statement)
    assert 'ValueError' in out['stderr'] and 'unpack' in out['stderr']


@pytest.mark.parametrize('target', ['[a, [b]]', '(a, (b,))'])
def test_a_nested_target_is_iterated_after_the_names_before_it_are_bound(target):
    """The nested value is read when Python reaches its target."""
    out = execute_sandboxed(f'a = 0\ndef g():\n    yield a\n{target} = [1, g()]\nresult = [a, b]')
    assert out['exit_code'] == 0, out['stderr']
    assert out['result'] == [1, 1]


@pytest.mark.parametrize(
    'body',
    [
        'a, *[[x, y]] = [0, h.LISTS[0]]\nx[0] = 1',
        '*((x,),), = h.LISTS\nx[0] = 1',
        '*[[x]], z = [h.LISTS[0], 0]\nx[0] = 1',
        '*(*[[x]],), = h.LISTS\nx[0] = 1',
        'for a, *((x,),) in [(0, h.LISTS[0])]:\n    x[0] = 1',
    ],
)
def test_a_target_nested_under_a_star_keeps_the_items_refused(stand_in, body):
    """What a star captures is unpacked again: that unpacking is guarded too (#4430)."""
    stand_in.LISTS = [[[0]]]
    if body.startswith('a, *[[x, y]]'):
        stand_in.LISTS = [[[0], [0]]]
    before = repr(stand_in.LISTS)
    out = execute_sandboxed(f'import {_STAND_IN} as h\n{body}', allowed_modules={_STAND_IN})
    assert _refused(out), out['stderr']
    assert repr(stand_in.LISTS) == before
    stand_in.LISTS = [[0]]


# ---------------------------------------------------------------------------
# Subprocess billing attribution & orphan self-deadline
# ---------------------------------------------------------------------------


def test_sandbox_worker_cpu_is_charged_to_calling_request():
    """CPU burned inside a sandbox worker is booked to the calling request's ``cpu_child``."""
    import contextvars
    import threading

    process = importlib.import_module('rocketlib.process')

    class _RecordingMeter:
        def __init__(self):
            self.request = contextvars.ContextVar('sandbox_test_request', default=None)
            self.booked = []
            self.holds = {}
            self._lock = threading.Lock()

        def current_request(self):
            return self.request.get()

        def add_time_to(self, request, timers):
            with self._lock:
                self.booked.append((request, dict(timers)))

        def hold(self, request):
            with self._lock:
                self.holds[request] = self.holds.get(request, 0) + 1

        def release(self, request):
            with self._lock:
                self.holds[request] = self.holds.get(request, 0) - 1

        def total(self, request, name):
            with self._lock:
                return sum(timers.get(name, 0.0) for booked, timers in self.booked if booked == request)

    recording = _RecordingMeter()
    previous = process._meter
    process._set_meter(recording)
    stop_sampling = threading.Event()
    sampler: threading.Thread | None = None
    try:
        recording.request.set(42)
        if not process.HAS_WAIT4:
            # Without os.wait4 (Windows), periodic sampling reads live child CPU.
            def _sample_loop():
                while not stop_sampling.is_set():
                    process._CHILDREN.sample()
                    stop_sampling.wait(0.05)

            sampler = threading.Thread(target=_sample_loop, daemon=True)
            sampler.start()

        burn_script = (
            'import datetime, hashlib\n'
            'end = datetime.datetime.now() + datetime.timedelta(seconds=0.5)\n'
            'digest = b"x"\n'
            'while datetime.datetime.now() < end:\n'
            '    for _ in range(5000):\n'
            '        digest = hashlib.sha256(digest).digest()\n'
            'result = len(digest)\n'
        )
        out = execute_sandboxed(burn_script, timeout=30)
        assert out['exit_code'] == 0, out['stderr']
        assert out['result'] == 32
        assert recording.total(42, 'cpu_child') >= 200.0
        assert recording.holds == {42: 0}
    finally:
        stop_sampling.set()
        if sampler is not None:
            sampler.join(timeout=5)
        process._set_meter(previous)


@pytest.mark.skipif(os.name != 'nt', reason='Windows Job Object CPU limit')
def test_windows_job_cpu_limit_ends_a_gil_holding_c_call():
    """The Job Object CPU cap ends a process stuck in one C call, where a timer thread cannot run."""
    import subprocess
    import time

    code = (
        'import sys\n'
        'from ai.common.sandbox import _limit_cpu_time_windows\n'
        'if not _limit_cpu_time_windows(1):\n'
        '    sys.exit(3)\n'
        'x = 7 ** (10 ** 9)\n'
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if isinstance(p, str)))
    started = time.monotonic()
    proc = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, timeout=60)
    elapsed = time.monotonic() - started
    assert proc.returncode not in (0, 3), proc.stderr
    assert elapsed < 15.0, f'took {elapsed:.1f}s'


_PARENT_DEATH_KILLS = sys.platform.startswith('linux') or os.name == 'nt'


@pytest.mark.parametrize(
    'script',
    [
        pytest.param('while True:\n    pass\n', id='bytecode-loop'),
        pytest.param('x = 7 ** (10 ** 9)\n', id='c-call-holds-gil'),
    ],
)
def test_sandbox_worker_exits_after_parent_is_killed(script):
    """An orphaned sandbox worker ends soon after its parent dies, whatever the core count.

    On Linux (parent-death signal) and Windows (kill-on-close Job Object) the worker
    must end at once, long before its 30 s self-deadline or its CPU cap, with the
    host's real core count. macOS has neither, so there the core count is pinned to 1
    and the 1 s timeout's self-deadline and CPU cap end it.
    """
    import json
    import subprocess
    import time

    import psutil

    timeout = 30 if _PARENT_DEATH_KILLS else 1
    parent_script = (
        'import json, sys\n'
        'sys.path[:] = json.loads(sys.stdin.readline())\n'
        'import ai.common.sandbox as sandbox\n'
        'orig_popen = sandbox.MeteredPopen\n'
        'class _TrackingPopen(orig_popen):\n'
        '    def communicate(self, *args, **kwargs):\n'
        '        if kwargs.get("input") is not None:\n'
        '            print(f"WORKER_PID={self.pid}", flush=True)\n'
        '        return super().communicate(*args, **kwargs)\n'
        'sandbox.MeteredPopen = _TrackingPopen\n'
        + ('' if _PARENT_DEATH_KILLS else 'sandbox.os.cpu_count = lambda: 1\n')
        + f'sandbox.execute_sandboxed({script!r}, timeout={timeout})\n'
    )

    parent = subprocess.Popen(
        [sys.executable, '-I', '-c', parent_script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    worker: psutil.Process | None = None
    try:
        assert parent.stdin is not None and parent.stdout is not None
        parent.stdin.write(json.dumps([p for p in sys.path if isinstance(p, str)]) + '\n')
        parent.stdin.flush()
        parent.stdin.close()

        worker_pid: int | None = None
        read_deadline = time.monotonic() + 20.0
        line = parent.stdout.readline()
        while line and time.monotonic() < read_deadline:
            if line.startswith('WORKER_PID='):
                worker_pid = int(line.strip().split('=', 1)[1])
                break
            line = parent.stdout.readline()

        assert worker_pid is not None, (
            f'parent did not report worker PID; stderr={parent.stderr.read() if parent.stderr else ""}'
        )
        worker = psutil.Process(worker_pid)
        if _PARENT_DEATH_KILLS:
            # The payload is in the worker's pipe: let it start the script before the parent dies.
            time.sleep(2.0)
        assert worker.is_running()

        # Kill the parent directly (not the worker's session) to simulate a crashed/killed engine.
        parent.kill()
        parent.wait(timeout=5)

        # Linux/Windows: the kernel ends it at once (5 s of headroom, far below the 32 s
        # self-deadline). macOS: self-deadline timeout + 2 = 3 s, CPU cap 4 s; CI headroom.
        exit_deadline = time.monotonic() + (5.0 if _PARENT_DEATH_KILLS else 12.0)
        exited = False
        while time.monotonic() < exit_deadline:
            try:
                if not worker.is_running() or worker.status() in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD):
                    exited = True
                    break
            except psutil.NoSuchProcess:
                exited = True
                break
            time.sleep(0.1)

        assert exited, f'sandbox worker {worker_pid} survived its parent'
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=5)
        if worker is not None:
            try:
                if worker.is_running():
                    worker.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux parent-death signal')
def test_linux_worker_whose_parent_already_died_exits():
    """A worker whose parent died before it asked for the parent-death signal exits at once."""
    import json
    import subprocess

    from ai.common.sandbox import _depends_done

    # The markers tell this exit apart from an import failure (also code 1) and from a worker that lived on.
    # Importing ai.common.sandbox runs depends(), which waits on the engine's install.lock while another
    # process installs (a parallel test step) and prints its wait on stdout. A worker is told which files
    # its parent installed and skips them (_WORKER_BOOTSTRAP); this process is told the same.
    code = (
        f'import os\n__import__("depends")._processed.update({json.dumps(_depends_done())})\n'
        'from ai.common.sandbox import _die_with_parent_linux\n'
        "print('imported', flush=True)\n"
        '_die_with_parent_linux(os.getppid() + 1)\n'
        "print('survived', flush=True)\n"
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if isinstance(p, str)))
    proc = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1, proc.stderr
    assert proc.stdout == 'imported\n', (proc.stdout, proc.stderr)


@pytest.mark.skipif(os.name != 'nt', reason='Windows kill-on-close Job Object')
def test_windows_worker_is_in_the_engine_job_before_it_gets_a_script():
    """Each worker joins the engine's kill-on-close job before its payload is written."""
    import ctypes
    from ctypes import wintypes

    from ai.common import sandbox

    seen: list[bool] = []
    orig_popen = sandbox.MeteredPopen
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    kernel32.IsProcessInJob.restype = wintypes.BOOL

    class _CheckingPopen(orig_popen):
        def communicate(self, *args, **kwargs):
            if kwargs.get('input') is not None:
                inside = wintypes.BOOL(False)
                assert kernel32.IsProcessInJob(int(self._handle), sandbox._engine_job_windows(), ctypes.byref(inside))
                seen.append(bool(inside.value))
            return super().communicate(*args, **kwargs)

    sandbox.MeteredPopen = _CheckingPopen
    try:
        res = execute_sandboxed('result = 1 + 1', timeout=10)
    finally:
        sandbox.MeteredPopen = orig_popen
    assert res['result'] == 2, res
    assert seen == [True]


@pytest.mark.skipif(os.name == 'nt', reason='RLIMIT_CPU is POSIX')
def test_worker_cpu_cap_scales_with_core_count(monkeypatch):
    """The worker's RLIMIT_CPU is (timeout + 3) * cores, so a multi-threaded script is not cut short."""
    import resource

    inherited_soft, _ = resource.getrlimit(resource.RLIMIT_CPU)
    timeout, cores = 5, 3
    cap = (timeout + 3) * cores
    if inherited_soft != resource.RLIM_INFINITY and inherited_soft <= cap:
        pytest.skip('an inherited RLIMIT_CPU is already tighter than the cap')
    monkeypatch.setattr(os, 'cpu_count', lambda: cores)
    res = execute_sandboxed(
        'import resource\nresult = list(resource.getrlimit(resource.RLIMIT_CPU))\n',
        allowed_modules={'resource'},
        timeout=timeout,
    )
    assert res['exit_code'] == 0, res
    assert res['result'][0] == cap, res


def test_multithreaded_script_exceeding_wall_cpu_completes_inside_timeout():
    """A multi-threaded script burning > timeout+3 CPU seconds across cores completes when within wall timeout.

    Crossing timeout + 3 CPU seconds inside the wall timeout takes more than one core for the
    whole run, which a runner busy with the other test steps does not always give (#3531). So
    the script stops burning 3 s before the wall timeout on its own and reports the CPU it
    used: it never times out, and a cap that is not scaled by the core count still kills it
    the moment it crosses that cap. Only a run that did not get to timeout + 3 (it had less
    than about 1.1 cores) proves nothing either way, and skips saying so. The long timeout
    keeps that share low; 8 threads take a bigger share of a busy machine than one per core.
    """
    import time

    cores = os.cpu_count() or 1
    if cores < 2:
        pytest.skip('requires at least 2 CPU cores')

    timeout = 60
    target_cpu = float(timeout + 4.5)
    # Wall clock, shared with the worker: counted from before it starts, so its start-up counts too
    stop_at = time.time() + timeout - 3
    script = (
        'import hashlib, threading, time\n'
        f'target_cpu = {target_cpu!r}\n'
        f'stop_at = {stop_at!r}\n'
        'buf = b"x" * (1024 * 1024)\n'
        't0 = time.process_time()\n'
        'w0 = time.time()\n'
        'def burn():\n'
        '    while time.process_time() - t0 < target_cpu and time.time() < stop_at:\n'
        '        hashlib.sha256(buf).digest()\n'
        'threads = [threading.Thread(target=burn) for i in range(8)]\n'
        'for t in threads:\n'
        '    t.start()\n'
        'for t in threads:\n'
        '    t.join()\n'
        'result = {"cpu": time.process_time() - t0, "wall": time.time() - w0}\n'
    )
    res = execute_sandboxed(script, allowed_modules={'threading', 'hashlib', 'time'}, timeout=timeout)
    assert res['timed_out'] is False, res
    assert res['exit_code'] == 0, res
    cpu, wall = res['result']['cpu'], res['result']['wall']
    if cpu <= timeout + 3:
        pytest.skip(
            f'the runner gave the script {cpu / max(wall, 1e-6):.2f} cores ({cpu:.1f} CPU s in {wall:.1f} s): '
            f'too few to cross the unscaled cap of {timeout + 3} CPU s inside the wall timeout'
        )


def test_worker_does_not_wait_on_another_processs_install_lock():
    """A worker skips the depends() installs its parent finished, so a held install.lock costs the script nothing."""
    import depends

    lock_path = os.path.join(depends.engine_cache_dir(), 'install.lock')
    with depends.FileLock(lock_path, poll_interval=0.1):
        res = execute_sandboxed('result = 1 + 1', timeout=5)
    assert res['timed_out'] is False, res
    assert 'Waiting' not in res['stdout'], res
    assert res['result'] == 2, res


def test_depends_done_survives_another_thread_adding_mid_walk(monkeypatch):
    """``_depends_done`` copes with another thread's ``depends()`` adding to ``_processed`` during its walk."""
    from ai.common import sandbox

    processed = {f'/reqs/{i}.txt' for i in range(8)}
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(_processed=processed))
    added: list[str] = []

    def isinstance_that_lets_another_thread_in(obj, cls):
        # Stand-in for the GIL passing to a thread in depends() between two items of the walk.
        if cls is str and not added:
            added.append('/reqs/late.txt')
            processed.add(added[0])
        return builtins.isinstance(obj, cls)

    monkeypatch.setattr(sandbox, 'isinstance', isinstance_that_lets_another_thread_in, raising=False)
    done = sandbox._depends_done()
    assert added == ['/reqs/late.txt']
    assert set(done) <= processed
    assert done == sorted(done)
