"""
A file that does not resolve under the engine's versions is checked in a process of its own.

The engine gives a process a folder of its own, first on its import path, when
a file it installs needs other versions of the engine's packages. The run that
checks every component must not get that folder: every component checked after
it would read the folder's versions. These tests stand in for the engine's
``depends`` module and for the process the run starts, and check that the run
keeps the engine's versions, hands such a file to a process of its own, and adds
that process's counts to its own.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import replace
from pathlib import Path

import pytest

from contract_checks import cli, engine_env
from contract_checks.engine_env import DoesNotResolve
from contract_checks.trees import REPO_ROOT, SCANNED_TREES, FromPyproject, Tree

_NO_SOLUTION = (
    'Failed to compile constraints: crewai==1.15.52 ... we can conclude that your requirements are unsatisfiable.'
)
#: An install after a good compile can carry uv's verdict too, in its text and in its cause; it is no refusal
_INSTALL_NO_SOLUTION = 'Dependency resolution failed: ... we can conclude that your requirements are unsatisfiable.'
#: The engine's compile from the wheel cache alone found no versions, the one again with the network reached no
#: index; the engine keeps both verdicts, the last compile's first
_NO_INDEX_AFTER_CACHE = (
    'Failed to compile constraints: Request failed after 3 retries | '
    'from the wheel cache alone: ... we can conclude that your requirements are unsatisfiable.'
)
#: The same two compiles, where the one with the network found no versions
_NO_SOLUTION_AFTER_CACHE = (
    'Failed to compile constraints: ... we can conclude that your requirements are unsatisfiable. | '
    'from the wheel cache alone: ... crewai was not found in the cache'
)


class _FakeEngineDepends:
    """Stand-in for the engine's ``depends`` module: compiles, installs, and gives a process a folder as it does."""

    class InputsUnsettled(RuntimeError):
        """The engine's error for files that changed while they were compiled."""

    def __init__(
        self,
        tmp_path: Path,
        unresolved=(),
        engine_set_fails=False,
        unsettled=(),
        fetch_fails=(),
        install_fails=(),
        install_error='Failed to install requirements: no network',
        compile_errors=None,
        named_conflicts=None,
    ):
        """Name the files that do not resolve, whose compile meets changing inputs or no index, or whose install fails."""
        self.install_error = install_error
        # A file whose compile fails with these words while the process has no folder of its own
        self.compile_errors = {str(p): words for p, words in (compile_errors or {}).items()}
        # A file whose failed compile the engine names the node for, from a probe with these words
        self.named_conflicts = {str(p): words for p, words in (named_conflicts or {}).items()}
        self.unresolved = {str(p) for p in unresolved}
        self.unsettled = {str(p) for p in unsettled}
        self.fetch_fails = {str(p) for p in fetch_fails}
        self.install_fails = {str(p) for p in install_fails}
        self.engine_set_fails = engine_set_fails
        self.compiled: list = []
        self.calls: list[tuple[str, bool]] = []
        self.installed: list[str] = []
        self.own_folder = False
        self.engine_pins = tmp_path / 'engine-constraints.txt'
        self.engine_pins.write_text('httpx==0.29.0\njson5==0.17.3\n', encoding='utf-8')
        self.moved_pins = tmp_path / 'own-constraints.txt'
        self.moved_pins.write_text('httpx==0.28.1\njson5==0.10.0\n', encoding='utf-8')

    def ensure_constraints(self, requirements=None):
        """
        Compile the engine's own set, with ``requirements`` when given, as the engine does.

        A file that does not resolve under the engine's versions resolves with
        them in a process that has a folder of its own, and moves their pins.
        """
        self.compiled.append(requirements)
        if self.engine_set_fails:
            raise RuntimeError(f"Failed to compile constraints: the engine's own set: {_NO_SOLUTION}")
        if requirements in self.unsettled:
            raise self.InputsUnsettled('Failed to compile constraints: a file went away')
        if requirements in self.fetch_fails:
            raise RuntimeError('Failed to compile constraints: Request failed after 3 retries')
        if requirements in self.unresolved and not self.own_folder:
            raise RuntimeError(_NO_SOLUTION)
        if requirements in self.compile_errors and not self.own_folder:
            failure = RuntimeError(self.compile_errors[requirements])
            if requirements in self.named_conflicts:
                probe = self.named_conflicts[requirements]
                raise RuntimeError(f'own_node cannot be installed with the engine: {probe}') from failure
            raise failure
        return str(self.moved_pins if requirements and self.own_folder else self.engine_pins)

    def depends(self, requirements, shared=False):
        """Install a file as the engine does: one that does not resolve gets the process a folder, unless shared."""
        self.calls.append((requirements, shared))
        try:
            self.ensure_constraints(requirements)
        except self.InputsUnsettled:
            raise
        except RuntimeError as e:
            if shared:
                raise RuntimeError(
                    f"{requirements} cannot be installed into the engine's packages: "
                    f"it does not resolve under the engine's versions. {e}"
                ) from e
            self.own_folder = True
            self.ensure_constraints(requirements)
        if requirements in self.install_fails:
            raise RuntimeError(self.install_error) from RuntimeError(self.install_error)
        self.installed.append(requirements)


@pytest.fixture
def requirements_file(tmp_path):
    """A requirements file on disk (the wrappers install only files that exist)."""
    path = tmp_path / 'requirements.txt'
    path.write_text('crewai>=1.14.1,<2\n', encoding='utf-8')
    return path


@pytest.fixture
def fresh_constraints(monkeypatch):
    """Read the constraints from the engine's own set, with an empty cache before and after the test."""
    monkeypatch.setattr(engine_env, '_constraints_of', None)
    engine_env.read_constraints.cache_clear()
    yield
    engine_env.read_constraints.cache_clear()


def _engine(monkeypatch, fake: _FakeEngineDepends) -> _FakeEngineDepends:
    """Make the wrappers talk to ``fake`` as they would to the engine's module."""
    monkeypatch.setattr(engine_env, '_try_import_engine_depends', lambda: fake)
    return fake


# --------------------------------------------------------------------------- #
# engine_env: into the engine's packages, or refused
# --------------------------------------------------------------------------- #


def test_the_stand_in_has_the_shape_of_the_engines_depends_module():
    """What the wrappers call exists in the engine's module (the self-tests run in the engine)."""
    real = pytest.importorskip('depends')

    assert 'shared' in inspect.signature(real.depends).parameters
    assert len(inspect.signature(real.ensure_constraints).parameters) == 1
    assert issubclass(real.InputsUnsettled, RuntimeError)


def test_the_engine_refuses_a_file_in_the_words_the_classification_reads():
    """The classification keys on the engine's sentence: a rewording of depends.py fails here, not in a red run."""
    source = (REPO_ROOT / 'packages' / 'rocketlib' / 'lib' / 'depends.py').read_text(encoding='utf-8')

    assert engine_env._REFUSED in source
    # The last compile's verdict first, then the wheel cache's after these words
    assert f"_FROM_CACHE_ALONE = '{engine_env._FROM_CACHE_ALONE}'" in source
    assert "tail = f'{tail} | {_FROM_CACHE_ALONE}{offline_tail}'" in source
    # A conflict that names the node is raised from the failed compile, whose verdict stays the last cause
    assert 'raise RequirementsConflict(conflict) from failure' in source


def test_depends_refuses_a_file_that_does_not_resolve_and_gets_no_folder(monkeypatch, tmp_path, requirements_file):
    """The engine refuses the file instead of giving this process a folder of its own; the reason is the resolver's."""
    fake = _engine(monkeypatch, _FakeEngineDepends(tmp_path, unresolved=[requirements_file]))

    with pytest.raises(DoesNotResolve, match='^Failed to compile constraints: .*unsatisfiable'):
        engine_env.depends(str(requirements_file))

    assert fake.calls == [(str(requirements_file), True)]
    assert fake.installed == []
    assert not fake.own_folder


def test_depends_refuses_a_file_whose_compile_with_the_network_finds_no_versions(
    monkeypatch, tmp_path, requirements_file
):
    """The verdict is the last compile's: the one with the network found no versions, whatever the cache said."""
    fake = _engine(
        monkeypatch, _FakeEngineDepends(tmp_path, compile_errors={requirements_file: _NO_SOLUTION_AFTER_CACHE})
    )

    with pytest.raises(DoesNotResolve, match='not found in the cache'):
        engine_env.depends(str(requirements_file))

    assert fake.installed == []
    assert not fake.own_folder


