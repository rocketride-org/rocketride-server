"""
A process that checks survives ``matplotlib.ft2font``.

Since matplotlib 3.10 that module answers a name it does not know with a C++
exception, and the Linux engine aborts on it: Python asks the module for
``__path__`` each time a name is imported from it, and in some builds as soon as
the module is created. These tests stand in for the module with one whose
``__getattr__`` raises, check that a guarded process never reaches it, and check
that the run and a process of its own guard themselves before they install.
"""

from __future__ import annotations

import copy
import importlib
import importlib.abc
import importlib.machinery
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from contract_checks import cli, matplotlib_guard
from contract_checks.manifest import ImportRequirement
from contract_checks.runner import CheckResult, verify_import
from contract_checks.trees import Tree

_FT2FONT = 'matplotlib.ft2font'
_ABORT = 'the engine would abort here'
_STAND_INS = {'matplotlib', 'ccdrawlib'}
# A module that makes one name on demand, as a module with a ``__getattr__`` of its own does
_LAZY = (
    "def __getattr__(name):\n    if name == 'lazy':\n        return 'made on demand'\n    raise AttributeError(name)\n"
)
# What the child process of the last test exits with when the engine has no matplotlib
_NO_MATPLOTLIB = 77


def _abort(name):
    raise RuntimeError(_ABORT)


def _import_from(module: str, name: str):
    """``from <module> import <name>``, as the import statement does it."""
    return getattr(__import__(module, fromlist=[name]), name)


def _stand_ins_loaded() -> list[str]:
    return [name for name in sys.modules if name.split('.')[0] in _STAND_INS]


def _guarded() -> bool:
    return any(isinstance(finder, matplotlib_guard._Finder) for finder in sys.meta_path)


@pytest.fixture
def unguarded(tmp_path, monkeypatch):
    """
    A process with no guard and a stand-in ``matplotlib`` first on its import path.

    The stand-in's ``ft2font`` raises where the real one aborts the engine. The
    package and ``other``, a module beside it, each have a ``__getattr__`` of
    their own. Returns the package's folder.
    """
    monkeypatch.setattr(sys, 'meta_path', [f for f in sys.meta_path if not isinstance(f, matplotlib_guard._Finder)])
    for name in _stand_ins_loaded():
        monkeypatch.delitem(sys.modules, name)

    package = tmp_path / 'site' / 'matplotlib'
    package.mkdir(parents=True)
    (package / '__init__.py').write_text(_LAZY, encoding='utf-8')
    (package / 'ft2font.py').write_text(
        f'class FT2Font:\n    pass\n\n\ndef __getattr__(name):\n    raise RuntimeError({_ABORT!r})\n',
        encoding='utf-8',
    )
    (package / 'other.py').write_text(_LAZY, encoding='utf-8')
    monkeypatch.syspath_prepend(str(package.parent))
    yield package
    for name in _stand_ins_loaded():
        del sys.modules[name]


class _CompleteWhenCreated(importlib.abc.Loader):
    """Hands the module over complete, ``__getattr__`` included, before Python sets its attributes."""

    def create_module(self, spec):
        module = types.ModuleType(spec.name)
        module.FT2Font = type('FT2Font', (), {})
        module.__getattr__ = _abort
        return module

    def exec_module(self, module) -> None:
        pass


