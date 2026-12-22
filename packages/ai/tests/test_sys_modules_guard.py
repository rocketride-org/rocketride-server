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
The sys.modules guard (_sys_modules_guard.py, run by packages/ai/tests and nodes/test): its rules, and small pytest
sessions run through it.
"""

import importlib.machinery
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


def _loaded(name: str, file: str) -> types.ModuleType:
    """A module as the import system leaves one it loaded from ``file``: its ``__file__`` and its ``ModuleSpec``."""
    module = types.ModuleType(name)
    module.__file__ = file
    module.__spec__ = importlib.machinery.ModuleSpec(name, None, origin=file)
    return module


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

    def test_a_module_built_from_a_spec_without_a_loader_is_a_stand_in(self):
        import importlib.util

        # It carries a __spec__ but no __file__, and its spec has no loader: hand-built, as a stub is
        built = importlib.util.module_from_spec(importlib.util.spec_from_loader('ai.fake_core', loader=None))
        assert guard.is_stand_in(built)
        # A hand-built module named for a built-in one is still a stand-in
        assert guard.is_stand_in(types.ModuleType('sys'))

    def test_a_hand_built_module_with_a_path_or_a_file_set_is_still_a_stand_in(self):
        from unittest.mock import MagicMock

        # A node package's stand-in: __path__ pointed at the node's folder, so its submodules import from disk
        package = types.ModuleType('audio_player')
        package.__path__ = ['/x/nodes/src/nodes/audio_player']
        assert guard.is_stand_in(package)
        # Left behind under a watched name, it is a leak
        assert [name for name, _what in guard.changes({}, {'audio_player': package})] == ['audio_player']
        filed = types.ModuleType('ai.stub')
        filed.__file__ = '/x/ai/stub.py'
        assert guard.is_stand_in(filed)
        # A spec that is no ModuleSpec (a mock's) does not make it real either
        package.__spec__ = MagicMock()
        assert guard.is_stand_in(package)
        # The same module with the ModuleSpec the import system sets is real, as json, a package, is
        assert not guard.is_stand_in(_loaded('ai.stub', '/x/ai/stub.py'))
        assert json.__path__ and not guard.is_stand_in(json)

    def test_a_drop_a_replacement_and_an_added_stand_in_are_leaks(self):
        real, other = _loaded('a', '/x/a.py'), json
        before = {'ai.x': real, 'ai.y': real}
        after = {'ai.y': other, 'ai.z': types.ModuleType('ai.z')}
        assert [name for name, _what in guard.changes(before, after)] == ['ai.x', 'ai.y', 'ai.z']

    def test_a_real_module_imported_for_the_first_time_is_not_a_leak(self):
        assert guard.changes({}, {'ai.json': json}) == []

    @staticmethod
    def _package():
        """A first-imported package as torch lays itself out: torch (a file), torch._C (a file), and what C built."""
        torch, ext = _loaded('torch', '/x/torch/__init__.py'), _loaded('torch._C', '/x/torch/_C.pyd')
        torch._C = ext
        return {'torch': torch, 'torch._C': ext}

    def test_a_package_built_submodule_that_comes_with_its_first_import_is_not_a_leak(self):
        # torch._C._cudart, cv2.gapi.core: built in C by the package's first import, with no file and no spec,
        # carrying their own name and set on their parent
        modules = self._package()
        built = types.ModuleType('torch._C._cudart')
        modules['torch._C']._cudart = built
        assert guard.changes({}, {**modules, 'torch._C._cudart': built}) == []
        # torch._C._dynamo.autograd_compiler: its parent has no such attribute, but C filled it (builtin functions)
        filled = types.ModuleType('torch._C.autograd_compiler')
        filled.clear_cache = len
        assert guard.changes({}, {**modules, 'torch._C.autograd_compiler': filled}) == []

    def test_a_cffi_lib_its_package_registered_is_no_leak_and_one_not_on_its_parent_is(self):
        # pygit2's first import registers its cffi Lib object (not a module) at pygit2._libgit2.lib
        Lib = type('Lib', (), {'__module__': '_cffi_backend'})
        package, ext = _loaded('pygit2', '/x/pygit2/__init__.py'), _loaded('pygit2._libgit2', '/x/pygit2/_libgit2.pyd')
        lib = Lib()
        lib.__name__ = 'pygit2._libgit2.lib'
        ext.lib = lib
        modules = {'pygit2': package, 'pygit2._libgit2': ext}
        assert guard.changes({}, {**modules, 'pygit2._libgit2.lib': lib}) == []
        # Not its parent's attribute, though it holds builtin functions (as a real Lib does): the cffi rule, not the
        # builtin-function one, decides, and it is a stand-in
        other = Lib()
        other.__name__ = 'pygit2._libgit2.other'
        other.__dict__['fn'] = len
        assert [n for n, _w in guard.changes({}, {**modules, 'pygit2._libgit2.other': other})] == [
            'pygit2._libgit2.other'
        ]
        # Its parent's attribute, but named otherwise
        renamed = Lib()
        renamed.__name__ = 'pygit2._libgit2.something_else'
        ext.renamed = renamed
        assert [n for n, _w in guard.changes({}, {**modules, 'pygit2._libgit2.renamed': renamed})] == [
            'pygit2._libgit2.renamed'
        ]

    def test_a_hand_built_stand_in_under_a_first_imported_package_is_still_a_leak(self):
        modules = self._package()
        real_dnn = types.ModuleType('torch._C.dnn')
        modules['torch._C'].dnn = real_dnn
        # Under a name the real parent already holds (import cv2, then sys.modules['cv2.dnn'] = ModuleType(...))
        stand_in = types.ModuleType('torch._C.dnn')
        assert [n for n, _w in guard.changes({}, {**modules, 'torch._C.dnn': stand_in})] == ['torch._C.dnn']
        # Under a new name, empty, its parent without the attribute
        assert [n for n, _w in guard.changes({}, {**modules, 'torch._C.fake': types.ModuleType('torch._C.fake')})] == [
            'torch._C.fake'
        ]
        # Under its parent's attribute, but named otherwise
        other = types.ModuleType('something_else')
        modules['torch._C'].renamed = other
        assert [n for n, _w in guard.changes({}, {**modules, 'torch._C.renamed': other})] == ['torch._C.renamed']
        # Under a package that was already loaded, even a well-formed one is a stand-in left behind
        built = types.ModuleType('torch._C._cudart')
        modules['torch._C']._cudart = built
        before = dict(modules)
        assert [n for n, _w in guard.changes(before, {**modules, 'torch._C._cudart': built})] == ['torch._C._cudart']
        # A Mock or None is never one, whatever came with it
        assert [n for n, _w in guard.changes({}, {**modules, 'torch.cuda': None})] == ['torch.cuda']

    def test_put_back_restores_a_replaced_name_and_removes_an_added_one(self, monkeypatch):
        monkeypatch.setitem(sys.modules, 'ai._guard_probe_a', json)
        monkeypatch.setitem(sys.modules, 'ai._guard_probe_b', types.ModuleType('b'))
        before = {'ai._guard_probe_a': os}
        guard.put_back(before, [('ai._guard_probe_a', 'replaced'), ('ai._guard_probe_b', 'added')])
        assert sys.modules['ai._guard_probe_a'] is os
        assert 'ai._guard_probe_b' not in sys.modules

    def test_an_expected_leak_matches_its_test_prefix_and_exactly_its_module(self, tmp_path):
        key = ('tests/x/test_a.py', 'azure.storage')
        instance = guard.SysModulesGuard(
            watched={'azure'}, expected={key: 'left for its owner'}, option='probe', source='-', root=tmp_path
        )
        assert instance.expected_key('tests/x/test_a.py::test_one', 'azure.storage') == key
        # Exactly the module: neither its submodules nor its parent
        assert instance.expected_key('tests/x/test_a.py::test_one', 'azure.storage.blob') is None
        assert instance.expected_key('tests/x/test_a.py::test_one', 'azure') is None
        assert instance.expected_key('tests/x/test_b.py::test_one', 'azure.storage') is None


class TestSnapshot:
    @pytest.fixture
    def instance(self, tmp_path):
        return guard.SysModulesGuard(watched={'azure'}, expected={}, option='probe', source='-', root=tmp_path)

    def test_the_snapshot_is_the_same_object_while_nothing_changed(self, instance):
        before = instance.watched_modules()
        assert instance.watched_modules() is before

    def test_a_stand_in_that_compares_equal_to_the_module_it_replaced_is_seen(self, instance, monkeypatch):
        from unittest.mock import ANY

        monkeypatch.setitem(sys.modules, 'azure._guard_probe', json)
        before = instance.watched_modules()
        monkeypatch.setitem(sys.modules, 'azure._guard_probe', ANY)
        assert [name for name, _what in guard.changes(before, instance.watched_modules())] == ['azure._guard_probe']

    def test_a_renamed_entry_is_seen_though_the_objects_are_the_same(self, instance, monkeypatch):
        monkeypatch.setitem(sys.modules, 'azure._guard_probe', json)
        before = instance.watched_modules()
        # The last entry leaves and comes back under another name: the objects and their order stay as they were
        del sys.modules['azure._guard_probe']
        monkeypatch.setitem(sys.modules, 'azure._guard_other', json)
        assert guard.changes(before, instance.watched_modules()) == [('azure._guard_probe', 'dropped')]

    def test_a_snapshot_that_failed_is_not_taken_for_the_last_one(self, instance, monkeypatch):
        instance.watched_modules()
        monkeypatch.setitem(sys.modules, 42, json)  # no name of a module: the snapshot fails on it
        for _ in range(2):
            with pytest.raises(AttributeError):
                instance.watched_modules()


class TestPinned:
    def test_a_pinned_name_is_imported_once_watched_and_kept_only_when_real(self, tmp_path, monkeypatch):
        monkeypatch.setitem(sys.modules, 'ai._guard_probe_stand_in', types.ModuleType('ai._guard_probe_stand_in'))
        instance = guard.SysModulesGuard(
            watched={'azure'},
            expected={},
            option='probe',
            source='-',
            root=tmp_path,
            pinned=('json', 'ai._guard_probe_stand_in', '_guard_probe_not_installed'),
        )
        # Imported here: json is real and pinned; a stand-in already in place, and a name not installed, are not
        assert instance.pinned == {'json': json}
        # Every pinned name is watched, installed or not
        assert {'azure', 'json', 'ai._guard_probe_stand_in', '_guard_probe_not_installed'} <= instance.watched

    def test_the_packages_ai_guard_pins_nothing_and_watches_its_own_set(self, request):
        registered = request.config.pluginmanager.get_plugin('rocketride-sys-modules-guard')
        if registered is None:
            pytest.skip('the packages/ai guard is not registered in this session')
        assert registered.pinned == {}
        assert registered.watched == guard.WATCHED


#: The child session's conftest: one guard over the whole session directory, its expected leaks in EXPECTED
_CONFTEST = f"""
import sys
from pathlib import Path
sys.path.insert(0, {str(GUARD_DIR)!r})
import _sys_modules_guard as rules