@pytest.mark.parametrize(
    'compiled, probed, refused',
    [
        (_NO_SOLUTION, 'Failed to compile constraints: Request failed after 3 retries', True),
        ('Failed to compile constraints: Request failed after 3 retries', _NO_SOLUTION, False),
    ],
    ids=['compile-finds-no-versions', 'compile-reaches-no-index'],
)
def test_depends_routes_by_the_refused_compile_not_the_probe_that_names_the_node(
    monkeypatch, tmp_path, requirements_file, compiled, probed, refused
):
    """A conflict that names the node carries a probe's verdict: the compile's own decides, the message keeps both."""
    fake = _engine(
        monkeypatch,
        _FakeEngineDepends(
            tmp_path, compile_errors={requirements_file: compiled}, named_conflicts={requirements_file: probed}
        ),
    )

    with pytest.raises(RuntimeError, match='own_node cannot be installed with the engine') as caught:
        engine_env.depends(str(requirements_file))

    assert isinstance(caught.value, DoesNotResolve) is refused
    assert fake.installed == []
    assert not fake.own_folder


def test_depends_installs_a_file_that_resolves_into_the_engines_packages(monkeypatch, tmp_path, requirements_file):
    """A file that resolves is installed as the builder installs a test run's packages, with one compile."""
    fake = _engine(monkeypatch, _FakeEngineDepends(tmp_path))

    engine_env.depends(str(requirements_file))

    assert fake.calls == [(str(requirements_file), True)]
    assert fake.installed == [str(requirements_file)]
    assert fake.compiled == [str(requirements_file)]


@pytest.mark.parametrize(
    'failure, raised',
    [
        ('engine_set_fails', "engine's own set"),
        ('unsettled', 'a file went away'),
        ('fetch_fails', 'Request failed'),
        ('no_index_after_cache', 'Request failed'),
        ('install_fails', 'no network'),
        ('install_finds_no_versions', 'Dependency resolution failed'),
    ],
)
def test_depends_raises_every_other_failure_as_an_install_failure(
    monkeypatch, tmp_path, requirements_file, failure, raised
):
    """
    Only the engine's refusal with the resolver's verdict on this file sends it to a process of its own.

    No file resolves when the engine's own set does not compile; files that
    kept changing, a compile that cannot reach the index (also after one from
    the wheel cache alone found no versions), and an install after a good
    compile, even one whose resolution finds no versions, fail the same in
    any process.
    """
    options = {
        'engine_set_fails': {'engine_set_fails': True},
        'no_index_after_cache': {'compile_errors': {requirements_file: _NO_INDEX_AFTER_CACHE}},
        'install_finds_no_versions': {'install_fails': [requirements_file], 'install_error': _INSTALL_NO_SOLUTION},
    }.get(failure, {failure: [requirements_file]})
    fake = _engine(monkeypatch, _FakeEngineDepends(tmp_path, **options))

    with pytest.raises(RuntimeError, match=raised) as caught:
        engine_env.depends(str(requirements_file))

    assert not isinstance(caught.value, DoesNotResolve)
    assert fake.installed == []
    assert not fake.own_folder


def test_depends_not_shared_lets_the_engine_give_the_process_a_folder(monkeypatch, tmp_path, requirements_file):
    """A process of its own installs the file as any process with no folder does."""
    fake = _engine(monkeypatch, _FakeEngineDepends(tmp_path, unresolved=[requirements_file]))

    engine_env.depends(str(requirements_file), shared=False)

    assert fake.calls == [(str(requirements_file), False)]
    assert fake.own_folder
    assert fake.installed == [str(requirements_file)]


def test_read_constraints_reads_the_resolve_this_process_installed(
    monkeypatch, tmp_path, requirements_file, fresh_constraints
):
    """In a process of its own, after use_constraints_of, the pins are the ones its folder holds."""
    _engine(monkeypatch, _FakeEngineDepends(tmp_path, unresolved=[requirements_file]))
    assert engine_env.read_constraints()['httpx'] == '0.29.0'

    engine_env.depends(str(requirements_file), shared=False)
    engine_env.use_constraints_of(str(requirements_file))

    assert engine_env.read_constraints()['httpx'] == '0.28.1'


def test_a_file_installed_into_the_engines_packages_keeps_the_engines_pins(
    monkeypatch, tmp_path, requirements_file, fresh_constraints
):
    """The run's own checks read the engine's versions, whatever it installed."""
    _engine(monkeypatch, _FakeEngineDepends(tmp_path))

    engine_env.depends(str(requirements_file))

    assert engine_env.read_constraints()['httpx'] == '0.29.0'


# --------------------------------------------------------------------------- #
# cli: the run and the process of its own
# --------------------------------------------------------------------------- #


@pytest.fixture
def two_components(tmp_path, monkeypatch):
    """
    A scanned tree with two components that import the same installed package.

    ``ok_node`` resolves under the engine's versions; ``own_node`` does not.
    The package is importable (find_spec finds it) and every check of it passes.
    """
    site = tmp_path / 'site'
    (site / 'ccownfolderpkg').mkdir(parents=True)
    (site / 'ccownfolderpkg' / '__init__.py').write_text('', encoding='utf-8')
    monkeypatch.syspath_prepend(str(site))

    root = tmp_path / 'tree'
    files = {}
    for name in ('ok_node', 'own_node'):
        component = root / name
        component.mkdir(parents=True)
        (component / 'node.py').write_text('import ccownfolderpkg\n', encoding='utf-8')
        files[name] = component / 'requirements.txt'
        files[name].write_text('ccownfolderpkg\n', encoding='utf-8')

    tree = Tree(name='t', root=root, internal_packages=frozenset())
    monkeypatch.setattr(cli, 'SCANNED_TREES', [tree])
    monkeypatch.setattr(cli, 'ensure_constraints', lambda *args: None)
    monkeypatch.setattr(cli, '_checks_for_package', lambda contract, package: iter([('ok', package, 'checked')]))
    return {name: path.resolve() for name, path in files.items()}


def _refuse(files):
    """A cli.depends that refuses ``files`` as the engine would and records the rest."""
    installed = []

    def fake(path: str, shared: bool = True) -> None:
        if Path(path) in files:
            raise DoesNotResolve('Failed to compile constraints: requirements are unsatisfiable')
        installed.append(Path(path))

    return fake, installed


def test_install_loop_hands_back_the_files_that_need_their_own_folder(two_components, monkeypatch, capsys):
    """The run installs the other files and names the refused one on stdout, not as an install failure."""
    fake, installed = _refuse({two_components['own_node']})
    monkeypatch.setattr(cli, 'depends', fake)

    unresolved = cli._install_all_requirements(cli.SCANNED_TREES, install_all=False, verbose=False)

    own = two_components['own_node']
    # Each with the digest of the bytes the engine refused, for its process of its own
    assert unresolved == {own: hashlib.sha256(own.read_bytes()).hexdigest()}
    assert installed == [two_components['ok_node']]
    out, err = capsys.readouterr()
    assert f'[own-folder] {two_components["own_node"]}: ' in out
    assert 'unsatisfiable' in out
    assert '[install-failed]' not in err


def test_run_checks_a_refused_file_in_a_process_of_its_own_and_adds_its_counts(two_components, monkeypatch, capsys):
    """
    The run checks only the components it installed; the refused file's process checks the rest.

    The process gets the run's own arguments, then ``--own-folder`` and the file
    that names where its counts go. Its counts are added to the run's summary.
    """
    fake, _ = _refuse({two_components['own_node']})
    monkeypatch.setattr(cli, 'depends', fake)
    started = []

    def fake_run(command, check):
        assert check is False
        started.append(command)
        components = Path(command[command.index('--components-file') + 1])
        assert json.loads(components.read_text(encoding='utf-8')) == _handed({'t/own_node': ['ccownfolderpkg']})
        counts = Path(command[command.index('--counts-file') + 1])
        counts.write_text(json.dumps({'passed': 3, 'skipped': 1, 'failed': 1}), encoding='utf-8')
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(cli.subprocess, 'run', fake_run)

    code = cli.main(['--verbose', '--pattern=t/'])

    out = capsys.readouterr().out
    assert '[OK  ] t/ok_node/ccownfolderpkg' in out
    assert 't/own_node/' not in out
    assert len(started) == 1
    command = started[0]
    assert command[0] == sys.executable
    assert Path(command[1]) == cli._ENTRY_SCRIPT and cli._ENTRY_SCRIPT.is_file()
    assert command[2:4] == ['--verbose', '--pattern=t/']
    assert command[command.index('--own-folder') + 1] == str(two_components['own_node'])
    refused = hashlib.sha256(two_components['own_node'].read_bytes()).hexdigest()
    assert command[command.index('--refused-digest') + 1] == refused
    # 1 check of its own, and the other process's 3 passed, 1 skipped, 1 failed
    assert '4 passed, 1 skipped, 1 failed (6 checks total)' in out
    assert code == 1


