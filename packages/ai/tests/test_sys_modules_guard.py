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
The sys.modules guard of packages/ai/tests (F82): its rules, and a small pytest session run through it.
"""

import json
import os
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest

from . import _sys_modules_guard as guard

GUARD_DIR = Path(guard.__file__).parent


class TestRules:
    def test_a_module_loaded_from_disk_is_not_a_stand_in(self):
        assert not guard.is_stand_in(json)
        assert not guard.is_stand_in(sys)  # built in: no file, a spec with a loader

    def test_a_hand_built_module_a_mock_and_none_are_stand_ins(self):
        from unittest.mock import MagicMock

        assert guard.is_stand_in(types.ModuleType('azure.storage'))
        assert guard.is_stand_in(MagicMock())
        assert guard.is_stand_in(None)
        # Specced on a module, a mock passes isinstance and carries its __file__: still a stand-in
        specced = MagicMock(spec=json)
        assert isinstance(specced, types.ModuleType) and specced.__file__
        assert guard.is_stand_in(specced)

    def test_a_drop_a_replacement_and_an_added_stand_in_are_leaks(self):
        real, other = types.ModuleType('a'), json
        real.__file__ = '/x/a.py'
        before = {'ai.x': real, 'ai.y': real}
        after = {'ai.y': other, 'ai.z': types.ModuleType('ai.z')}
        assert [name for name, _what in guard.changes(before, after)] == ['ai.x', 'ai.y', 'ai.z']

    def test_a_real_module_imported_for_the_first_time_is_not_a_leak(self):
        assert guard.changes({}, {'ai.json': json}) == []

    def test_put_back_restores_a_replaced_name_and_removes_an_added_one(self, monkeypatch):
        monkeypatch.setitem(sys.modules, 'ai._guard_probe_a', json)
        monkeypatch.setitem(sys.modules, 'ai._guard_probe_b', types.ModuleType('b'))
        before = {'ai._guard_probe_a': os}
        guard.put_back(before, [('ai._guard_probe_a', 'replaced'), ('ai._guard_probe_b', 'added')])
        assert sys.modules['ai._guard_probe_a'] is os
        assert 'ai._guard_probe_b' not in sys.modules

    def test_an_expected_leak_matches_its_test_prefix_and_its_module_tree(self, monkeypatch):
        monkeypatch.setattr(guard, 'EXPECTED', {('tests/x/test_a.py', 'azure'): 'left for its owner'})
        assert guard.expected_reason('tests/x/test_a.py::test_one', 'azure.storage.blob') == 'left for its owner'
        assert guard.expected_reason('tests/x/test_a.py::test_one', 'azurex') is None
        assert guard.expected_reason('tests/x/test_b.py::test_one', 'azure') is None


def _run(tmp_path, files, *args):
    """A pytest session over `files` with the guard registered, in a child process; returns (exit code, output)."""
    (tmp_path / 'conftest.py').write_text(
        textwrap.dedent(
            f"""
            import sys
            sys.path.insert(0, {str(GUARD_DIR)!r})
            from _sys_modules_guard import (  # noqa: F401
                pytest_addoption, pytest_collectreport, pytest_collectstart, pytest_configure,
                pytest_fixture_post_finalizer, pytest_fixture_setup,
                pytest_runtest_setup, pytest_runtest_teardown, pytest_sessionfinish,
            )
            """
        ),
        encoding='utf-8',
    )
    for name, text in files.items():
        (tmp_path / name).write_text(textwrap.dedent(text), encoding='utf-8')
    done = subprocess.run(
        [
            sys.executable,
            '-m',
            'pytest',
            str(tmp_path),
            '-q',
            '-p',
            'no:xdist',
            '-p',
            'no:cacheprovider',
            '--rootdir',
            str(tmp_path),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=tmp_path,
    )
    return done.returncode, done.stdout + done.stderr


def test_a_test_that_leaves_a_stand_in_fails_and_the_next_test_sees_the_real_module(tmp_path):
    code, out = _run(
        tmp_path,
        {
            'test_leak.py': """
                import sys, types, json
                import requests  # loaded before the test runs, so the test replaces it (whatever the startup imported)

                def test_leaks():
                    sys.modules['requests'] = types.ModuleType('requests')

                def test_sees_the_real_one():
                    import requests
                    assert getattr(requests, '__file__', None)
            """,
        },
    )
    assert code == 1, out
    assert 'sys.modules leak left by test_leak.py::test_leaks: requests: replaced by a stand-in' in out
    # The leak fails the test that left it (in its teardown); the next test passes on the real module
    summary = out.split('short test summary')[-1]
    assert 'ERROR test_leak.py::test_leaks' in summary
    assert 'test_sees_the_real_one' not in summary


def test_monkeypatch_patch_dict_and_a_module_scoped_restore_are_not_leaks(tmp_path):
    code, out = _run(
        tmp_path,
        {
            'test_clean.py': """
                import sys, types
                from unittest import mock
                import pytest

                @pytest.fixture(scope='module')
                def stand_in():
                    saved = sys.modules.get('httpx')
                    sys.modules['httpx'] = types.ModuleType('httpx')
                    yield
                    if saved is None:
                        del sys.modules['httpx']
                    else:
                        sys.modules['httpx'] = saved

                def test_monkeypatch(monkeypatch):
                    monkeypatch.setitem(sys.modules, 'numpy', types.ModuleType('numpy'))

                def test_patch_dict():
                    with mock.patch.dict(sys.modules, {'azure.storage': types.ModuleType('azure.storage')}):
                        pass

                def test_module_scope_one(stand_in):
                    assert sys.modules['httpx'].__name__ == 'httpx'

                def test_module_scope_two(stand_in):
                    pass
            """,
        },
    )
    assert code == 0, out


def test_a_test_that_drops_a_module_an_earlier_test_imported_fails(tmp_path):
    """The comparison is the test's own: a module imported after the module's first test began, then dropped, is a leak."""
    (tmp_path / 'gliner').mkdir()
    (tmp_path / 'gliner' / '__init__.py').write_text('', encoding='utf-8')
    code, out = _run(
        tmp_path,
        {
            'test_drop.py': """
                import sys

                def test_imports_it():
                    assert 'gliner' not in sys.modules
                    import gliner  # noqa: F401  (a real first import: no leak)

                def test_drops_it():
                    del sys.modules['gliner']
            """,
        },
    )
    assert code == 1, out
    assert 'sys.modules leak left by test_drop.py::test_drops_it: gliner: dropped' in out
    assert 'test_imports_it' not in out.split('short test summary')[-1]


def test_a_test_that_replaces_a_wider_fixtures_stand_in_fails_and_the_fixtures_object_is_put_back(tmp_path):
    """A wider fixture owns a name only while it holds that fixture's object."""
    code, out = _run(
        tmp_path,
        {
            'test_owned_name.py': """
                import sys, types
                import pytest

                FIXTURE_STUB = types.ModuleType('httpx')

                @pytest.fixture(scope='module')
                def stand_in():
                    saved = sys.modules.get('httpx')
                    sys.modules['httpx'] = FIXTURE_STUB
                    yield
                    if saved is None:
                        del sys.modules['httpx']
                    else:
                        sys.modules['httpx'] = saved

                def test_replaces_it(stand_in):
                    sys.modules['httpx'] = types.ModuleType('httpx')

                def test_sees_the_fixtures_object(stand_in):
                    assert sys.modules['httpx'] is FIXTURE_STUB
            """,
        },
    )
    assert code == 1, out
    summary = out.split('short test summary')[-1]
    assert 'ERROR test_owned_name.py::test_replaces_it' in summary
    assert 'test_sees_the_fixtures_object' not in summary