EXPECTED = {{}}
GUARD = rules.SysModulesGuard(
    watched=rules.WATCHED, expected=EXPECTED, option='sys-modules-guard', source='the guard', root=Path(__file__).parent
)


def pytest_addoption(parser):
    GUARD.add_options(parser)


def pytest_configure(config):
    GUARD.register(config)
"""


def _run(tmp_path, files, *args, conftest=_CONFTEST, workers=0):
    """
    A pytest session over `files` with the guard registered, in a child process; returns (exit code, output).

    `conftest`: the session's conftest.py; `workers`: xdist workers (0: none).
    """
    (tmp_path / 'conftest.py').write_text(conftest, encoding='utf-8')
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(textwrap.dedent(text), encoding='utf-8')
    done = subprocess.run(
        [
            sys.executable,
            '-m',
            'pytest',
            str(tmp_path),
            '-q',
            *(['-n', str(workers)] if workers else ['-p', 'no:xdist']),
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


def test_a_parametrised_wider_fixture_finalized_during_the_next_tests_setup_is_judged_by_its_own_restore(tmp_path):
    """Pytest ends a parametrised instance in the next test's setup; a correct restore there is no leak."""
    code, out = _run(
        tmp_path,
        {
            'test_params.py': """
                import sys, types
                import pytest

                @pytest.fixture(scope='module', params=[1, 2])
                def maybe_stub(request):
                    if request.param == 1:
                        saved = sys.modules.get('httpx')
                        sys.modules['httpx'] = types.ModuleType('httpx')
                        yield
                        if saved is None:
                            del sys.modules['httpx']
                        else:
                            sys.modules['httpx'] = saved
                    else:
                        yield

                def test_uses_it(maybe_stub):
                    pass
            """,
        },
    )
    assert code == 0, out