@pytest.mark.parametrize(
    'returncode, counts, ending',
    [
        (-6, None, 'ended with code -6'),
        (-11, '{"passed": 3, "skipped": 0, "failed": 0}', 'ended with code -11'),
        (1, None, 'ended with code 1 without counts'),
        (0, None, 'ended with code 0 without counts'),
        (1, '{"passed": 3', 'ended with code 1 without counts'),
    ],
)
def test_a_process_of_its_own_without_counts_it_wrote_is_one_failure(
    two_components, monkeypatch, capsys, returncode, counts, ending
):
    """An abort, a crash after the counts, or counts that cannot be read: a failure row of the run, not its end."""
    fake, _ = _refuse({two_components['own_node']})
    monkeypatch.setattr(cli, 'depends', fake)

    def fake_run(command, check):
        if counts is not None:
            Path(command[command.index('--counts-file') + 1]).write_text(counts, encoding='utf-8')
        return subprocess.CompletedProcess(command, returncode)

    monkeypatch.setattr(cli.subprocess, 'run', fake_run)

    code = cli.main([])

    out = capsys.readouterr().out
    assert f'[FAIL] {two_components["own_node"]}: the process that checks it in its own folder {ending}\n' in out
    assert '1 passed, 0 skipped, 1 failed (2 checks total)' in out
    assert code == 1


@pytest.mark.parametrize('where', ['process', 'folder'])
def test_a_process_of_its_own_that_cannot_be_started_is_one_failure_and_the_run_goes_on(
    two_components, monkeypatch, capsys, where
):
    """The system refusing the process, or its folder, fails that file's row; the next file's process still runs."""
    fake, _ = _refuse({two_components['ok_node'], two_components['own_node']})
    monkeypatch.setattr(cli, 'depends', fake)
    started = []

    def fake_run(command, check):
        started.append(command[command.index('--own-folder') + 1])
        if where == 'process' and len(started) == 1:
            raise PermissionError(13, 'Permission denied')
        Path(command[command.index('--counts-file') + 1]).write_text(
            '{"passed": 1, "skipped": 0, "failed": 0}', encoding='utf-8'
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(cli.subprocess, 'run', fake_run)
    folders = []
    real_folder = tempfile.TemporaryDirectory

    def folder_once_refused(*args, **kwargs):
        folders.append(args)
        if where == 'folder' and len(folders) == 1:
            raise OSError(28, 'No space left on device')
        return real_folder(*args, **kwargs)

    monkeypatch.setattr(cli.tempfile, 'TemporaryDirectory', folder_once_refused)

    code = cli.main([])

    out = capsys.readouterr().out
    error = 'PermissionError: [Errno 13] Permission denied' if where == 'process' else 'OSError: [Errno 28] No space'
    first = two_components['ok_node']
    assert f'[FAIL] {first}: the process that checks it in its own folder could not be started: {error}' in out
    assert started[-1] == str(two_components['own_node'])
    assert '1 passed, 0 skipped, 1 failed (2 checks total)' in out
    assert code == 1


def test_own_folder_process_checks_only_its_files_components_against_its_resolve(
    two_components, monkeypatch, tmp_path, capsys
):
    """
    The process of its own installs its file as a process with no folder does and checks only its components.

    It reads the pins of its own resolve and writes its counts instead of a summary.
    """

    def never(*args):
        raise AssertionError('the process of its own compiles nothing else')

    installed, pins_of = [], []
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: installed.append((path, shared)))
    monkeypatch.setattr(cli, 'ensure_constraints', never)
    monkeypatch.setattr(cli, 'use_constraints_of', pins_of.append)
    counts = tmp_path / 'counts.json'

    code = cli.main(['--verbose', '--own-folder', str(two_components['own_node']), '--counts-file', str(counts)])

    out = capsys.readouterr().out
    assert '[OK  ] t/own_node/ccownfolderpkg' in out
    assert 't/ok_node/' not in out
    assert 'checks total' not in out
    assert json.loads(counts.read_text(encoding='utf-8')) == {'passed': 1, 'skipped': 0, 'failed': 0}
    assert installed == [(str(two_components['own_node']), False)]
    assert pins_of == [str(two_components['own_node'])]
    assert code == 0


@pytest.mark.parametrize(
    'strict, row, counts, exit_code',
    [
        ([], '[SKIP] t/own_node/ccownfolderpkg', {'passed': 0, 'skipped': 1, 'failed': 0}, 0),
        (['--fail-on-missing'], '[FAIL] t/own_node/ccownfolderpkg', {'passed': 0, 'skipped': 0, 'failed': 1}, 1),
    ],
)
def test_own_folder_process_that_cannot_install_its_file_reports_its_packages_as_not_installed(
    two_components, monkeypatch, tmp_path, capsys, strict, row, counts, exit_code
):
    """
    An install failure there is an ``[install-failed]`` row, and its packages are not installed: none is checked.

    Each is a skip, or a failure with ``--fail-on-missing``, as a package the
    run finds missing; an importable copy left from elsewhere changes nothing.
    """

    def no_network(path: str, shared: bool = True) -> None:
        raise RuntimeError('no network')

    monkeypatch.setattr(cli, 'depends', no_network)
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)
    counts_file = tmp_path / 'counts.json'

    code = cli.main(
        ['--verbose', *strict, '--own-folder', str(two_components['own_node']), '--counts-file', str(counts_file)]
    )

    out, err = capsys.readouterr()
    assert f'[install-failed] {two_components["own_node"]}: RuntimeError: no network' in err
    assert f'{row}: ccownfolderpkg: its requirements file could not be installed' in out
    assert json.loads(counts_file.read_text(encoding='utf-8')) == counts
    assert code == exit_code


@pytest.mark.parametrize('change', ['went-away', 'changed'])
def test_own_folder_process_whose_file_changes_during_its_install_reports_its_packages_as_not_installed(
    two_components, monkeypatch, tmp_path, capsys, change
):
    """
    A file that goes away or changes while it installs is an ``[install-failed]`` row: none of its packages is checked.

    The engine skips a file it cannot find, so a finished install says nothing on its own about what was installed.
    """
    own = two_components['own_node']
    constrained: list[str] = []

    def fake(path: str, shared: bool = True) -> None:
        if change == 'went-away':
            own.unlink()
        else:
            own.write_text('ccownfolderpkg==2.0\n', encoding='utf-8')

    monkeypatch.setattr(cli, 'depends', fake)
    monkeypatch.setattr(cli, 'use_constraints_of', constrained.append)
    counts_file = tmp_path / 'counts.json'

    code = cli.main(['--verbose', '--own-folder', str(own), '--counts-file', str(counts_file)])

    out, err = capsys.readouterr()
    assert f'[install-failed] {own}: RuntimeError: the file changed or went away during its install' in err
    assert '[SKIP] t/own_node/ccownfolderpkg: ccownfolderpkg: its requirements file could not be installed' in out
    assert json.loads(counts_file.read_text(encoding='utf-8')) == {'passed': 0, 'skipped': 1, 'failed': 0}
    assert constrained == []
    assert code == 0


def _marked_disable_once_read(path: Path, marks: list[Path]):
    """A requirements_file_disabled that finds no marker, and puts one in the file just after it read it."""

    def disabled(read: Path, content=None):
        if read == path:
            marks.append(read)
            path.write_text(path.read_text(encoding='utf-8') + '# contract-check: disable\n', encoding='utf-8')
        return False, None

    return disabled


#: Each marker, the reader that judges it, and the row a run prints for a file that carries it
_MARKERS = [
    pytest.param('disable', 'requirements_file_disabled', '[disable]', id='disable'),
    pytest.param('skip-install', 'requirements_file_skipped', '[skip-install]', id='skip-install'),
]


def _marked_before_its_check(path: Path, marker: str, reader: str):
    """The real marker reader, once ``marker`` was written into the file the run read already."""
    real = getattr(engine_env, reader)

    def judged(read: Path, content=None):
        if read == path and f'# contract-check: {marker}' not in path.read_text(encoding='utf-8'):
            path.write_text(path.read_text(encoding='utf-8') + f'# contract-check: {marker}\n', encoding='utf-8')
        return real(read, content)

    return judged


@pytest.mark.parametrize('marker, reader, row', _MARKERS)
def test_own_folder_process_judges_the_markers_of_the_file_as_it_read_it(
    two_components, monkeypatch, tmp_path, capsys, marker, reader, row
):
    """A marker written after the process read its file takes effect on the next run, not at this one's install."""
    own = two_components['own_node']
    monkeypatch.setattr(cli, reader, _marked_before_its_check(own, marker, reader))
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: None)
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)
    counts_file = tmp_path / 'counts.json'

    code = cli.main(['--own-folder', str(own), '--counts-file', str(counts_file)])

    err = capsys.readouterr().err
    assert 'is marked not to be installed' not in err
    assert f'[install-failed] {own}: RuntimeError: the file changed or went away during its install' in err
    assert json.loads(counts_file.read_text(encoding='utf-8')) == {'passed': 0, 'skipped': 1, 'failed': 0}
    assert code == 0


