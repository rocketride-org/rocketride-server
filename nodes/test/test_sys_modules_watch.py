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
packages/ai/tests/_sys_modules_guard.py (tested there), the node packages and SDKs watched, and the leaks still left
for their owners named exactly.
"""

import subprocess
import sys
import textwrap
import types
from pathlib import Path

from . import _sys_modules_watch as watch

_AI_RULES = Path(__file__).resolve().parents[2] / 'packages' / 'ai' / 'tests' / '_sys_modules_guard.py'


def test_the_guard_is_registered_for_every_node_test(request):
    assert request.config.pluginmanager.get_plugin('rocketride-nodes-sys-modules-guard') is watch.GUARD
    assert request.config.getoption('nodes_sys_modules_guard') in ('fail', 'report', 'off')
    assert watch.GUARD.in_tree(request.path)


def test_its_rules_are_the_packages_ai_file_not_a_copy():
    assert Path(watch.rules.__file__).resolve() == _AI_RULES.resolve()
    assert isinstance(watch.GUARD, watch.rules.SysModulesGuard)


def test_it_watches_the_node_packages_and_the_sdks_but_not_what_the_older_guard_pins():
    for name in ('tool_gohighlevel', 'audio_player', 'rerank_cohere', 'db_firestore'):
        assert name in watch.WATCHED, name
    for name in ('sounddevice', 'langchain_core', 'cohere', 'pygit2', 'rocketlib', 'ai'):
        assert name in watch.WATCHED, name
    # numpy, depends and engLib are pinned by _sys_modules_guard.py of this directory: judged there only
    from . import _sys_modules_guard as pinned

    for name in pinned._PINNED_MODULES:
        assert name not in watch.WATCHED, name
    assert 'json' not in watch.WATCHED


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


def test_a_child_session_laid_out_like_nodes_fails_a_leak_and_matches_a_test_prefixed_entry(tmp_path):
    # The node tests' node ids start with test/ (the rootdir is nodes/): an expected entry under that prefix
    # matches, a leak elsewhere fails, and the stale check reads the same ids
    conftest = f"""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location('child_watch', {str(Path(watch.__file__).resolve())!r})
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)
EXPECTED = {{('test/test_owned.py::test_leaks', 'sounddevice'): 'left for its owner'}}
GUARD = watch.rules.SysModulesGuard(
    watched=watch.WATCHED, expected=EXPECTED, option='nodes-sys-modules-guard', source='-', root=Path(__file__).parent
)


def pytest_addoption(parser):
    GUARD.add_options(parser)


def pytest_configure(config):
    GUARD.register(config)
"""
    test_dir = tmp_path / 'test'
    test_dir.mkdir()
    (test_dir / 'conftest.py').write_text(conftest, encoding='utf-8')
    leak = textwrap.dedent(
        """
        import sys, types

        def test_leaks():
            sys.modules['sounddevice'] = types.ModuleType('sounddevice')
        """
    )
    (test_dir / 'test_owned.py').write_text(leak, encoding='utf-8')
    (test_dir / 'test_other.py').write_text(leak, encoding='utf-8')
    done = subprocess.run(
        [sys.executable, '-m', 'pytest', 'test', '-q', '-p', 'no:xdist', '-p', 'no:cacheprovider', '--rootdir', '.'],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=tmp_path,
    )
    out = done.stdout + done.stderr
    assert done.returncode == 1, out
    summary = out.split('short test summary')[-1]
    assert 'test/test_other.py::test_leaks' in summary
    assert 'test/test_owned.py::test_leaks' not in summary
    assert 'test/test_owned.py::test_leaks sounddevice: left for its owner' in out