def test_a_wider_fixtures_own_first_import_removed_at_its_end_is_no_leak(tmp_path):
    """A wider fixture's real first import is its own; removing it at its end restores what it found."""
    (tmp_path / 'gliner').mkdir()
    (tmp_path / 'gliner' / '__init__.py').write_text('', encoding='utf-8')
    code, out = _run(
        tmp_path,
        {
            'test_first_import.py': """
                import sys
                import pytest

                @pytest.fixture(scope='module')
                def imports_it():
                    import gliner  # noqa: F401
                    yield
                    del sys.modules['gliner']

                def test_one(imports_it):
                    pass

                def test_two(imports_it):
                    pass
            """,
        },
    )
    assert code == 0, out


def test_a_test_that_drops_a_wider_fixtures_stand_in_under_a_name_it_added_fails(tmp_path):
    """Every name a live wider fixture owns is checked, also one the test's snapshot did not have."""
    code, out = _run(
        tmp_path,
        {
            'test_drop_owned.py': """
                import sys, types
                import pytest

                STUB = types.ModuleType('azure.owned_probe')

                @pytest.fixture(scope='module')
                def stand_in():
                    sys.modules['azure.owned_probe'] = STUB
                    yield
                    sys.modules.pop('azure.owned_probe', None)

                def test_drops_it(stand_in):
                    del sys.modules['azure.owned_probe']

                def test_sees_it_again(stand_in):
                    assert sys.modules['azure.owned_probe'] is STUB
            """,
        },
    )
    assert code == 1, out
    summary = out.split('short test summary')[-1]
    assert 'ERROR test_drop_owned.py::test_drops_it' in summary
    assert 'test_sees_it_again' not in summary