@pytest.mark.parametrize('since', ['unchanged', 'changed', 'marked'])
def test_own_folder_process_installs_only_the_file_the_engine_refused_in_its_run(
    two_components, monkeypatch, tmp_path, capsys, since
):
    """
    A file changed after its run's refusal is not installed, nor its markers judged: it could resolve, into shared packages.

    With the digest of the refused bytes the process installs the file only while it holds them.
    """
    own = two_components['own_node']
    refused = hashlib.sha256(own.read_bytes()).hexdigest()
    if since == 'changed':
        own.write_text('ccownfolderpkg==2.0\n', encoding='utf-8')
    elif since == 'marked':
        own.write_text('ccownfolderpkg  # contract-check: disable\n', encoding='utf-8')
    installed = []
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: installed.append((path, shared)))
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)
    counts_file = tmp_path / 'counts.json'

    code = cli.main(['--own-folder', str(own), '--counts-file', str(counts_file), '--refused-digest', refused])

    err = capsys.readouterr().err
    counts = json.loads(counts_file.read_text(encoding='utf-8'))
    if since == 'unchanged':
        assert installed == [(str(own), False)]
        assert counts == {'passed': 1, 'skipped': 0, 'failed': 0}
    else:
        assert installed == []
        assert 'is marked not to be installed' not in err
        assert (
            f'[install-failed] {own}: RuntimeError: the file changed after the engine refused it in the run '
            'that handed it on'
        ) in err
        assert counts == {'passed': 0, 'skipped': 1, 'failed': 0}
    assert code == 0


def test_own_folder_process_installs_its_file_as_it_read_it_before_the_markers(
    two_components, monkeypatch, tmp_path, capsys
):
    """The file gains a ``disable`` marker after the process judged the markers: it is not installed as admitted."""
    own = two_components['own_node']
    marks = []
    monkeypatch.setattr(cli, 'requirements_file_disabled', _marked_disable_once_read(own, marks))
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: None)
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)
    counts_file = tmp_path / 'counts.json'

    code = cli.main(['--own-folder', str(own), '--counts-file', str(counts_file)])

    assert marks == [own]
    assert f'[install-failed] {own}: RuntimeError: the file changed or went away during its install' in (
        capsys.readouterr().err
    )
    assert json.loads(counts_file.read_text(encoding='utf-8')) == {'passed': 0, 'skipped': 1, 'failed': 0}
    assert code == 0


@pytest.mark.parametrize(
    'given, refusal',
    [
        ('missing', 'error: requirements file not found: '),
        ('no_install', 'error: --own-folder installs its file; it cannot be combined with --no-install'),
        ('disable', 'is marked not to be installed'),
        ('skip_install', 'is marked not to be installed'),
        ('outside_tree', 'is not a requirements file the run installs (see --tree)'),
        ('other_name', 'is not a requirements file the run installs (see --tree)'),
    ],
)
def test_own_folder_refuses_a_file_it_cannot_install_before_installing_anything(
    two_components, monkeypatch, tmp_path, capsys, given, refusal
):
    """A file that is not there, ``--no-install`` beside it, or a file the run never installs: refused, before any install."""
    installed = []
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: installed.append(path))
    file = two_components['own_node']
    if given == 'missing':
        file = file.with_name('requirement.txt')
    elif given in ('outside_tree', 'other_name'):
        file = tmp_path / 'requirements.txt' if given == 'outside_tree' else file.with_name('deps.txt')
        file.write_text('ccownfolderpkg\n', encoding='utf-8')
    elif given in ('disable', 'skip_install'):
        marker = 'disable' if given == 'disable' else 'skip-install'
        file.write_text(f'ccownfolderpkg  # contract-check: {marker}\n', encoding='utf-8')
    extra = ['--no-install'] if given == 'no_install' else []

    code = cli.main([*extra, '--own-folder', str(file), '--counts-file', str(tmp_path / 'counts.json')])

    assert refusal in capsys.readouterr().err
    assert installed == []
    assert not (tmp_path / 'counts.json').exists()
    assert code == 2


def test_own_folder_installs_a_skip_install_file_with_install_all(two_components, monkeypatch, tmp_path):
    """``--install-all`` lets the run install such a file, and hands it on with the same arguments."""
    installed = []
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: installed.append(path))
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)
    file = two_components['own_node']
    file.write_text('ccownfolderpkg  # contract-check: skip-install\n', encoding='utf-8')

    code = cli.main(['--install-all', '--own-folder', str(file), '--counts-file', str(tmp_path / 'counts.json')])

    assert installed == [str(file)]
    assert code == 0


def test_own_folder_takes_a_file_the_run_finds_through_a_requirements_link(two_components, monkeypatch, tmp_path):
    """A ``requirements.txt`` link to another name is found by the run, and handed on as its target: taken."""
    link = two_components['own_node']
    target = link.with_name('deps.txt')
    target.write_text('ccownfolderpkg\n', encoding='utf-8')
    link.unlink()
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip('this system cannot make a symbolic link')
    installed = []
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: installed.append(path))
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)

    code = cli.main(['--own-folder', str(target.resolve()), '--counts-file', str(tmp_path / 'counts.json')])

    assert installed == [str(target.resolve())]
    assert code == 0


def test_run_hands_its_requirements_selection_to_the_process_of_its_own(two_components, monkeypatch, tmp_path):
    """The process gets the modules this run's ``--requirements`` selected, not the files to map again."""
    selection = tmp_path / 'selection.txt'
    selection.write_text('ccownfolderpkg\n', encoding='utf-8')
    monkeypatch.setattr(cli, 'resolve_distributions_to_modules', lambda distributions: {'ccownfolderpkg'})
    fake, _ = _refuse({two_components['own_node']})
    monkeypatch.setattr(cli, 'depends', fake)
    handed = []

    def fake_run(command, check):
        handed.append(json.loads(Path(command[command.index('--modules-file') + 1]).read_text(encoding='utf-8')))
        Path(command[command.index('--counts-file') + 1]).write_text(
            json.dumps({'passed': 1, 'skipped': 0, 'failed': 0}), encoding='utf-8'
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(cli.subprocess, 'run', fake_run)

    assert cli.main(['--requirements', str(selection)]) == 0
    assert handed == [['ccownfolderpkg']]


def test_own_folder_process_checks_the_selection_it_was_handed(two_components, monkeypatch, tmp_path):
    """After the run's installs the same files could map to other modules: the process does not map them again."""
    selection = tmp_path / 'selection.txt'
    selection.write_text('ccownfolderpkg\n', encoding='utf-8')
    modules = tmp_path / 'modules.json'
    modules.write_text(json.dumps(['ccownfolderpkg']), encoding='utf-8')

    def mapped_again(distributions):
        raise AssertionError('the process of its own maps --requirements again')

    monkeypatch.setattr(cli, 'resolve_distributions_to_modules', mapped_again)
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: None)
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)
    counts = tmp_path / 'counts.json'

    code = cli.main(
        [
            '--requirements',
            str(selection),
            '--own-folder',
            str(two_components['own_node']),
            '--counts-file',
            str(counts),
            '--modules-file',
            str(modules),
        ]
    )

    assert json.loads(counts.read_text(encoding='utf-8')) == {'passed': 1, 'skipped': 0, 'failed': 0}
    assert code == 0


def _handed(selection):
    """A ``--components-file`` object: each component named, its packages, its contract's digest as it stands."""
    (tree,) = cli.SCANNED_TREES
    return {
        name: {
            'packages': packages,
            'contract': cli._contract_digest(cli.extract_component(tree, tree.root / name.split('/', 1)[1])),
        }
        for name, packages in selection.items()
    }


def _packages(handed):
    """The packages of each component in a ``--components-file`` object."""
    return {name: given['packages'] for name, given in handed.items()}


def _counted_run(runs):
    """A cli.subprocess.run that records the file each process of its own gets and returns one check passed."""

    def fake_run(command, check):
        runs.append(command[command.index('--own-folder') + 1])
        Path(command[command.index('--counts-file') + 1]).write_text(
            json.dumps({'passed': 1, 'skipped': 0, 'failed': 0}), encoding='utf-8'
        )
        return subprocess.CompletedProcess(command, 0)

    return fake_run