class _FindsItComplete(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname != _FT2FONT:
            return None
        return importlib.machinery.ModuleSpec(fullname, _CompleteWhenCreated())


def _hand_it_over_complete(monkeypatch) -> None:
    monkeypatch.setattr(sys, 'meta_path', [_FindsItComplete(), *sys.meta_path])


class _FindsNoSpecs:
    """
    An entry of ``sys.meta_path`` that has no ``find_spec``.

    Python before 3.12 asks such an entry's ``find_module``; later ones pass it over.
    """

    def find_module(self, fullname, path=None):
        return None


@pytest.fixture(params=['filled-as-it-runs', 'complete-when-created'])
def built(request, unguarded, monkeypatch):
    """
    Both ways the module is built.

    Of the versions tried, matplotlib 3.10.8 and 3.11.2 fill it as it runs, and
    3.10.0 and 3.10.3 hand it over complete.
    """
    if request.param == 'complete-when-created':
        _hand_it_over_complete(monkeypatch)
    return request.param


# --------------------------------------------------------------------------- #
# The guard
# --------------------------------------------------------------------------- #


def test_without_the_guard_a_module_filled_as_it_runs_fails_when_a_name_is_imported_from_it(unguarded):
    """The stand-in fails where the engine aborts: its import passes, a name imported from it does not."""
    importlib.import_module(_FT2FONT)

    with pytest.raises(RuntimeError, match=_ABORT):
        _import_from(_FT2FONT, 'FT2Font')


def test_without_the_guard_a_module_handed_over_complete_fails_as_soon_as_it_is_imported(unguarded, monkeypatch):
    """Python asks a new module for ``__path__`` before the module has run."""
    _hand_it_over_complete(monkeypatch)

    with pytest.raises(RuntimeError, match=_ABORT):
        importlib.import_module(_FT2FONT)


def test_a_guarded_process_imports_a_name_from_the_module(built):
    """Python answers for the names the module does not have, and the module keeps the names it has."""
    matplotlib_guard.install()

    font = _import_from(_FT2FONT, 'FT2Font')

    module = sys.modules[_FT2FONT]
    assert font is module.FT2Font
    assert not hasattr(module, 'no_such_name')


def test_the_guarded_module_is_loaded_through_the_loader_the_other_finders_give(unguarded):
    """The guard loads matplotlib's own file, and the module's loader answers as that loader does."""
    matplotlib_guard.install()

    module = importlib.import_module(_FT2FONT)

    assert Path(module.__file__) == unguarded / 'ft2font.py'
    assert module.__loader__.get_filename() == module.__file__
    assert copy.copy(module.__loader__).get_filename() == module.__file__


def test_a_name_the_module_lost_is_a_failed_row(unguarded):
    """The check asks the module for a name it may not have, and gets Python's answer."""
    matplotlib_guard.install()

    result = verify_import(ImportRequirement(module=_FT2FONT, symbols=('FT2Font', 'LostName')))

    assert not result.ok
    assert "symbol 'LostName' not found" in result.message


def test_the_package_and_a_module_beside_it_keep_their_own_getattr(unguarded):
    """The guard removes the function from one module only."""
    matplotlib_guard.install()
    importlib.import_module(_FT2FONT)

    assert importlib.import_module('matplotlib').lazy == 'made on demand'
    assert importlib.import_module('matplotlib.other').lazy == 'made on demand'


def test_a_matplotlib_without_the_module_reads_as_it_did(unguarded):
    """A guarded process gets the ordinary error for a module that is not there."""
    (unguarded / 'ft2font.py').unlink()
    importlib.invalidate_caches()
    matplotlib_guard.install()

    with pytest.raises(ModuleNotFoundError) as raised:
        importlib.import_module(_FT2FONT)
    assert raised.value.name == _FT2FONT


@pytest.mark.filterwarnings('ignore:.*falling back to find_module:ImportWarning')
def test_an_entry_of_meta_path_that_finds_no_specs_is_passed_over(unguarded, monkeypatch):
    """The guard passes over an entry of ``sys.meta_path`` that has no ``find_spec``."""
    monkeypatch.setattr(sys, 'meta_path', [_FindsNoSpecs(), *sys.meta_path])
    matplotlib_guard.install()

    assert _import_from(_FT2FONT, 'FT2Font') is sys.modules[_FT2FONT].FT2Font


def test_a_folder_in_the_module_s_place_is_imported_as_a_folder(unguarded):
    """A folder of that name gives a spec with no loader: the guard hands it on as it is."""
    (unguarded / 'ft2font.py').unlink()
    (unguarded / 'ft2font').mkdir()
    importlib.invalidate_caches()
    matplotlib_guard.install()

    module = importlib.import_module(_FT2FONT)

    assert list(module.__path__) == [str(unguarded / 'ft2font')]


def test_a_process_guarded_twice_still_imports_the_module(unguarded):
    """A second guard would ask the first, and the first the second, without end."""
    matplotlib_guard.install()
    matplotlib_guard.install()

    assert _import_from(_FT2FONT, 'FT2Font') is sys.modules[_FT2FONT].FT2Font


def test_a_module_loaded_before_the_guard_is_guarded_too(unguarded):
    """A plain import asks this module nothing, so it can be there already when the guard comes."""
    module = importlib.import_module(_FT2FONT)

    matplotlib_guard.install()

    assert not hasattr(module, 'no_such_name')
    assert _import_from(_FT2FONT, 'FT2Font') is module.FT2Font


# --------------------------------------------------------------------------- #
# The run and a process of its own guard themselves
# --------------------------------------------------------------------------- #


@pytest.fixture
def draw_node(unguarded, tmp_path, monkeypatch):
    """
    A scanned tree with one component whose library imports a name from ``matplotlib.ft2font``.

    Its check is the real one: it imports the library. The installs are left out,
    and each one notes whether the process was guarded by then. Returns the
    component's requirements file and those notes.
    """
    library = unguarded.parent / 'ccdrawlib'
    library.mkdir()
    (library / '__init__.py').write_text('from matplotlib.ft2font import FT2Font\n', encoding='utf-8')
    importlib.invalidate_caches()

    component = tmp_path / 'tree' / 'draw_node'
    component.mkdir(parents=True)
    (component / 'node.py').write_text('import ccdrawlib\n', encoding='utf-8')
    requirements = component / 'requirements.txt'
    requirements.write_text('ccdrawlib\n', encoding='utf-8')

    guarded_at_install: list[bool] = []

    def _install(*args, **kwargs) -> None:
        guarded_at_install.append(_guarded())

    monkeypatch.setattr(cli, 'SCANNED_TREES', [Tree(name='t', root=component.parent, internal_packages=frozenset())])
    monkeypatch.setattr(cli, 'ensure_constraints', _install)
    monkeypatch.setattr(cli, 'depends', _install)
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)
    # No pins, so the check of the installed version has nothing to compare
    monkeypatch.setattr(
        cli, 'verify_constraint_match', lambda package: CheckResult(ok=True, message='no pin', where=package)
    )
    return types.SimpleNamespace(requirements=requirements.resolve(), guarded_at_install=guarded_at_install)