def test_a_wider_fixture_that_does_not_put_its_stand_in_back_fails_the_test_that_ends_it(tmp_path):
    code, out = _run(
        tmp_path,
        {
            'test_unrestored.py': """
                import sys, types
                import pytest

                @pytest.fixture(scope='module')
                def stand_in():
                    sys.modules['azure.unrestored_probe'] = types.ModuleType('azure.unrestored_probe')
                    yield

                def test_one(stand_in):
                    pass

                def test_two(stand_in):
                    pass
            """,
        },
    )
    assert code == 1, out
    assert 'test_unrestored.py::test_two: azure.unrestored_probe: not put back by the wider fixture' in out


def test_a_stand_in_left_by_an_import_fails_the_modules_first_test_and_is_put_back(tmp_path):
    code, out = _run(
        tmp_path,
        {
            'test_a_import.py': """
                import sys, types
                sys.modules['azure.left_at_import'] = types.ModuleType('azure.left_at_import')

                def test_first():
                    pass
            """,
            'test_b_later.py': """
                import sys

                def test_never_sees_it():
                    assert 'azure.left_at_import' not in sys.modules
            """,
        },
    )
    assert code == 1, out
    assert 'left while the test module was imported' in out
    assert 'test_never_sees_it' not in out.split('short test summary')[-1]


def test_report_mode_logs_every_leak_and_fails_nothing(tmp_path):
    log = tmp_path / 'leaks.jsonl'
    code, out = _run(
        tmp_path,
        {
            'test_leak.py': """
                import sys, types

                def test_leaks():
                    sys.modules['ai.left_by_a_test'] = types.ModuleType('ai.left_by_a_test')
            """,
        },
        '--sys-modules-guard=report',
        f'--sys-modules-guard-log={log}',
    )
    assert code == 0, out
    records = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
    assert [(r['nodeid'], r['module']) for r in records] == [('test_leak.py::test_leaks', 'ai.left_by_a_test')]


def test_an_expected_leak_is_reported_and_not_failed(tmp_path):
    code, out = _run(
        tmp_path,
        {
            'test_owned.py': """
                import sys, types
                import _sys_modules_guard as guard
                guard.EXPECTED[('test_owned.py', 'boto3')] = 'left for its owner'

                def test_leaks():
                    sys.modules['boto3'] = types.ModuleType('boto3')
            """,
        },
    )
    assert code == 0, out


@pytest.mark.parametrize('mode', ['off'])
def test_off_checks_nothing(tmp_path, mode):
    code, out = _run(
        tmp_path,
        {
            'test_leak.py': "import sys, types\n\ndef test_leaks():\n    sys.modules['requests'] = types.ModuleType('requests')\n"
        },
        f'--sys-modules-guard={mode}',
    )
    assert code == 0, out