def test_a_component_holds_the_target_of_its_requirements_link_outside_its_folder(
    two_components, monkeypatch, tmp_path, capsys
):
    """The link's folder decides who holds the file: the run hands it on, and its process checks that component."""
    link = two_components['own_node']
    target = link.parent.parent / 'deps.txt'
    target.write_text('ccownfolderpkg\n', encoding='utf-8')
    link.unlink()
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip('this system cannot make a symbolic link')
    target = target.resolve()
    fake, _ = _refuse({target})
    monkeypatch.setattr(cli, 'depends', fake)
    runs = []
    monkeypatch.setattr(cli.subprocess, 'run', _counted_run(runs))

    assert cli.main([]) == 0
    assert runs == [str(target)]
    assert 'no component holds it' not in capsys.readouterr().out

    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: None)
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)
    counts = tmp_path / 'counts.json'
    assert cli.main(['--verbose', '--own-folder', str(target), '--counts-file', str(counts)]) == 0
    assert '[OK  ] t/own_node/ccownfolderpkg' in capsys.readouterr().out
    assert json.loads(counts.read_text(encoding='utf-8')) == {'passed': 1, 'skipped': 0, 'failed': 0}


def test_a_component_holds_a_refused_file_in_a_folder_below_it(two_components, monkeypatch, capsys):
    """A model bundle's file in a subfolder is the component's file: refused, it goes to a process of its own."""
    bundle = two_components['ok_node'].parent / 'models' / 'requirements_bundle.txt'
    bundle.parent.mkdir()
    bundle.write_text('ccownfolderpkg\n', encoding='utf-8')
    bundle = bundle.resolve()
    fake, _ = _refuse({bundle})
    monkeypatch.setattr(cli, 'depends', fake)
    runs = []
    monkeypatch.setattr(cli.subprocess, 'run', _counted_run(runs))

    assert cli.main([]) == 1
    out = capsys.readouterr().out
    assert '[FAIL] t/ok_node: holds more than one requirements file' in out
    assert 'no component holds it' not in out
    assert runs == [str(bundle)]


def test_a_refused_file_no_component_holds_is_a_failure_of_a_run_that_filters_nothing(
    two_components, monkeypatch, capsys
):
    """No process of its own would check it, so a full run says so; a filtered run selects no such file."""
    orphan = two_components['ok_node'].parent.parent / 'tools' / 'requirements_tools.txt'
    orphan.parent.mkdir()
    orphan.write_text('ccownfolderpkg\n', encoding='utf-8')
    orphan = orphan.resolve()
    fake, _ = _refuse({orphan})
    monkeypatch.setattr(cli, 'depends', fake)
    runs = []
    monkeypatch.setattr(cli.subprocess, 'run', _counted_run(runs))

    assert cli.main([]) == 1
    out = capsys.readouterr().out
    assert f"[FAIL] {orphan}: does not resolve under the engine's versions, and no component holds it" in out
    assert '2 passed, 0 skipped, 1 failed' in out
    assert runs == []
    assert cli.main(['--pattern=t/ok_node']) == 0


def test_a_file_a_tree_names_is_installed_and_held_by_every_component_of_the_tree(
    two_components, monkeypatch, tmp_path, capsys
):
    """``Tree.requirements``: a file outside the root that the tree's code needs; refused, it is handed on once."""
    extra = tmp_path / 'outside' / 'requirements.txt'
    extra.parent.mkdir()
    extra.write_text('ccownfolderpkg\n', encoding='utf-8')
    extra = extra.resolve()
    (tree,) = cli.SCANNED_TREES
    monkeypatch.setattr(
        cli,
        'SCANNED_TREES',
        [Tree(name=tree.name, root=tree.root, internal_packages=tree.internal_packages, requirements=(extra,))],
    )
    fake, installed = _refuse(set())
    monkeypatch.setattr(cli, 'depends', fake)

    assert cli.main([]) == 0
    assert installed == [two_components['ok_node'], two_components['own_node'], extra]
    capsys.readouterr()

    fake, _ = _refuse({extra})
    monkeypatch.setattr(cli, 'depends', fake)
    runs = []
    monkeypatch.setattr(cli.subprocess, 'run', _counted_run(runs))

    # Each component holds it beside its own file: each is a failure, and the file goes to one process
    assert cli.main([]) == 1
    out = capsys.readouterr().out
    assert '[FAIL] t/ok_node: holds more than one requirements file' in out
    assert '[FAIL] t/own_node: holds more than one requirements file' in out
    # the one process started, the two components' rows
    assert '1 passed, 0 skipped, 2 failed' in out
    assert runs == [str(extra)]


def test_a_file_a_tree_names_that_fails_to_install_leaves_the_others_installed(
    two_components, monkeypatch, tmp_path, capsys
):
    """One named file that cannot be installed is one ``[install-failed]`` row: the next file still installs."""
    broken, needed = tmp_path / 'broken.txt', tmp_path / 'needed.txt'
    broken.write_text('cmarkgfm\n', encoding='utf-8')
    needed.write_text('ccownfolderpkg\n', encoding='utf-8')
    broken, needed = broken.resolve(), needed.resolve()
    (tree,) = cli.SCANNED_TREES
    monkeypatch.setattr(
        cli,
        'SCANNED_TREES',
        [Tree(name=tree.name, root=tree.root, internal_packages=tree.internal_packages, requirements=(broken, needed))],
    )
    fake, installed = _refuse(set())

    def depends(path: str, shared: bool = True) -> None:
        if Path(path) == broken:
            raise RuntimeError('no wheel for this platform')
        fake(path, shared)

    monkeypatch.setattr(cli, 'depends', depends)

    assert cli.main([]) == 0
    assert installed == [two_components['ok_node'], two_components['own_node'], needed]
    out, err = capsys.readouterr()
    assert f'[install-failed] {broken}: RuntimeError: no wheel for this platform' in err
    assert '2 passed, 0 skipped, 0 failed' in out


@pytest.mark.parametrize('change', ['went-away', 'changed'])
def test_a_file_that_changes_during_the_runs_install_is_an_install_failure(two_components, monkeypatch, capsys, change):
    """The run takes no normal return of the installer as its file installed either: a file gone or changed is a failure."""
    ok = two_components['ok_node']
    fake, installed = _refuse(set())

    def depends(path: str, shared: bool = True) -> None:
        fake(path, shared)
        if Path(path) == ok:
            if change == 'went-away':
                ok.unlink()
            else:
                ok.write_text('ccownfolderpkg==2.0\n', encoding='utf-8')

    monkeypatch.setattr(cli, 'depends', depends)

    code = cli.main([])

    out, err = capsys.readouterr()
    assert installed == [ok, two_components['own_node']]
    assert f'[install-failed] {ok}: RuntimeError: the file changed or went away during its install' in err
    assert f'[install-failed] {two_components["own_node"]}' not in err
    # As any install failure of the run: the run goes on, and checks what the engine's packages hold
    assert '2 passed, 0 skipped, 0 failed' in out
    assert code == 0


def _changes_when_refused(file: Path, change: str):
    """A cli.depends that refuses ``file`` as the engine would, after it gets a ``disable`` marker or goes away."""
    fake, _ = _refuse({file})

    def depends(path: str, shared: bool = True) -> None:
        if Path(path) == file:
            if change == 'went-away':
                file.unlink()
            else:
                file.write_text(file.read_text(encoding='utf-8') + '# contract-check: disable\n', encoding='utf-8')
        fake(path, shared)

    return depends


def _no_process(command, check):
    raise AssertionError('no process is started for a file that changed')


@pytest.mark.parametrize('change', ['marked', 'went-away'])
def test_a_refused_file_that_changes_during_its_install_is_not_handed_on_and_its_packages_read_as_not_installed(
    two_components, monkeypatch, capsys, change
):
    """
    The engine refused the file as it read it: one changed or gone meanwhile is an install failure, not a process.

    The file never went into the engine's packages, and its node runs with other versions: its packages read as not
    installed, though importable, as in a process of its own that cannot install its file. The other component is
    still checked.
    """
    own = two_components['own_node']
    monkeypatch.setattr(cli, 'depends', _changes_when_refused(own, change))
    monkeypatch.setattr(cli.subprocess, 'run', _no_process)

    code = cli.main(['--verbose'])

    out, err = capsys.readouterr()
    assert f'[install-failed] {own}: RuntimeError: the file changed or went away during its install' in err
    assert f'[own-folder] {own}' not in out
    assert '[OK  ] t/ok_node/ccownfolderpkg' in out
    assert '[SKIP] t/own_node/ccownfolderpkg: ccownfolderpkg: its requirements file could not be installed' in out
    assert '1 passed, 1 skipped, 0 failed' in out
    assert code == 0