def _package_dir(tmp_path, body=''):
    """A real (file-backed) watched package ``gliner`` in the child session's rootdir."""
    (tmp_path / 'gliner').mkdir()
    (tmp_path / 'gliner' / '__init__.py').write_text(textwrap.dedent(body), encoding='utf-8')


def test_a_parametrised_wider_fixture_that_does_not_put_its_stand_in_back_fails_the_next_test(tmp_path):
    """The negative: an instance ended during the next test's setup without its restore is that test's leak."""
    code, out = _run(
        tmp_path,
        {
            'test_params.py': """
                import sys, types
                import httpx  # noqa: F401  (loaded first, so the stand-in replaces it)
                import pytest

                @pytest.fixture(scope='module', params=[1, 2])
                def stand_in(request):
                    if request.param == 1:
                        sys.modules['httpx'] = types.ModuleType('httpx')
                    yield

                def test_uses_it(stand_in):
                    pass
            """,
        },
    )
    assert code == 1, out
    assert 'test_params.py::test_uses_it[2]: httpx: not put back by the wider fixture' in out


def test_a_test_that_re_imports_a_wider_fixtures_first_import_as_it_ends_it_fails(tmp_path):
    """A wider fixture's first real import left in place must be that same object when the fixture ends."""
    _package_dir(tmp_path)
    code, out = _run(
        tmp_path,
        {
            'test_reimport.py': """
                import sys
                import pytest

                @pytest.fixture(scope='module')
                def imports_it():
                    import gliner  # noqa: F401
                    yield

                def test_one(imports_it):
                    pass

                def test_two_re_imports_it(imports_it):
                    del sys.modules['gliner']
                    import gliner  # noqa: F401  (another module object)
            """,
        },
    )
    assert code == 1, out
    assert 'test_reimport.py::test_two_re_imports_it: gliner: not put back by the wider fixture' in out


