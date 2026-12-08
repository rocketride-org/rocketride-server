# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
The sys.modules guard of the node tests: registered for every node test, with the rules of
packages/ai/tests/_sys_modules_guard.py (tested there), the node packages and SDKs watched, numpy, depends and engLib
pinned, and the leaks still left for their owners named exactly. Also: nodes/test stays off sys.path, so its
node-named folders never shadow the node packages.
"""

import os
import subprocess
import sys
import textwrap
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from . import _sys_modules_watch as watch

_AI_RULES = Path(__file__).resolve().parents[2] / 'packages' / 'ai' / 'tests' / '_sys_modules_guard.py'


def test_the_guard_is_registered_for_every_node_test(request):
    assert request.config.pluginmanager.get_plugin('rocketride-nodes-sys-modules-guard') is watch.GUARD
    assert request.config.getoption('nodes_sys_modules_guard') in ('fail', 'report', 'off')
    assert watch.GUARD.in_tree(request.path)


def test_its_rules_are_the_packages_ai_file_not_a_copy():
    assert Path(watch.rules.__file__).resolve() == _AI_RULES.resolve()
    assert isinstance(watch.GUARD, watch.rules.SysModulesGuard)


def test_it_watches_the_node_packages_the_sdks_the_engine_libraries_and_the_pinned_names():
    for name in ('tool_gohighlevel', 'audio_player', 'rerank_cohere', 'db_firestore'):
        assert name in watch.WATCHED, name
    for name in ('sounddevice', 'langchain_core', 'cohere', 'pygit2'):
        assert name in watch.WATCHED, name
    # What a node test stubs so that a node imports without the engine
    for name in ('rocketlib', 'ai', 'pydantic', 'requests', 'tenacity'):
        assert name in watch.WATCHED, name
    assert set(watch.PINNED) == {'numpy', 'depends', 'engLib'}
    for name in watch.PINNED:
        assert name in watch.WATCHED and name in watch.GUARD.watched, name
    assert 'json' not in watch.WATCHED


def test_numpy_is_pinned_to_the_real_module():
    pytest.importorskip('numpy')
    pinned = watch.GUARD.pinned.get('numpy')
    assert pinned is not None, 'numpy is installed but the guard did not pin it'
    assert not watch.rules.is_stand_in(pinned)
    assert sys.modules['numpy'] is pinned


def test_a_stand_in_over_the_pinned_numpy_is_a_leak_the_guard_puts_back(monkeypatch):
    """The guard, not the test, finds the pinned numpy replaced and puts the pinned module back.

    monkeypatch restores numpy after the test too, so this test leaves nothing for the guard's own teardown check.
    """
    pytest.importorskip('numpy')
    pinned = watch.GUARD.pinned['numpy']
    before = watch.GUARD.watched_modules()
    assert before['numpy'] is pinned
    monkeypatch.setitem(sys.modules, 'numpy', MagicMock())
    leaks = watch.rules.changes(before, watch.GUARD.watched_modules())
    assert [name for name, _what in leaks] == ['numpy']
    assert 'stand-in' in leaks[0][1]
    watch.rules.put_back(before, leaks)
    assert sys.modules['numpy'] is pinned


@pytest.mark.parametrize('name, origin', [('depends', 'depends.py'), ('engLib', 'built-in')])
def test_the_engine_modules_are_pinned_to_the_real_modules(name, origin):
    if 'engLib' not in sys.builtin_module_names:
        pytest.skip('engLib and depends exist only inside the engine')
    pinned = watch.GUARD.pinned.get(name)
    assert pinned is not None, f'{name} exists in the engine but the guard did not pin it'
    assert not watch.rules.is_stand_in(pinned)
    assert sys.modules[name] is pinned
    assert Path(pinned.__spec__.origin).name == origin


def test_each_expected_leak_names_an_existing_test_file_and_one_exact_module():
    nodes_dir = Path(__file__).resolve().parents[1]
    for (prefix, module), reason in watch.EXPECTED.items():
        # A prefix that names no test file would never match, and could never go stale either
        assert (nodes_dir / prefix.split('::')[0]).is_file(), prefix
        assert module.partition('.')[0] in watch.WATCHED, module
        assert module and not module.endswith('.') and '*' not in module, module
        assert reason.strip(), (prefix, module)


def test_a_stand_in_under_a_watched_name_is_a_leak_and_one_elsewhere_is_not_watched(monkeypatch):
    monkeypatch.setitem(sys.modules, 'sounddevice', types.ModuleType('sounddevice'))
    monkeypatch.setitem(sys.modules, '_private_test_module', types.ModuleType('_private_test_module'))
    watched = watch.GUARD.watched_modules()
    assert 'sounddevice' in watched and '_private_test_module' not in watched
    assert [name for name, _what in watch.rules.changes({}, {'sounddevice': watched['sounddevice']})] == ['sounddevice']


def test_test_root_is_not_on_sys_path():
    """nodes/test stays off sys.path: its folders are named after node packages (text_output/, response/, ...).

    With nodes/test ahead of src/nodes, ``import text_output`` finds the test folder, whose ``__path__`` holds no node
    module, so every ``from text_output.IInstance import ...`` fails. Test-root helpers are imported package-relative.
    """
    test_root = str(Path(__file__).resolve().parent)
    assert test_root not in sys.path, (
        f'{test_root} is on sys.path; it shadows node packages of the same name. '
        'Import test-root modules as `from .<mod> import ...` instead of inserting the dir.'
    )


def test_node_packages_resolve_under_src_nodes():
    """A node package imported by name resolves to src/nodes, not the same-named test folder."""
    nodes_src = Path(__file__).resolve().parent.parent / 'src' / 'nodes'
    while str(nodes_src) in sys.path:
        sys.path.remove(str(nodes_src))
    sys.path.insert(0, str(nodes_src))

    saved = sys.modules.pop('text_output', None)
    try:
        import text_output

        assert Path(text_output.__path__[0]).resolve() == (nodes_src / 'text_output').resolve()
    finally:
        sys.modules.pop('text_output', None)
        if saved is not None:
            sys.modules['text_output'] = saved


def _child_session(tmp_path, files, expected='{}'):
    """
    A pytest session laid out like the node tests (rootdir above a test/ folder), in a child process.

    Its guard is built as nodes/test's is: the watched names and pinned names of _sys_modules_watch.py, loaded from
    that file by path.

    Args:
        tmp_path: The session's directory.
        files: Test file name (under test/) -> source.
        expected: The guard's expected leaks, as Python source.

    Returns:
        (exit code, output, the short test summary).
    """
    conftest = f"""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location('child_watch', {str(Path(watch.__file__).resolve())!r})
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)
EXPECTED = {expected}
GUARD = watch.rules.SysModulesGuard(
    watched=watch.WATCHED,
    expected=EXPECTED,
    option='nodes-sys-modules-guard',
    source='-',
    root=Path(__file__).parent,
    pinned=watch.PINNED,
)