@pytest.mark.parametrize(
    'pattern, rows, summary, exit_code',
    [([], 1, '1 passed, 1 skipped, 1 failed', 1), (['--pattern=t/ok_node'], 0, '1 passed, 0 skipped, 0 failed', 0)],
    ids=['selected', 'filtered-out'],
)
def test_a_component_with_another_file_beside_a_withheld_one_is_a_failure_of_a_run_that_selects_it(
    two_components, monkeypatch, capsys, pattern, rows, summary, exit_code
):
    """Its other file's packages read as not installed with the withheld file's: their checks do not run."""
    own = two_components['own_node']
    (own.parent / 'requirements_extra.txt').write_text('ccownfolderpkg\n', encoding='utf-8')
    monkeypatch.setattr(cli, 'depends', _changes_when_refused(own, 'marked'))
    monkeypatch.setattr(cli.subprocess, 'run', _no_process)

    code = cli.main(pattern)

    out = capsys.readouterr().out
    failure = '[FAIL] t/own_node: holds more than one requirements file, and one changed after the engine refused it'
    assert out.count(failure) == rows
    assert summary in out
    assert code == exit_code


def test_the_run_installs_a_file_as_it_read_it_before_the_markers(two_components, monkeypatch, capsys):
    """The file gains a ``disable`` marker after the run judged the markers: it is not installed as admitted."""
    ok = two_components['ok_node']
    marks = []
    monkeypatch.setattr(cli, 'requirements_file_disabled', _marked_disable_once_read(ok, marks))
    fake, installed = _refuse(set())
    monkeypatch.setattr(cli, 'depends', fake)

    cli.main([])

    assert marks == [ok]
    assert installed == [ok, two_components['own_node']]
    assert f'[install-failed] {ok}: RuntimeError: the file changed or went away during its install' in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize('marker, reader, row', _MARKERS)
def test_the_run_judges_the_markers_of_a_file_as_it_read_it_and_the_next_run_sees_a_later_one(
    two_components, monkeypatch, capsys, marker, reader, row
):
    """A marker written after the run read the file: an install failure now, the marker's row on the next run."""
    ok = two_components['ok_node']
    monkeypatch.setattr(cli, reader, _marked_before_its_check(ok, marker, reader))
    fake, installed = _refuse(set())
    monkeypatch.setattr(cli, 'depends', fake)

    cli.main([])

    out, err = capsys.readouterr()
    assert f'{row} {ok}' not in out
    assert installed == [ok, two_components['own_node']]
    assert f'[install-failed] {ok}: RuntimeError: the file changed or went away during its install' in err

    monkeypatch.setattr(cli, reader, getattr(engine_env, reader))
    fake, installed = _refuse(set())
    monkeypatch.setattr(cli, 'depends', fake)

    cli.main([])

    assert f'{row} {ok}' in capsys.readouterr().out
    assert installed == [two_components['own_node']]


def test_a_file_gone_before_the_run_reads_it_is_an_install_failure(two_components, monkeypatch, capsys):
    """A file the scan found and the run can no longer read is one ``[install-failed]`` row: the others still install."""
    gone = two_components['ok_node'].parent / 'requirements-gone.txt'
    scanned = cli._scanned_requirements
    monkeypatch.setattr(cli, '_scanned_requirements', lambda trees: {**scanned(trees), gone: [gone.parent]})
    fake, installed = _refuse(set())
    monkeypatch.setattr(cli, 'depends', fake)

    code = cli.main([])

    out, err = capsys.readouterr()
    assert f'[install-failed] {gone}: FileNotFoundError: ' in err
    assert installed == [two_components['ok_node'], two_components['own_node']]
    assert '2 passed, 0 skipped, 0 failed' in out
    assert code == 0


@pytest.mark.parametrize(
    'args, summary, exit_code',
    [
        ([], '2 passed, 0 skipped, 1 failed', 1),
        (['--pattern=t/new_node'], '0 passed, 0 skipped, 1 failed', 1),
        (['--pattern=t/ok_node'], '1 passed, 0 skipped, 0 failed', 0),
    ],
    ids=['unfiltered', 'selected', 'not-selected'],
)
def test_a_component_that_appears_while_the_run_installs_is_a_failure(
    two_components, monkeypatch, capsys, args, summary, exit_code
):
    """The run checks the components it listed before it installed: one that appears after is reported, not passed over."""
    new = two_components['ok_node'].parent.parent / 'new_node'
    fake, _ = _refuse(set())

    def depends(path: str, shared: bool = True) -> None:
        fake(path, shared)
        if not new.exists():
            new.mkdir()
            (new / 'node.py').write_text('import ccownfolderpkg\n', encoding='utf-8')
            (new / 'requirements.txt').write_text('ccownfolderpkg\n', encoding='utf-8')

    monkeypatch.setattr(cli, 'depends', depends)

    code = cli.main(args)

    out = capsys.readouterr().out
    row = '[FAIL] t/new_node: appeared while the run installed; none of its checks ran'
    assert (row in out) == (exit_code == 1)
    assert 't/new_node/ccownfolderpkg' not in out
    assert summary in out
    assert code == exit_code


def test_a_component_that_appears_while_the_run_scans_is_a_failure(two_components, monkeypatch, capsys):
    """The run lists before it scans: a component it lists has its files scanned, one it does not list is reported."""
    new = two_components['ok_node'].parent.parent / 'new_node'
    scanned = cli._scanned_requirements

    def scan_then_appear(trees):
        found = scanned(trees)
        new.mkdir()
        (new / 'node.py').write_text('import ccownfolderpkg\n', encoding='utf-8')
        (new / 'requirements.txt').write_text('ccownfolderpkg\n', encoding='utf-8')
        return found

    monkeypatch.setattr(cli, '_scanned_requirements', scan_then_appear)
    fake, installed = _refuse(set())
    monkeypatch.setattr(cli, 'depends', fake)

    code = cli.main([])

    out = capsys.readouterr().out
    assert installed == [two_components['ok_node'], two_components['own_node']]
    assert '[FAIL] t/new_node: appeared while the run installed; none of its checks ran' in out
    assert code == 1


def test_own_folder_process_checks_what_its_run_handed_on_though_a_component_appears(
    two_components, monkeypatch, tmp_path, capsys
):
    """The tree is its run's to judge: a component that appears while the process installs is not its failure."""
    new = two_components['ok_node'].parent.parent / 'new_node'

    def depends(path: str, shared: bool = True) -> None:
        new.mkdir()
        (new / 'node.py').write_text('import ccownfolderpkg\n', encoding='utf-8')
        (new / 'requirements.txt').write_text('ccownfolderpkg\n', encoding='utf-8')

    monkeypatch.setattr(cli, 'depends', depends)
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)
    counts = tmp_path / 'counts.json'

    code = cli.main(['--own-folder', str(two_components['own_node']), '--counts-file', str(counts)])

    assert 'appeared while the run installed' not in capsys.readouterr().out
    assert json.loads(counts.read_text(encoding='utf-8')) == {'passed': 1, 'skipped': 0, 'failed': 0}
    assert code == 0


@pytest.mark.parametrize('args', [[], ['--pattern=t/ok_node']], ids=['unfiltered', 'filtered-to-another'])
def test_a_component_whose_folder_goes_away_while_the_run_installs_is_a_failure(
    two_components, monkeypatch, capsys, args
):
    """Nothing is left to read its checks from, so no filter can pass it over: the run is incomplete."""
    gone = two_components['own_node'].parent
    fake, _ = _refuse(set())

    def depends(path: str, shared: bool = True) -> None:
        fake(path, shared)
        if gone.exists():
            shutil.rmtree(gone)

    monkeypatch.setattr(cli, 'depends', depends)

    code = cli.main(['--verbose', *args])

    out = capsys.readouterr().out
    assert '[FAIL] t/own_node: went away while the run installed; none of its checks ran' in out
    assert '[OK  ] t/ok_node/ccownfolderpkg' in out
    assert '1 passed, 0 skipped, 1 failed' in out
    assert code == 1


def test_the_client_python_tree_installs_what_its_pyproject_declares_for_run_time(tmp_path, monkeypatch):
    """The run writes pyproject's dependencies and [otel] extra alone (no test-only one) and every component holds them."""
    (tree,) = [tree for tree in SCANNED_TREES if tree.name == 'client-python']
    target = tmp_path / 'requirements-client-python.txt'
    tree = replace(tree, from_pyproject=replace(tree.from_pyproject, target=target))
    project = tomllib.loads(tree.from_pyproject.pyproject.read_text(encoding='utf-8'))['project']

    scan = cli._scanned_requirements([tree])

    assert scan[target.resolve()] == [tree.root.resolve()]
    lines = [line for line in target.read_text(encoding='utf-8').splitlines() if not line.startswith('#')]
    assert lines == [*project['dependencies'], *project['optional-dependencies']['otel']]