def test_a_guard_failure_does_not_leave_a_record_that_hides_the_next_tests_leak(tmp_path):
    """The finalization records are cleared also when the guard fails a test."""
    _package_dir(tmp_path)
    code, out = _run(
        tmp_path,
        {
            'test_a_fails.py': """
                import sys, types
                import requests  # noqa: F401
                import pytest

                @pytest.fixture(scope='module')
                def imports_it():
                    import gliner  # noqa: F401
                    yield

                def test_leaks_and_ends_the_fixture(imports_it):
                    sys.modules['requests'] = types.ModuleType('requests')
            """,
            'test_b_drops.py': """
                import sys

                def test_drops_it():
                    del sys.modules['gliner']
            """,
        },
    )
    assert code == 1, out
    assert 'test_b_drops.py::test_drops_it: gliner: dropped' in out


def test_a_new_owner_after_an_instance_that_left_its_own_first_import_judges_by_its_own_find(tmp_path):
    """An ended instance that left its own first real import was satisfied: the next owner's restore of it is right."""
    _package_dir(tmp_path)
    code, out = _run(
        tmp_path,
        {
            'test_params.py': """
                import sys, types
                import pytest

                @pytest.fixture(scope='module', params=['real', 'stub'])
                def gliner_fixture(request):
                    if request.param == 'real':
                        import gliner  # noqa: F401  (its own first real import, left in place)
                        yield
                    else:
                        saved = sys.modules['gliner']
                        sys.modules['gliner'] = types.ModuleType('gliner')
                        yield
                        sys.modules['gliner'] = saved

                def test_uses_it(gliner_fixture):
                    pass

                def test_after(gliner_fixture):
                    pass
            """,
            'test_z_later.py': """
                import sys

                def test_the_real_module_is_still_there():
                    assert getattr(sys.modules.get('gliner'), '__file__', None)
            """,
        },
    )
    assert code == 0, out


def test_a_new_owner_of_a_name_carries_what_the_ended_instance_found(tmp_path):
    """An instance that left its stand-in, followed by one that restores what IT found, still ends in a leak caught."""
    code, out = _run(
        tmp_path,
        {
            'test_a_params.py': """
                import sys, types
                import httpx  # noqa: F401
                import pytest

                @pytest.fixture(scope='module', params=[1, 2])
                def stand_in(request):
                    if request.param == 1:
                        sys.modules['httpx'] = types.ModuleType('httpx')  # never put back
                        yield
                    else:
                        saved = sys.modules['httpx']
                        sys.modules['httpx'] = types.ModuleType('httpx')
                        yield
                        sys.modules['httpx'] = saved

                def test_uses_it(stand_in):
                    pass
            """,
            'test_b_after.py': """
                import sys

                def test_sees_the_real_module():
                    assert getattr(sys.modules['httpx'], '__file__', None)
            """,
        },
    )
    assert code == 1, out
    summary = out.split('short test summary')[-1]
    assert 'test_sees_the_real_module' not in summary
    assert 'httpx: not put back by the wider fixture' in out


def test_a_name_two_live_fixtures_own_is_judged_once_by_the_outer_owner(tmp_path):
    """An inner wider fixture that leaves its stand-in over an outer one's: one leak, the outer's object put back."""
    code, out = _run(
        tmp_path,
        {
            'test_a_nested.py': """
                import sys, types
                import pytest

                OUTER = types.ModuleType('httpx')

                @pytest.fixture(scope='session')
                def outer():
                    saved = sys.modules.get('httpx')
                    sys.modules['httpx'] = OUTER
                    yield
                    if saved is None:
                        del sys.modules['httpx']
                    else:
                        sys.modules['httpx'] = saved

                class TestInner:
                    @pytest.fixture(scope='class')
                    def inner(self, outer):
                        sys.modules['httpx'] = types.ModuleType('httpx')  # never put back
                        yield

                    def test_one(self, inner):
                        pass

                def test_sees_the_outer_stand_in(outer):
                    assert sys.modules['httpx'] is OUTER
            """,
        },
    )
    assert code == 1, out
    message = [
        line for line in out.splitlines() if 'sys.modules leak left by test_a_nested.py::TestInner::test_one' in line
    ]
    assert message and message[0].count('httpx:') == 1, out
    assert 'test_sees_the_outer_stand_in' not in out.split('short test summary')[-1]