@pytest.mark.parametrize('process', ['run', 'own-folder'])
def test_a_component_whose_library_imports_from_the_module_gets_its_row(draw_node, tmp_path, capsys, process):
    """The process guards itself before it installs or checks: the component gets its row, and the process ends as usual."""
    counts = tmp_path / 'counts.json'
    own = ['--own-folder', str(draw_node.requirements), '--counts-file', str(counts)] if process == 'own-folder' else []

    code = cli.main(['--verbose', *own])

    out = capsys.readouterr().out
    assert '[OK  ] t/draw_node/ccdrawlib' in out
    assert '[FAIL]' not in out
    assert code == 0
    assert draw_node.guarded_at_install and all(draw_node.guarded_at_install)
    if process == 'own-folder':
        assert json.loads(counts.read_text(encoding='utf-8')) == {'passed': 2, 'skipped': 0, 'failed': 0}
    else:
        assert '2 passed, 0 skipped, 0 failed (2 checks total)' in out


# --------------------------------------------------------------------------- #
# The real module
# --------------------------------------------------------------------------- #


def test_the_real_matplotlib_draws_text_in_a_guarded_engine(tmp_path):
    """
    With matplotlib installed, a guarded engine imports pyplot and draws text, which goes through ft2font.

    In a process of its own: on Linux the engine aborts here without the guard.
    On every OS the real module has lost its ``__getattr__`` by then.
    """
    png = tmp_path / 'text.png'
    script = '\n'.join(
        [
            'import importlib.util',
            'import sys',
            "if importlib.util.find_spec('matplotlib') is None:",
            f'    sys.exit({_NO_MATPLOTLIB})',
            f'sys.path.insert(0, {str(Path(matplotlib_guard.__file__).resolve().parents[1])!r})',
            'from contract_checks import matplotlib_guard',
            'matplotlib_guard.install()',
            'import matplotlib.pyplot as plt',
            'from matplotlib import ft2font',
            "assert '__getattr__' not in vars(ft2font)",
            'figure, axes = plt.subplots()',
            "axes.set_title('check-externals')",
            f'figure.savefig({str(png)!r})',
        ]
    )
    env = {**os.environ, 'MPLBACKEND': 'Agg', 'MPLCONFIGDIR': str(tmp_path / 'mplconfig')}

    done = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=300, env=env)

    if done.returncode == _NO_MATPLOTLIB:
        pytest.skip("matplotlib is not installed in the engine's packages")
    assert done.returncode == 0, done.stderr[-2000:]
    assert png.read_bytes().startswith(b'\x89PNG')