def test_the_file_from_pyproject_follows_it_and_is_left_alone_when_it_matches(tmp_path):
    """A second process of the run finds the file as it was; a changed pyproject changes it."""
    pyproject = tmp_path / 'pyproject.toml'
    pyproject.write_text('[project]\ndependencies = ["a>=1"]\n[project.optional-dependencies]\nx = ["b"]\n')
    source = FromPyproject(pyproject=pyproject, extras=('x',), target=tmp_path / 'out' / 'requirements.txt')

    first = source.write().stat()
    assert source.target.read_text(encoding='utf-8').splitlines()[1:] == ['a>=1', 'b']
    assert source.write().stat().st_mtime_ns == first.st_mtime_ns

    pyproject.write_text('[project]\ndependencies = ["a>=2"]\n[project.optional-dependencies]\nx = ["b"]\n')
    assert source.write().read_text(encoding='utf-8').splitlines()[1:] == ['a>=2', 'b']
    assert [path.name for path in source.target.parent.iterdir()] == ['requirements.txt']


@pytest.mark.parametrize('stale', [False, True], ids=['fresh-checkout', 'left-by-an-earlier-run'])
def test_requirements_may_name_the_file_the_run_writes_from_pyproject(tmp_path, monkeypatch, capsys, stale):
    """``--requirements`` reads the file as this run writes it, not as it is missing or was left."""
    pyproject = tmp_path / 'pyproject.toml'
    pyproject.write_text('[project]\ndependencies = ["pathspec"]\n', encoding='utf-8')
    target = tmp_path / 'build' / 'requirements.txt'
    if stale:
        target.parent.mkdir()
        target.write_text('gone-since\n', encoding='utf-8')
    root = tmp_path / 'tree'
    root.mkdir()
    source = FromPyproject(pyproject=pyproject, extras=(), target=target)
    tree = Tree(name='written', root=root, internal_packages=frozenset(), from_pyproject=source)
    monkeypatch.setattr(cli, 'SCANNED_TREES', [tree])
    read = []
    monkeypatch.setattr(cli, 'resolve_distributions_to_modules', lambda found: read.append(set(found)) or {'m'})

    code = cli.main(['--no-install', '--requirements', str(target)])

    assert code == 0, capsys.readouterr().err
    assert read == [{'pathspec'}]


@pytest.mark.parametrize('second_refused', [False, True], ids=['second-installed', 'second-refused'])
def test_a_component_with_another_file_beside_a_refused_one_is_a_failure(
    two_components, monkeypatch, capsys, second_refused
):
    """Its process checks against one file's resolve alone: another file's packages would go unchecked."""
    extra = two_components['own_node'].parent / 'requirements_extra.txt'
    extra.write_text('ccownfolderpkg\n', encoding='utf-8')
    refused = {two_components['own_node'], extra.resolve()} if second_refused else {two_components['own_node']}
    fake, _ = _refuse(refused)
    monkeypatch.setattr(cli, 'depends', fake)

    def fake_run(command, check):
        Path(command[command.index('--counts-file') + 1]).write_text(
            json.dumps({'passed': 1, 'skipped': 0, 'failed': 0}), encoding='utf-8'
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(cli.subprocess, 'run', fake_run)

    code = cli.main([])

    out = capsys.readouterr().out
    assert out.count('[FAIL] t/own_node: holds more than one requirements file, and one does not resolve') == 1
    # ok_node's check, one per process started, the component's row
    assert f'{3 if second_refused else 2} passed, 0 skipped, 1 failed' in out
    assert code == 1


def test_the_guard_counts_a_file_the_run_installed_though_its_marker_changes_after(two_components, monkeypatch, capsys):
    """The run reads its own record of what it installed, not the markers again: an edit during the run changes nothing."""
    extra = (two_components['own_node'].parent / 'requirements_extra.txt').resolve()
    extra.write_text('ccownfolderpkg\n', encoding='utf-8')
    fake, installed = _refuse({two_components['own_node']})

    def depends(path: str, shared: bool = True) -> None:
        fake(path, shared)
        if Path(path) == extra:
            extra.write_text('ccownfolderpkg  # contract-check: disable\n', encoding='utf-8')

    monkeypatch.setattr(cli, 'depends', depends)
    runs = []
    monkeypatch.setattr(cli.subprocess, 'run', _counted_run(runs))

    assert cli.main([]) == 1
    assert extra in installed
    assert '[FAIL] t/own_node: holds more than one requirements file' in capsys.readouterr().out


def test_run_hands_on_the_components_it_selected_with_a_file_they_hold(two_components, monkeypatch):
    """A file both components hold: the run hands on both, or the one its filter selects."""
    shared = (two_components['ok_node'].parent.parent / 'requirements_shared.txt').resolve()
    shared.write_text('ccownfolderpkg\n', encoding='utf-8')
    fake, _ = _refuse({shared})
    monkeypatch.setattr(cli, 'depends', fake)
    handed = []

    def fake_run(command, check):
        handed.append(json.loads(Path(command[command.index('--components-file') + 1]).read_text(encoding='utf-8')))
        Path(command[command.index('--counts-file') + 1]).write_text(
            json.dumps({'passed': 0, 'skipped': 0, 'failed': 0}), encoding='utf-8'
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(cli.subprocess, 'run', fake_run)

    cli.main([])
    cli.main(['--pattern=t/own_node'])
    assert handed == [
        _handed({'t/ok_node': ['ccownfolderpkg'], 't/own_node': ['ccownfolderpkg']}),
        _handed({'t/own_node': ['ccownfolderpkg']}),
    ]


def test_own_folder_process_checks_the_components_its_run_handed_on_and_no_others(
    two_components, monkeypatch, tmp_path, capsys
):
    """A file both components hold, handed on with one: the process checks that one, as its run decided."""
    shared = (two_components['ok_node'].parent.parent / 'requirements_shared.txt').resolve()
    shared.write_text('ccownfolderpkg\n', encoding='utf-8')
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: None)
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)
    components, counts = tmp_path / 'components.json', tmp_path / 'counts.json'
    components.write_text(json.dumps(_handed({'t/own_node': ['ccownfolderpkg']})), encoding='utf-8')

    code = cli.main(
        ['--verbose', '--own-folder', str(shared), '--counts-file', str(counts), '--components-file', str(components)]
    )

    out = capsys.readouterr().out
    assert '[OK  ] t/own_node/ccownfolderpkg' in out
    assert 't/ok_node/' not in out
    assert json.loads(counts.read_text(encoding='utf-8')) == {'passed': 1, 'skipped': 0, 'failed': 0}
    assert code == 0


@pytest.mark.parametrize(
    'handed',
    [{'t/ok_node': ['ccownfolderpkg']}, {'t/own_node': ['ccownfolderpkg'], 't/ok_node': ['ccownfolderpkg']}],
    ids=['other', 'one-of-two'],
)
def test_own_folder_process_refuses_a_component_handed_on_that_no_longer_holds_its_file(
    two_components, monkeypatch, tmp_path, capsys, handed
):
    """The layout changed after the run decided: the process does not check other work in its place."""
    installed = []
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: installed.append(path))
    components, counts = tmp_path / 'components.json', tmp_path / 'counts.json'
    components.write_text(json.dumps(_handed(handed)), encoding='utf-8')

    code = cli.main(
        [
            '--own-folder',
            str(two_components['own_node']),
            '--counts-file',
            str(counts),
            '--components-file',
            str(components),
        ]
    )

    assert f'error: {two_components["own_node"]} is no longer held by t/ok_node' in capsys.readouterr().err
    assert installed == []
    assert not counts.exists()
    assert code == 2


def _with_second_package(two_components, tmp_path):
    """own_node imports a second installed package beside ``ccownfolderpkg``."""
    (tmp_path / 'site' / 'ccotherpkg').mkdir()
    (tmp_path / 'site' / 'ccotherpkg' / '__init__.py').write_text('', encoding='utf-8')
    source = two_components['own_node'].parent / 'node.py'
    source.write_text('import ccownfolderpkg\nimport ccotherpkg\n', encoding='utf-8')


def test_own_folder_process_checks_the_packages_its_run_selected_in_a_component(
    two_components, monkeypatch, tmp_path, capsys
):
    """The run selected one of the component's packages: the process checks that one, not what it would select."""
    _with_second_package(two_components, tmp_path)
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: None)
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)
    components, counts = tmp_path / 'components.json', tmp_path / 'counts.json'
    components.write_text(json.dumps(_handed({'t/own_node': ['ccotherpkg']})), encoding='utf-8')
    own = str(two_components['own_node'])

    code = cli.main(
        ['--verbose', '--own-folder', own, '--counts-file', str(counts), '--components-file', str(components)]
    )

    out = capsys.readouterr().out
    assert '[OK  ] t/own_node/ccotherpkg' in out
    assert 't/own_node/ccownfolderpkg' not in out
    assert json.loads(counts.read_text(encoding='utf-8')) == {'passed': 1, 'skipped': 0, 'failed': 0}
    assert code == 0