def test_a_wider_fixtures_own_first_import_and_what_its_package_built_are_no_leak(tmp_path):
    """A fixture's first real import left in place, with the submodule its package built (as torch does), passes."""
    _package_dir(
        tmp_path,
        """
        import sys, types
        _built = types.ModuleType('gliner._built')
        _built.clear_cache = len
        sys.modules['gliner._built'] = _built
        """,
    )
    code, out = _run(
        tmp_path,
        {
            'test_built.py': """
                import pytest

                @pytest.fixture(scope='module')
                def imports_it():
                    import gliner  # noqa: F401
                    yield

                def test_one(imports_it):
                    pass

                def test_two(imports_it):
                    pass
            """,
        },
    )
    assert code == 0, out


def test_a_parametrised_instance_that_stands_in_a_child_the_ended_instance_first_imported_and_restores_it_passes(
    tmp_path,
):
    # The first instance first-imports a package with the submodule it builds; the next instance, set up as the first
    # ends, stands in that submodule and puts the real one back. The real submodule stays cached
    _package_dir(
        tmp_path,
        """
        import sys, types
        _ext = types.ModuleType('gliner._ext')
        sys.modules['gliner._ext'] = _ext
        """,
    )
    code, out = _run(
        tmp_path,
        {
            'test_a_handover.py': """
                import sys, types
                import pytest

                assert 'gliner' not in sys.modules

                @pytest.fixture(scope='module', params=['imports', 'stands_in'])
                def instance(request):
                    if request.param == 'imports':
                        import gliner  # noqa: F401  (its first import, with the submodule it builds)
                        yield
                    else:
                        real = sys.modules['gliner._ext']
                        sys.modules['gliner._ext'] = types.ModuleType('gliner._ext')
                        yield
                        sys.modules['gliner._ext'] = real

                def test_uses_it(instance):
                    pass
            """,
            'test_b_after.py': """
                import sys

                def test_the_real_child_is_still_cached():
                    assert sys.modules['gliner._ext'] is sys.modules['gliner']._ext
            """,
        },
    )
    assert code == 0, out


def test_a_wider_fixtures_hand_built_stand_in_under_its_own_first_import_is_a_leak(tmp_path):
    _package_dir(tmp_path)
    code, out = _run(
        tmp_path,
        {
            'test_built.py': """
                import sys, types
                import pytest

                @pytest.fixture(scope='module')
                def imports_it():
                    import gliner  # noqa: F401
                    sys.modules['gliner.fake'] = types.ModuleType('gliner.fake')  # never put back
                    yield

                def test_one(imports_it):
                    pass
            """,
        },
    )
    assert code == 1, out
    assert 'test_built.py::test_one: gliner.fake: not put back by the wider fixture' in out


def test_a_test_that_replaces_a_wider_fixtures_stand_in_under_a_name_it_added_fails(tmp_path):
    """The replace variant: a different object under a live fixture's name the test's snapshot did not have."""
    code, out = _run(
        tmp_path,
        {
            'test_replace_owned.py': """
                import sys, types
                import pytest

                STUB = types.ModuleType('azure.owned_probe')

                @pytest.fixture(scope='module')
                def stand_in():
                    sys.modules['azure.owned_probe'] = STUB
                    yield
                    sys.modules.pop('azure.owned_probe', None)

                def test_replaces_it(stand_in):
                    sys.modules['azure.owned_probe'] = types.ModuleType('azure.owned_probe')

                def test_sees_it_again(stand_in):
                    assert sys.modules['azure.owned_probe'] is STUB
            """,
        },
    )
    assert code == 1, out
    summary = out.split('short test summary')[-1]
    assert 'ERROR test_replace_owned.py::test_replaces_it' in summary
    assert 'test_sees_it_again' not in summary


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


_OWNED = {
    'test_owned.py': """
        import sys, types
        import requests  # loaded before the test runs

        def test_leaks():
            sys.modules['requests'] = types.ModuleType('requests')

        def test_sees_the_real_one():
            import requests
            assert getattr(requests, '__file__', None)
    """,
}