def pytest_addoption(parser):
    GUARD.add_options(parser)


def pytest_configure(config):
    GUARD.register(config)
"""
    test_dir = tmp_path / 'test'
    test_dir.mkdir()
    (test_dir / 'conftest.py').write_text(conftest, encoding='utf-8')
    for name, text in files.items():
        (test_dir / name).write_text(textwrap.dedent(text), encoding='utf-8')
    env = {key: value for key, value in os.environ.items() if key != 'PYTEST_ADDOPTS'}
    done = subprocess.run(
        [sys.executable, '-m', 'pytest', 'test', '-q', '-p', 'no:xdist', '-p', 'no:cacheprovider', '--rootdir', '.'],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=tmp_path,
        env=env,
    )
    out = done.stdout + done.stderr
    return done.returncode, out, out.split('short test summary')[-1]


def test_a_child_session_laid_out_like_nodes_fails_a_leak_and_matches_a_test_prefixed_entry(tmp_path):
    # The node tests' node ids start with test/ (the rootdir is nodes/): an expected entry under that prefix
    # matches, a leak elsewhere fails, and the stale check reads the same ids
    leak = """
        import sys, types

        def test_leaks():
            sys.modules['sounddevice'] = types.ModuleType('sounddevice')
        """
    code, out, summary = _child_session(
        tmp_path,
        {'test_owned.py': leak, 'test_other.py': leak},
        expected="{('test/test_owned.py::test_leaks', 'sounddevice'): 'left for its owner'}",
    )
    assert code == 1, out
    assert 'test/test_other.py::test_leaks' in summary
    assert 'test/test_owned.py::test_leaks' not in summary
    assert 'test/test_owned.py::test_leaks sounddevice: left for its owner' in out


def test_a_child_session_fails_each_test_that_changes_the_pinned_numpy_and_the_next_gets_the_real_one(tmp_path):
    pytest.importorskip('numpy')
    real_numpy = textwrap.dedent(
        """
        def test_sees_the_real_numpy():
            import numpy

            assert getattr(numpy, '__file__', None) and numpy.zeros(2).sum() == 0
        """
    )
    code, out, summary = _child_session(
        tmp_path,
        {
            # At import: put back at once, and the module's first test fails
            'test_a_import.py': """
                import sys
                from unittest.mock import MagicMock

                sys.modules['numpy'] = MagicMock()

                def test_first():
                    pass
                """,
            'test_b_replaced.py': textwrap.dedent("""
                import sys
                from unittest.mock import MagicMock

                def test_replaces_numpy():
                    sys.modules['numpy'] = MagicMock()
                """)
            + real_numpy,
            'test_c_dropped.py': textwrap.dedent("""
                import sys

                def test_drops_numpy():
                    del sys.modules['numpy']
                """)
            + real_numpy,
            # numpy is imported before any test module, so setdefault finds it there and changes nothing
            'test_d_setdefault.py': textwrap.dedent("""
                import sys
                from unittest.mock import MagicMock

                sys.modules.setdefault('numpy', MagicMock())

                def test_setdefault_in_a_test():
                    sys.modules.setdefault('numpy', MagicMock())
                """)
            + real_numpy,
            # A fixture's own teardown error stands, and numpy is still put back
            'test_e_teardown_error.py': textwrap.dedent("""
                import sys
                from unittest.mock import MagicMock
                import pytest

                @pytest.fixture
                def fails_in_teardown():
                    yield
                    raise RuntimeError('fixture teardown failed')

                def test_replaces_numpy_and_its_fixture_fails(fails_in_teardown):
                    sys.modules['numpy'] = MagicMock()
                """)
            + real_numpy,
        },
    )
    assert code == 1, out
    assert 'ERROR test/test_a_import.py::test_first' in summary, out
    assert 'left while the test module was imported' in out
    assert 'sys.modules leak left by test/test_b_replaced.py::test_replaces_numpy: numpy: replaced by a stand-in' in out
    assert 'sys.modules leak left by test/test_c_dropped.py::test_drops_numpy: numpy: dropped' in out
    assert 'ERROR test/test_e_teardown_error.py::test_replaces_numpy_and_its_fixture_fails' in summary, out
    assert 'fixture teardown failed' in out
    # Every later test found the real numpy, and the setdefault module changed nothing
    assert 'test_sees_the_real_numpy' not in summary, out
    assert 'test_d_setdefault' not in summary, out


def test_a_child_session_fails_a_test_that_stubs_an_engine_module_and_the_next_gets_the_real_one(tmp_path):
    if 'engLib' not in sys.builtin_module_names:
        pytest.skip('engLib and depends exist only inside the engine')
    code, out, summary = _child_session(
        tmp_path,
        {
            'test_engine_modules.py': """
                import importlib.machinery
                import sys
                import types

                def test_a_stubs_depends():
                    sys.modules['depends'] = types.ModuleType('depends')

                def test_b_stubs_englib():
                    sys.modules['engLib'] = types.ModuleType('engLib')

                def test_c_sees_the_real_modules():
                    assert getattr(sys.modules['depends'], '__file__', None)
                    assert sys.modules['engLib'].__spec__.loader is importlib.machinery.BuiltinImporter
                """,
            'test_import_stub.py': """
                import sys
                import types

                sys.modules['depends'] = types.ModuleType('depends')

                def test_first():
                    pass
                """,
        },
    )
    assert code == 1, out
    assert 'test_a_stubs_depends: depends: replaced by a stand-in' in out
    assert 'test_b_stubs_englib: engLib: replaced by a stand-in' in out
    assert 'ERROR test/test_import_stub.py::test_first' in summary, out
    assert 'test_c_sees_the_real_modules' not in summary, out


def test_a_child_session_fails_a_test_module_that_leaves_an_engine_library_stubbed_at_import(tmp_path):
    # What a node test stubs so that a node imports without the engine: left stubbed by the import, each fails the
    # module's first test, and the next module finds sys.modules as it was
    names = ('rocketlib', 'ai.common.config', 'pydantic', 'requests.exceptions', 'tenacity')
    files = {
        f'test_{index}_{name.replace(".", "_")}.py': f"""
            import sys
            import types

            sys.modules[{name!r}] = types.ModuleType({name!r})

            def test_first():
                pass
            """
        for index, name in enumerate(names)
    }
    files['test_z_later.py'] = f"""
        import sys

        def test_finds_no_stub():
            for name in {names!r}:
                held = sys.modules.get(name)
                assert held is None or getattr(held, '__file__', None) or getattr(held, '__path__', None), name
        """
    code, out, summary = _child_session(tmp_path, files)
    assert code == 1, out
    for index, name in enumerate(names):
        assert f'ERROR test/test_{index}_{name.replace(".", "_")}.py::test_first' in summary, out
        assert f'{name}: ' in out, (name, out)
    assert 'test_finds_no_stub' not in summary, out