@pytest.mark.parametrize(
    'before, after',
    [
        ('import ccownfolderpkg\nimport ccotherpkg\n', 'import ccownfolderpkg\n'),
        ('from ccownfolderpkg import old_api\n', 'from ccownfolderpkg import new_api\n'),
    ],
    ids=['package-dropped', 'symbol-changed'],
)
def test_own_folder_process_refuses_a_component_whose_contract_changed_after_its_run_selected(
    two_components, monkeypatch, tmp_path, capsys, before, after
):
    """The sources changed after the run selected: the process does not check other work, or none, in its place."""
    source = two_components['own_node'].parent / 'node.py'
    source.write_text(before, encoding='utf-8')
    handed = _handed({'t/own_node': ['ccownfolderpkg']})
    source.write_text(after, encoding='utf-8')
    installed = []
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: installed.append(path))
    components, counts = tmp_path / 'components.json', tmp_path / 'counts.json'
    components.write_text(json.dumps(handed), encoding='utf-8')
    own = str(two_components['own_node'])

    code = cli.main(['--own-folder', own, '--counts-file', str(counts), '--components-file', str(components)])

    assert f'error: the contract of t/own_node changed after the run that handed on {own} selected its checks' in (
        capsys.readouterr().err
    )
    assert installed == []
    assert not counts.exists()
    assert code == 2


def test_own_folder_process_checks_the_contract_it_admitted_though_the_sources_change_during_its_install(
    two_components, monkeypatch, tmp_path, capsys
):
    """The process reads each handed contract once, before its install: a change of the sources after it is not read."""
    _with_second_package(two_components, tmp_path)
    source = two_components['own_node'].parent / 'node.py'
    handed = _handed({'t/own_node': ['ccownfolderpkg']})
    monkeypatch.setattr(
        cli, 'depends', lambda path, shared=True: source.write_text('import ccotherpkg\n', encoding='utf-8')
    )
    monkeypatch.setattr(cli, 'use_constraints_of', lambda path: None)
    components, counts = tmp_path / 'components.json', tmp_path / 'counts.json'
    components.write_text(json.dumps(handed), encoding='utf-8')
    own = str(two_components['own_node'])

    code = cli.main(
        ['--verbose', '--own-folder', own, '--counts-file', str(counts), '--components-file', str(components)]
    )

    out = capsys.readouterr().out
    assert '[OK  ] t/own_node/ccownfolderpkg' in out
    assert json.loads(counts.read_text(encoding='utf-8')) == {'passed': 1, 'skipped': 0, 'failed': 0}
    assert code == 0


@pytest.mark.parametrize(
    'given',
    ['not json', json.dumps(['t/own_node']), json.dumps({'t/own_node': ['ccownfolderpkg']})],
    ids=['not-json', 'components-only', 'packages-only'],
)
def test_own_folder_process_refuses_a_components_file_that_is_not_a_runs_selection(
    two_components, monkeypatch, tmp_path, capsys, given
):
    """A components file without each component's packages and contract digest is refused before any install."""
    installed = []
    monkeypatch.setattr(cli, 'depends', lambda path, shared=True: installed.append(path))
    components, counts = tmp_path / 'components.json', tmp_path / 'counts.json'
    components.write_text(given, encoding='utf-8')
    own = str(two_components['own_node'])

    code = cli.main(['--own-folder', own, '--counts-file', str(counts), '--components-file', str(components)])

    assert f'error: {components} is not a selection handed on by a run: ' in capsys.readouterr().err
    assert installed == []
    assert not counts.exists()
    assert code == 2


# Every component of the scanned trees, digested in a process started as the run starts its processes of their own
_DIGESTS = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from contract_checks import cli

lines = [str(hash('contract-checks'))] + [
    f'{tree.name}/{component_dir.name} {cli._contract_digest(cli.extract_component(tree, component_dir))}'
    for tree in cli.SCANNED_TREES
    for component_dir in cli.iter_components(tree)
]
Path(sys.argv[2]).write_text('\\n'.join(lines), encoding='utf-8')
"""


def test_a_contract_has_the_same_digest_in_another_process(tmp_path):
    """Two processes started as the run starts its own, each hashing strings its own way, digest every component alike."""
    script = tmp_path / 'digests.py'
    script.write_text(_DIGESTS, encoding='utf-8')
    source = str(Path(cli.__file__).resolve().parents[1])
    seeds = ('1', '2')
    written = [tmp_path / f'digests-{seed}.txt' for seed in seeds]
    # Side by side, each reading every component of the scanned trees. A seed of its own each: an
    # interpreter that takes PYTHONHASHSEED hashes the two apart whatever seed the caller set
    processes = [
        subprocess.Popen([sys.executable, str(script), source, str(path)], env={**os.environ, 'PYTHONHASHSEED': seed})
        for seed, path in zip(seeds, written)
    ]

    assert [process.wait(timeout=600) for process in processes] == [0, 0]
    (hash_one, *one), (hash_two, *two) = (path.read_text(encoding='utf-8').splitlines() for path in written)
    # A digest that took anything from the string hashing would differ between the two
    assert hash_one != hash_two
    assert len(one) > 100
    assert one == two


def test_run_hands_on_the_packages_it_selected_in_each_component(two_components, monkeypatch, tmp_path):
    """``--package`` selects one of own_node's two packages: the process is handed that one."""
    _with_second_package(two_components, tmp_path)
    fake, _ = _refuse({two_components['own_node']})
    monkeypatch.setattr(cli, 'depends', fake)
    handed = []

    def fake_run(command, check):
        handed.append(json.loads(Path(command[command.index('--components-file') + 1]).read_text(encoding='utf-8')))
        Path(command[command.index('--counts-file') + 1]).write_text(
            json.dumps({'passed': 1, 'skipped': 0, 'failed': 0}), encoding='utf-8'
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(cli.subprocess, 'run', fake_run)

    cli.main([])
    cli.main(['--package=ccotherpkg'])
    assert [_packages(given) for given in handed] == [
        {'t/own_node': ['ccownfolderpkg', 'ccotherpkg']},
        {'t/own_node': ['ccotherpkg']},
    ]
    assert handed == [
        _handed({'t/own_node': ['ccownfolderpkg', 'ccotherpkg']}),
        _handed({'t/own_node': ['ccotherpkg']}),
    ]


@pytest.mark.parametrize('marker', ['disable', 'skip-install'])
def test_a_file_the_run_does_not_install_beside_a_refused_one_is_no_failure(
    two_components, monkeypatch, capsys, marker
):
    """A file the run does not install leaves nothing unchecked; with --install-all a skip-install file counts."""
    extra = two_components['own_node'].parent / 'requirements_extra.txt'
    extra.write_text(f'ccownfolderpkg  # contract-check: {marker}\n', encoding='utf-8')
    fake, _ = _refuse({two_components['own_node']})
    monkeypatch.setattr(cli, 'depends', fake)

    def fake_run(command, check):
        Path(command[command.index('--counts-file') + 1]).write_text(
            json.dumps({'passed': 1, 'skipped': 0, 'failed': 0}), encoding='utf-8'
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(cli.subprocess, 'run', fake_run)

    assert cli.main([]) == 0
    assert '2 passed, 0 skipped, 0 failed' in capsys.readouterr().out
    if marker == 'skip-install':
        assert cli.main(['--install-all']) == 1
        assert '[FAIL] t/own_node: holds more than one requirements file' in capsys.readouterr().out


def test_a_component_with_another_file_is_no_failure_of_a_run_that_does_not_select_it(
    two_components, monkeypatch, capsys
):
    """A run filtered to other components neither fails on it nor hands its file on; a filter on it keeps both."""
    (two_components['own_node'].parent / 'requirements_extra.txt').write_text('ccownfolderpkg\n', encoding='utf-8')
    fake, _ = _refuse({two_components['own_node']})
    monkeypatch.setattr(cli, 'depends', fake)
    runs = []

    def fake_run(command, check):
        runs.append(command[command.index('--own-folder') + 1])
        Path(command[command.index('--counts-file') + 1]).write_text(
            json.dumps({'passed': 0, 'skipped': 0, 'failed': 0}), encoding='utf-8'
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(cli.subprocess, 'run', fake_run)

    assert cli.main(['--pattern=t/ok_node']) == 0
    assert 'own_node' not in capsys.readouterr().out.replace(str(two_components['own_node']), '')
    assert runs == []
    assert cli.main(['--pattern=t/own_node']) == 1
    assert '[FAIL] t/own_node: holds more than one requirements file' in capsys.readouterr().out
    assert runs == [str(two_components['own_node'])]