_CLEAN = 'def test_clean():\n    pass\n'


@pytest.mark.parametrize('workers', [0, 2])
def test_an_expected_leak_is_put_back_listed_and_not_failed(tmp_path, workers):
    conftest = _CONFTEST + "EXPECTED[('test_owned.py::test_leaks', 'requests')] = 'left for its owner'\n"
    code, out = _run(tmp_path, _OWNED, conftest=conftest, workers=workers)
    assert code == 0, out
    assert 'expected leaks (put back, not failed)' in out
    assert 'test_owned.py::test_leaks requests: left for its owner' in out


@pytest.mark.parametrize('workers', [0, 2])
def test_an_expected_entry_whose_tests_ran_without_its_leak_fails_the_session(tmp_path, workers):
    conftest = _CONFTEST + "EXPECTED[('test_clean.py', 'requests')] = 'fixed since'\n"
    code, out = _run(tmp_path, {'test_clean.py': _CLEAN}, conftest=conftest, workers=workers)
    assert code == 1, out
    assert 'expected leaks no longer left' in out


def test_an_expected_entry_whose_tests_did_not_run_is_not_judged(tmp_path):
    conftest = _CONFTEST + "EXPECTED[('test_elsewhere.py', 'requests')] = 'left for its owner'\n"
    code, out = _run(tmp_path, {'test_clean.py': _CLEAN}, conftest=conftest)
    assert code == 0, out


def test_each_guard_judges_only_the_tests_under_its_own_root(tmp_path):
    # Two trees in one session, as when packages/ai/tests and nodes/test run together: each test is judged once
    conftest = f"""
import sys
from pathlib import Path
sys.path.insert(0, {str(GUARD_DIR)!r})
import _sys_modules_guard as rules

HERE = Path(__file__).parent
A = rules.SysModulesGuard(watched=rules.WATCHED, expected={{}}, option='guard-a', source='-', root=HERE / 'a')
B = rules.SysModulesGuard(watched=rules.WATCHED, expected={{}}, option='guard-b', source='-', root=HERE / 'b')


def pytest_addoption(parser):
    A.add_options(parser)
    B.add_options(parser)


def pytest_configure(config):
    A.register(config)
    B.register(config)
"""
    leak = (
        "import sys, types\n\ndef test_leaks():\n    sys.modules['ai.left_here'] = types.ModuleType('ai.left_here')\n"
    )
    files = {'a/test_a.py': leak, 'b/test_b.py': leak, 'c/test_c.py': leak}
    log_a, log_b = tmp_path / 'a.jsonl', tmp_path / 'b.jsonl'
    args = ('--guard-a=report', f'--guard-a-log={log_a}', '--guard-b=report', f'--guard-b-log={log_b}')
    code, out = _run(tmp_path, files, *args, conftest=conftest)
    assert code == 0, out
    for log, nodeid in ((log_a, 'a/test_a.py::test_leaks'), (log_b, 'b/test_b.py::test_leaks')):
        records = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
        assert [r['nodeid'] for r in records] == [nodeid], out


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


def test_a_package_another_fixture_first_imported_does_not_vouch_for_a_child_this_one_added(tmp_path):
    # One fixture first-imports a real package (file-backed, written here); another adds a stand-in under it shaped
    # like a package-built child (named for its key, set as the parent's attribute). Both end in the same test: the
    # stand-in is no first import of the fixture that added it
    _package_dir(tmp_path)
    code, out = _run(
        tmp_path,
        {
            'test_two_owners.py': """
                import sys, types
                import pytest

                assert 'gliner' not in sys.modules

                @pytest.fixture(scope='module')
                def real_package():
                    import gliner

                    yield gliner

                @pytest.fixture(scope='module')
                def child_stand_in(real_package):
                    stub = types.ModuleType('gliner.probe')
                    real_package.probe = stub
                    sys.modules['gliner.probe'] = stub
                    yield stub

                def test_uses_them(child_stand_in):
                    pass
            """,
        },
    )
    assert code == 1, out
    assert 'gliner.probe: not put back by the wider fixture that stood it in' in out
